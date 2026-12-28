"""Terminal driver for Claude Code background sessions: the only place sess types into a session.

It attaches to the session's terminal (`claude attach <job>`) in a pty, pastes, and detaches.
Tool dialogs go through the sess hook. This driver also verifies and operates specific CLI menus.
See docs/claude.md.

Guards:
- never types while the session's registry status is `waiting` (a dialog is open: Enter would approve it)
- after pasting, Enter is sent only if the pasted text is visible in the input box and no dialog footer shows
- text is sanitized (no ESC / control characters except newline and tab) so it can't end the bracketed paste
- terminal actions are serialized per job, with a separate priority path for Stop turn
"""
import base64
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
import glob
from itertools import groupby
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import shlex
import shutil
import stat
import struct
import subprocess

import claude_profiles
import termios
import threading
import time
import unicodedata

import transcript

try:
    import pyte
    from wcwidth import iter_graphemes, wcwidth, wcswidth
except ImportError:          # sess runs from .venv; without it the driver reports "requires pyte" instead
    pyte = None

    def wcswidth(text):
        return len(text)

    wcwidth = wcswidth

PROMPT = "❯\xa0"
# Claude 2.1.347 changed "Enter to confirm" to "enter to confirm": never depend on upper or lower case here.
DIALOG_FOOTER = re.compile(r"\b(?:Enter to (?:select|confirm)|Esc to (?:cancel|close|go back)|Tab to amend)\b", re.I)
IMAGE_MARK = re.compile(r"^\[Image #\d+\]\s*")
IMAGE_TOKEN = re.compile(r"\[Image #\d+\]")
KEYS = {"esc": b"\x1b"}
UP = b"\x1b[A"
DOWN = b"\x1b[B"
_jobs = {}
_jobs_guard = threading.Lock()


class DriverError(Exception):
    def __init__(self, message, *, typed=False, retryable=False):
        super().__init__(message)
        self.typed = typed
        self.retryable = retryable


class ActionInterrupted(DriverError):
    def __init__(self):
        super().__init__("Stop turn interrupted the terminal action", retryable=True)


@dataclass
class _TerminalAction:
    input_lock: threading.Lock
    cancelled: threading.Event = field(default_factory=threading.Event)

    def check(self):
        if self.cancelled.is_set():
            raise ActionInterrupted()


@dataclass
class _Job:
    action_lock: threading.Lock = field(default_factory=threading.Lock)
    input_lock: threading.Lock = field(default_factory=threading.Lock)
    action: _TerminalAction | None = None
    interrupt: Future | None = None
    restore_candidates: list = field(default_factory=list)


def _job(job, sid):
    job = (claude_profiles.for_session(sid).id, job)
    with _jobs_guard:
        if job not in _jobs:
            _jobs[job] = _Job()
        return _jobs[job]


@contextmanager
def _terminal_action(job, sid=None):
    state = _job(job, sid)
    with state.action_lock:
        with state.input_lock:
            if state.interrupt is not None:
                raise ActionInterrupted()
            state.action = action = _TerminalAction(state.input_lock)
        try:
            yield action
        finally:
            with state.input_lock:
                state.action = None


def sanitize(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(ch for ch in text if ch in "\n\t" or (ord(ch) >= 32 and ord(ch) != 127))


def registry_candidates(session_id, profiles=None):
    if not session_id:
        return
    for profile in profiles if profiles is not None else claude_profiles.configured():
        for path, row in claude_profiles.records(profile):
            if row.get("sessionId") == session_id:
                yield path, {**row, "account": profile.id}


def registry_record(session_id):
    import skills_api

    session_record = skills_api.require().session_record
    holders = []
    for path, row in registry_candidates(session_id):
        rec = session_record(path)
        if rec and rec.get("sessionId") == session_id:
            holders.append({**rec, "account": row["account"]})
    if len(holders) > 1:
        raise DriverError("more than one live process holds this session")
    return holders[0] if holders else None


class TerminalScreen(pyte.Screen if pyte else object):
    def report_device_status(self, mode, **kwargs):
        # This is a read-only emulator. pyte 0.8.2 also rejects private DSR queries.
        pass

    def select_graphic_rendition(self, *attrs, **kwargs):
        # pyte drops SGR 2 (dim), but Claude draws its placeholder and prompt suggestions dim, and that is
        # the only reliable sign that text in the input box is not a real draft. Claude never uses blink,
        # so keep dim in the cell's blink flag: 2 -> 5 (on), 22 (normal intensity) -> 25 (off).
        mapped = []
        for a in attrs:
            if a == 2:
                mapped.append(5)
            elif a == 22:
                mapped.extend((22, 25))
            else:
                mapped.append(a)
        return super().select_graphic_rendition(*mapped, **kwargs)

    def dim_row(self, y, start=0):
        """True when every visible character from `start` on this row is drawn dim. The cell under the
        cursor is skipped: Claude draws its caret as a highlighted character without the dim style."""
        line = self.buffer[y]
        caret = self.cursor.x if self.cursor.y == y else -1
        cells = [line[x] for x in range(start, self.columns)
                 if x != caret and line[x].data.strip() and line[x].data != "\xa0"]
        return bool(cells) and all(c.blink for c in cells)

    def draw(self, data):
        if data.isascii():
            return super().draw(data)
        # Feed ordinary text to pyte unchanged. Store an extended grapheme in the cells
        # its rendered width occupies, since pyte otherwise stops drawing at a ZWJ or VS16.
        for complex_run, run in groupby(iter_graphemes(data), key=lambda g: len(g) != 1 or wcwidth(g) < 1):
            if not complex_run:
                super().draw("".join(run))
                continue
            for cluster in run:
                width = wcswidth(cluster)
                if width not in (1, 2):
                    super().draw(cluster)
                    continue
                super().draw("x" if width == 1 else "界")
                line = self.buffer[self.cursor.y]
                start = self.cursor.x - width
                line[start] = line[start]._replace(data=cluster)

    def row(self, y):
        line = self.buffer[y]
        return "".join(line[x].data for x in range(self.columns)).rstrip(" ")


@dataclass(frozen=True)
class Composer:
    lines: tuple[str, ...]
    cursor: tuple[int, int]
    clear_hint: bool
    dim: bool = False      # every character in the box is dim: Claude's placeholder or a prompt suggestion

    def is_suggestion(self):
        return self.dim and self.cursor == (2, 0)

    def maybe_empty(self):
        if self.is_suggestion():
            return True
        if self.cursor != (2, 0) or len(self.lines) != 1:
            return False
        line = self.lines[0]
        return not line.strip() or re.fullmatch(r'Try ".+"', line) is not None

    def text(self):
        return "\n".join(row.replace("\xa0", " ").rstrip() for row in self.lines).strip("\n")

    def matches(self, expected):
        """Match every logical line, allowing the TUI's soft wraps and tab display."""
        if self.cursor[1] != len(self.lines) - 1:
            return False
        rows = iter(row.replace("\xa0", " ") for row in self.lines)
        expected = unicodedata.normalize("NFC", expected).replace("\t", "    ").replace("\xa0", " ")
        for line in expected.split("\n"):
            remaining = line.rstrip(" ")
            row = next(rows, None)
            while row is not None and remaining.startswith(row):
                remaining = remaining[len(row):]
                if not remaining.strip(" "):
                    break
                if not row:
                    return False
                row = next(rows, None)
                if row is not None and not remaining.startswith(row):
                    remaining = remaining.lstrip(" ")
            else:
                return False
        trailing = len(expected) - len(expected.rstrip(" "))
        return (next(rows, None) is None
                and self.cursor[0] == 2 + wcswidth(self.lines[-1]) + trailing)

    def image_prefix(self, previous, count):
        if self.cursor[1] != len(self.lines) - 1:
            return None
        text = " ".join(self.lines)
        marks = IMAGE_TOKEN.findall(text)
        if (len(marks) == count and len(set(marks)) == count and not IMAGE_TOKEN.sub("", text).strip()
                and marks[:-1] == IMAGE_TOKEN.findall(previous)):
            return text
        return None


class _Terminal:
    """Run and render a Claude CLI command in a PTY."""

    def __init__(self, cmd, rows=45, cols=140, *, cwd=None, env=None):
        if pyte is None:
            raise DriverError("Claude terminal controls require pyte. Run .venv/bin/python -m pip install "
                              "-r requirements.txt and run Simmer with .venv/bin/python.")
        self.screen = TerminalScreen(cols, rows)
        self.stream = pyte.ByteStream(self.screen)
        self.closed = False
        self.action = None
        size = struct.pack("HHHH", rows, cols, 0, 0)
        self.fd, slave = os.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, size)
            executable = shutil.which(cmd[0])
            if not executable:
                raise DriverError("Claude terminal controls require the claude CLI")
            env = dict(env if env is not None else os.environ, TERM="xterm-256color")
            # Avoid Python code between fork and exec. forkpty can deadlock in a worker thread.
            self.process = subprocess.Popen(
                [executable, *cmd[1:]], stdin=slave, stdout=slave, stderr=slave,
                cwd=cwd, env=env, close_fds=True)
        except Exception:
            os.close(self.fd)
            raise
        finally:
            os.close(slave)

    def pump(self, secs, until=None):
        end = time.monotonic() + secs
        while not self.closed and (remaining := end - time.monotonic()) > 0:
            if self.action is not None:
                self.action.check()
            r, _, _ = select.select([self.fd], [], [], min(0.05, remaining))
            if r:
                try:
                    data = os.read(self.fd, 65536)
                except OSError:
                    data = b""
                if not data:
                    self.closed = True
                    return False
                self.stream.feed(data)
                # The renderer may send a frame across multiple reads.
                if select.select([self.fd], [], [], 0)[0]:
                    continue
            if until and until():
                return True
        return False

    def write(self, data):
        if self.action is None:
            self._write(data)
        else:
            with self.action.input_lock:
                self.action.check()
                self._write(data)

    def _write(self, data):
        while data:
            data = data[os.write(self.fd, data):]

    def close(self):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                self.process.send_signal(sig)
                self.process.wait(timeout=1)
            except ProcessLookupError:
                break
            except subprocess.TimeoutExpired:
                continue
            break
        os.close(self.fd)


SCROLLED_BOX = re.compile(r"^\u2500+ [\u2191\u2193] (\d+) more \u2500")
MAX_ROWS = 5000


class Attached(_Terminal):
    """Render a `claude attach` PTY and detach on close."""

    def __init__(self, job, rows=45, cols=140, *, profile=None):
        super().__init__(["claude", "attach", job], rows, cols, env=(profile or claude_profiles.get()).env())

    def view(self):
        screen = self.screen
        x, y = screen.cursor.x, screen.cursor.y
        composer = None
        footer_start = max(0, screen.lines - 12)
        if not self.closed:
            # The input caret sits between the two frame lines. Transcript prompts use a plain space.
            stroke = "─" * 8
            bottom = next((i for i in range(y + 1, screen.lines) if screen.row(i).startswith(stroke)), None)
            if bottom is not None:
                for top in range(y - 1, -1, -1):
                    prompt = screen.row(top + 1)
                    if not prompt.startswith(PROMPT) or not screen.row(top).startswith(stroke):
                        continue
                    lines = (prompt[2:], *(screen.row(i)[2:] for i in range(top + 2, bottom)))
                    rows = [top + 1, *range(top + 2, bottom)]
                    dim = (any(screen.row(i)[2:].strip() for i in rows)
                           and all(screen.dim_row(i, 2) for i in rows if screen.row(i)[2:].strip()))
                    composer = Composer(lines, (x, y - top - 1),
                                        top > 0 and screen.row(top - 1).strip() == "esc again to clear", dim)
                    footer_start = bottom + 1
                    break
        dialog = any(DIALOG_FOOTER.search(self.screen.row(i)) for i in range(footer_start, screen.lines))
        return composer, dialog

    def paste(self, *pieces):
        """Each piece is a paste of its own: Claude collapses a large one into a "[Pasted text]" mark."""
        self.write(b"".join(b"\x1b[200~" + p.encode() + b"\x1b[201~" for p in pieces))

    def unfold(self):
        """A box taller than the window scrolls ("─── ↑ 232 more ───") and can't be read. Make the window
        taller so all of it shows. -> True if it was resized."""
        hidden = sum(int(m.group(1)) for i in range(self.screen.lines)
                     if (m := SCROLLED_BOX.match(self.screen.row(i))))
        if not hidden or self.screen.lines >= MAX_ROWS:
            return False
        rows = min(MAX_ROWS, self.screen.lines + 2 * hidden + 15)   # the box gets at most half of the window
        self.screen.resize(lines=rows)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, self.screen.columns, 0, 0))
        self.process.send_signal(signal.SIGWINCH)
        return True

    def interruptible(self):
        # Claude renders this hint below the composer, even while the caret isn't in it.
        rows = [self.screen.row(i) for i in range(self.screen.lines)]
        bottom = next((i for i in range(len(rows) - 1, -1, -1)
                       if rows[i].startswith("─" * 8)), len(rows))
        return any(re.search(r"\besc to interrupt\b", row, re.I) for row in rows[bottom + 1:])

    def wait_ready(self, secs=15):
        grown = False

        def ready():
            nonlocal grown
            composer, dialog = self.view()
            if composer is None and not dialog and not grown:
                grown = self.unfold()
            return composer is not None or dialog

        end = time.monotonic() + secs
        while not self.closed and (remaining := end - time.monotonic()) > 0:
            if not self.pump(remaining, ready):
                return False
            self.pump(min(0.25, max(0, end - time.monotonic())))
            if not self.closed and ready():
                return True
            # A partial repaint can briefly draw the composer, clear it, then draw the stable frame.
            # Keep waiting until the original deadline instead of treating that transient frame as failure.
        return False

    def close(self):
        self.action = None  # Ctrl+Z goes to this attach client, not to the session.
        try:
            os.write(self.fd, b"\x1a")      # Ctrl+Z: back out of attach, the session keeps running
            self.pump(0.6)
        except Exception:
            # A failed renderer must not prevent reaping the attach process.
            pass
        super().close()


def _attach(sid, job, **options):
    profile = claude_profiles.for_session(sid)
    if profile.id != "a":
        import actions
        actions.verify_job({"id": job}, profile, sid=sid)
        options["profile"] = profile
    return Attached(job, **options)


def _check_holder(session_id, job):
    rec = registry_record(session_id)
    for _ in range(4):
        # A missing record is often a moment, not a fact: Claude rewrites the file on every status change, and
        # `ps` can time out on a loaded Mac. Look again before failing a send; a different job fails at once.
        if rec:
            break
        time.sleep(0.4)
        rec = registry_record(session_id)
    if not rec or rec.get("kind") != "bg" or rec.get("jobId") != job:
        raise DriverError("that background job isn't holding the session")
    return rec


def _check_not_waiting(session_id, job):
    rec = _check_holder(session_id, job)
    if rec.get("status") == "waiting":
        raise DriverError(f"the session is waiting for {rec.get('waitingFor') or 'a dialog'}: answer it first")
    return rec


# Claude Code's plan sidebar (/plan) when it has the keyboard focus: Esc there only goes back to the input box.
PLAN_SIDEBAR_FOCUS = re.compile(r"type to (?:comment|reply) \u00b7 \u2191/\u2193 to move \u00b7 esc to go back")


def _leave_plan_sidebar(attached):
    rows = [attached.screen.row(i) for i in range(attached.screen.lines)]
    if any(PLAN_SIDEBAR_FOCUS.search(r) for r in rows):
        attached.write(KEYS["esc"])
        attached.pump(0.8)


def _check_composer(attached, session_id, job, allow_busy):
    rec = _check_not_waiting(session_id, job)
    _leave_plan_sidebar(attached)
    composer, dialog = attached.view()
    if dialog:
        raise DriverError("a dialog is open in the session")
    if composer is None:
        raise DriverError("the session's input box isn't visible")
    if rec.get("status") == "busy" and not allow_busy:
        raise DriverError("the session is busy", retryable=True)     # another message started a turn: ours waits
    return composer


def _empty_composer(attached, composer):
    if not composer.maybe_empty():
        return False
    if composer.is_suggestion():
        return True     # dim text is never a real draft: a paste replaces it (verified after pasting)
    # In a no-color terminal Claude's placeholder can look exactly like a draft at Home.
    # End-of-line moves the caret for a real draft and leaves the placeholder alone.
    attached.write(b"\x05")
    attached.pump(0.15)
    return attached.view() == (composer, False)


def _erase_typed(attached, session_id, job, count):
    """Backspace over text sess itself typed. Unlike Esc this never interrupts a running turn,
    and extra backspaces on an empty box do nothing."""
    try:
        for start in range(0, count + 8, 4096):
            attached.write(b"\x7f" * min(4096, count + 8 - start))
            attached.pump(0.15)

        def empty():
            composer, dialog = attached.view()
            return dialog or (composer is not None and composer.maybe_empty())

        # Claude redraws a long text many times while it shrinks.
        attached.pump(2 + count / 500, empty)
        attached.pump(0.15)
        composer, dialog = attached.view()
        return composer is not None and not dialog and _empty_composer(attached, composer)
    except Exception:
        return False


def _own_leftover(composer, text):
    """The box holds exactly a chunk-boundary prefix of `text`: a previous attempt at this same message
    typed that much and stopped. -> number of characters to erase, else None."""
    prefix = ""
    for chunk in _paste_chunks(text):
        prefix += chunk
        if prefix != text and composer.matches(prefix):
            return len(prefix)
    return None


def _other_viewers(attached, job):
    """Is another terminal attached to this job? Its user may be typing. Unknown counts as yes."""
    try:
        ps = subprocess.Popen(["ps", "-axo", "pid=,ppid=,command="], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True)
        out, _ = ps.communicate(timeout=5)   # a wedged process can freeze ps: give up, never wait for it
    except (OSError, subprocess.SubprocessError):
        return True
    ours = {attached.process.pid, os.getpid()}
    for line in out.splitlines():
        pid, ppid, command = (line.split(None, 2) + ["", "", ""])[:3]
        if re.search(rf"\bclaude\S* attach {re.escape(job)}\b", command) and not ours & {int(pid), int(ppid)}:
            return True
    return False


def _comparable(text):
    """Comparable text: no attachment marks and no whitespace, so terminal line wraps don't matter."""
    return "".join(IMAGE_TOKEN.sub("", unicodedata.normalize("NFC", text)).split())


TRUNCATED = re.compile(r"\[\.\.\.Truncatedtext#\d+\+\d+lines\.\.\.\]")


def _shortened(shown, text):
    """Claude puts a message over 10,000 characters back with its middle cut out. Is this that message?"""
    parts = TRUNCATED.split(_comparable(shown if isinstance(shown, str) else shown.text()))
    whole = _comparable(text)
    return (len(parts) == 2 and min(map(len, parts)) >= 100 and sum(map(len, parts)) < len(whole)
            and whole.startswith(parts[0]) and whole.endswith(parts[1]))


def _is_ours(composer, known):
    """Blank space, leftover attachment marks, or (the start of) a message sess sent: nobody's draft."""
    plain = _comparable(composer.text())
    if not plain:
        return True
    return len(plain) >= 4 and any(_comparable(k).startswith(plain) or _shortened(composer, k) for k in known if k)


def _take_over_box(attached, session_id, job, composer, known, replace, set_aside):
    """The box holds text that isn't this message. Clear it when that can't cost anyone their draft:
    it's ours, or nobody else is attached and the text is kept in sess first. Otherwise show it."""
    text = composer.text()
    ours = _is_ours(composer, known)
    collapsed = "[Pasted text" in text      # the box shows only a marker, so the real text can't be kept
    if not ours and not replace and (collapsed or _other_viewers(attached, job)):
        raise draft_error(text)
    if not ours and set_aside:
        set_aside(text)
    # Only as many Downs as there are rows below the caret: one more would open the prompt history.
    attached.write(b"\x1b[B" * max(0, len(composer.lines) - 1 - composer.cursor[1]))
    attached.pump(0.15)
    attached.write(b"\x05")
    attached.pump(0.15)
    if not _erase_typed(attached, session_id, job, sum(len(row) + 1 for row in composer.lines)):
        raise DriverError("Claude's input box has text that couldn't be cleared: open the session in a terminal")


def foreign_draft(draft, known):
    """Text in Claude's input box that is neither an attachment mark nor (the start of) a message sess sent."""
    plain = _comparable(draft)
    return len(plain) > 0 and not any(_comparable(k).startswith(plain) for k in known if k)


def box_holds(shown, text):
    """Is this exactly the message? Over 10,000 characters Claude may show it with its middle cut out; it keeps and
    sends all of it."""
    return shown == text or _shortened(shown, text)


def draft_error(draft):
    shown = " ".join(draft.split())
    return DriverError(f"Claude's input box has text: \u201c{shown[:160]}{'…' if len(shown) > 160 else ''}\u201d")


def press_enter(session_id, job, allow_busy, ready):
    """Submit what is in Claude's input box. ready(viewers): the last check, with the connection open, that the box holds
    exactly the message; it returns the transcript position. -> (that, when Enter was pressed)"""
    with _terminal_action(job, session_id) as action:
        _check_not_waiting(session_id, job)
        a = _attach(session_id, job)
        a.action = action
        try:
            if not a.pump(10, lambda: a.view()[0] is not None or a.view()[1] or a.unfold()):
                raise DriverError("the session terminal is not ready yet", retryable=True)
            if a.view()[0] is None:
                a.pump(3, lambda: a.view()[0] is not None or a.view()[1])
            _check_composer(a, session_id, job, allow_busy)
            position = ready(lambda: _other_viewers(a, job))
            _check_composer(a, session_id, job, allow_busy)
            a.write(b"\r")
            sent_at = time.time()
            a.action = None
            a.pump(3, lambda: a.view()[1] or (a.view()[0] is not None and a.view()[0].maybe_empty()))
            return position, sent_at
        finally:
            a.action = None
            threading.Thread(target=a.close, daemon=True).start()      # detaching takes two seconds


def _clear_composer(attached, session_id, job, typed_len=None):
    if typed_len and _erase_typed(attached, session_id, job, typed_len):
        return True
    try:
        composer = _check_composer(attached, session_id, job, allow_busy=False)
        if _empty_composer(attached, composer):
            return True
        _check_composer(attached, session_id, job, allow_busy=False)
        attached.write(KEYS["esc"])
        attached.pump(0.35)
        composer = _check_composer(attached, session_id, job, allow_busy=False)
        if composer.clear_hint and not composer.maybe_empty():
            attached.write(KEYS["esc"])
            attached.pump(0.4)
        return _empty_composer(attached, _check_composer(attached, session_id, job, allow_busy=False))
    except Exception:
        return False


PASTE_BATCH = 40


def _paste_chunks(text):
    # Claude collapses large pastes. Bound both the length and newline count per paste
    # so the rendered editor can verify each piece, including the inside of long lines.
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if i < len(lines) - 1:
            line += "\n"
        for start in range(0, len(line), 512):
            yield line[start:start + 512]


IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp")


def _image_file(path):
    """Exists as a file. A privacy-protected folder (Downloads, Desktop...) that sess itself can't read still
    counts: Claude has its own access and attaches it. Only a missing path is not an image."""
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except PermissionError:
        return True
    except OSError:
        return False


def split_image_lines(text):
    """Pull out lines that are just a path to an existing image file (e.g. dropped from Finder).
    Claude turns a pasted image path into an [Image #N] attachment, so typing it as text can never be
    verified; send those as image attachments instead. -> (remaining text, [paths])."""
    def image_path(token):
        p = token.strip().strip("'\"")
        if p.startswith("~/"):
            p = os.path.expanduser(p)
        return p if p.startswith("/") and p.lower().endswith(IMAGE_EXTS) and _image_file(p) else None

    keep, paths = [], []
    for line in (text or "").split("\n"):
        # Several files dropped at once land on one line, separated by spaces (quoted if a name has spaces).
        try:
            tokens = shlex.split(line) if line.strip() else []
        except ValueError:
            tokens = []
        found = [image_path(t) for t in tokens]
        if tokens and all(found):
            paths.extend(found)
        elif (single := image_path(line)):
            paths.append(single)
        else:
            keep.append(line)
    return "\n".join(keep).strip("\n"), paths


def send(session_id, job, text, image_paths=(), transcript_path=None, *, allow_busy=False,
         known=(), replace=False, set_aside=None):
    """Paste into the composer and submit. Return the result, pre-Enter cursor and pasted text.
    known: messages sess sent before; replace: the user chose to overwrite what's in the box;
    set_aside(text): keep someone else's draft before it is cleared."""
    if claude_profiles.transferring(session_id):
        raise DriverError("Resolve the pending Claude account change before sending.")
    text, dropped_images = split_image_lines(sanitize(text or ""))
    image_paths = list(image_paths) + dropped_images
    if re.search(r"(?:^|\s)@\S+\Z", text):
        text += " "     # otherwise Enter picks Claude's file suggestion instead of sending
    if not text and not image_paths:
        raise DriverError("nothing to send")
    if any(sanitize(p) != p or "\n" in p or "\t" in p for p in image_paths):
        raise DriverError("invalid image path")
    # Leave room for soft wraps and Claude's conversation/status chrome.
    estimated_rows = sum(1 + len(line) // 64 for line in text.split("\n"))
    rows = min(65535, max(45, 2 * estimated_rows + 15))
    with _terminal_action(job, session_id) as action:
        _check_not_waiting(session_id, job)
        a = _attach(session_id, job, rows=rows)
        a.action = action
        typed = False
        typed_len = 0
        entering = False

        def check():
            return _check_composer(a, session_id, job, allow_busy)

        def paste(payload, verify, error, pieces=()):
            nonlocal typed, typed_len
            check()
            typed = True
            typed_len += len(payload)
            a.paste(*(pieces or (payload,)))

            def rendered():
                composer, dialog = a.view()
                if dialog or composer is None:
                    return dialog
                return verify(composer)

            a.pump(3 + len(payload) / 1000, rendered)
            composer = check()
            if not (verified := verify(composer)):
                raise DriverError(error)
            return verified

        try:
            if not a.wait_ready():
                raise DriverError("the session terminal is not ready yet", retryable=True)
            composer = check()
            if not _empty_composer(a, composer):
                own = _own_leftover(composer, (" " if text and image_paths else "") + text) \
                    if not image_paths else None
                if not (own and _erase_typed(a, session_id, job, own)):
                    _take_over_box(a, session_id, job, composer, (text, *known), replace, set_aside)
            expected = ""
            for i, p in enumerate(image_paths, 1):
                expected = paste(p, lambda composer: composer.image_prefix(expected, i),
                                 f"the image {os.path.basename(p)} wasn't accepted")
            lead = " " if text and image_paths else ""
            # Claude redraws the whole window after each check, so checking every line made a 200-line message
            # take half a minute. Check after each batch instead; all of the text is checked before Enter.
            pieces = list(_paste_chunks(lead + text))
            for start in range(0, len(pieces), PASTE_BATCH):
                batch = pieces[start:start + PASTE_BATCH]
                chunk = "".join(batch)
                expected += chunk
                paste(chunk, lambda composer: composer.matches(expected),
                      "couldn't verify the full text in the input box", batch)
            offset = transcript_end(transcript_path()) if transcript_path else None
            a.pump(0.05)
            if not check().matches(expected):
                raise DriverError("the input box changed before submission")
            sent_at = time.time()
            a.write(b"\r")
            entering = True
            try:
                a.pump(1.5)
            except ActionInterrupted:
                pass  # Enter was sent. Let the usual transcript reconciliation settle it.
            try:
                status = registry_record(session_id) or {}
            except DriverError:
                status = {}
            result = {"submitted": True, "sent_at": sent_at}
            if ((status.get("jobId") == job and status.get("status") == "waiting")
                    or a.view()[1]):
                result["dialog_open"] = True
            return result, offset, text
        except ActionInterrupted as error:
            if not typed:
                raise
            raise DriverError("Stop turn interrupted this send before Enter. Check the terminal draft before retrying.",
                              typed=True) from error
        except Exception as error:
            if not typed:
                if isinstance(error, DriverError):
                    raise
                raise DriverError(str(error) or type(error).__name__) from error
            message = str(error) or type(error).__name__
            if entering:
                message += ". Enter may already have been sent. Check the conversation before retrying."
            elif not _clear_composer(a, session_id, job, typed_len):
                message += ". The input box may still hold text. Check it before retrying."
            elif getattr(error, "retryable", False):
                raise       # the box is as it was before
            raise DriverError(message, typed=True) from error
        finally:
            a.close()


def key(session_id, job, name):
    if name not in KEYS:
        raise DriverError(f"unknown key {name}")
    with _terminal_action(job, session_id) as action:
        _check_holder(session_id, job)
        a = _attach(session_id, job)
        a.action = action
        try:
            if not a.wait_ready():
                raise DriverError("the session terminal is not ready yet", retryable=True)
            if _check_holder(session_id, job).get("status") != "waiting":
                raise DriverError("there is no open picker")
            a.write(KEYS[name])
            a.pump(1.0)
            return {"sent": name}
        finally:
            a.close()


def _interrupted_since(path, offset):
    if not path or offset is None:
        return False
    try:
        with open(path, "rb") as stream:
            st = os.fstat(stream.fileno())
            if (st.st_dev, st.st_ino) != offset[:2] or st.st_size < offset[2]:
                return False
            stream.seek(offset[2])
            for line in stream:
                if b"[Request interrupted by user" not in line or not line.endswith(b"\n"):
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(record, dict) and record.get("type") == "user"
                        and not record.get("origin") and not record.get("promptSource")
                        and transcript.text_of((record.get("message") or {}).get("content"))
                        .startswith("[Request interrupted by user")):
                    return True
    except OSError:
        pass
    return False


def _interrupt(session_id, job, path, state):
    holder = _check_holder(session_id, job)
    busy = ("busy", "shell")
    if holder.get("status") not in busy:
        return {"stopped": holder.get("status") == "idle", "sent": None}

    def status():
        rec = registry_record(session_id)
        if (rec and rec.get("jobId") == job and rec.get("pid") == holder.get("pid")
                and rec.get("_proc_start") == holder.get("_proc_start")):
            return rec.get("status")

    with state.input_lock:
        if state.action is not None:
            state.action.cancelled.set()
    a = _attach(session_id, job)
    try:
        # A separate attach works even if the cancelled action still owns its PTY.
        # Check the footer and live status: a stale busy registry must not send Esc to the idle picker.
        a.pump(4, lambda: a.interruptible() or status() not in busy)
        offset = transcript_end(path)
        with state.input_lock:
            current = status()
            if current == "idle":
                return {"stopped": True, "sent": None}
            if a.closed or current not in busy or not a.interruptible():
                return {"stopped": False, "sent": None}
            a.write(KEYS["esc"])

        def stopped():
            return status() == "idle" or _interrupted_since(path, offset)

        result = {"stopped": stopped() or a.pump(4, stopped), "sent": "esc"}
        # An Esc early enough puts the prompt back into Claude's input box (like the CLI). If the box holds
        # exactly a message sess sent, take it out (backspaces) and hand it back to the user's box in sess.
        if result["stopped"] and state.restore_candidates:
            a.pump(0.6)
            if a.unfold():
                a.pump(3, lambda: a.view()[0] is not None)
                a.pump(0.3)
            composer, dialog = a.view()
            if composer is not None and not dialog and not composer.is_suggestion():
                for text in state.restore_candidates:
                    if text and (composer.matches(text) or _shortened(composer, text)) and (
                            (len(text) > 1000 and _clear_composer(a, session_id, job))
                            or _erase_typed(a, session_id, job, len(text))):
                        result["restored"] = text
                        break
        return result
    finally:
        a.close()


def cancel_typing(job, sid=None):
    """Stop was asked for: abandon a message that is still being typed."""
    state = _job(job, sid)
    with state.input_lock:
        if state.action is not None:
            state.action.cancelled.set()


def interrupt(session_id, job, transcript_path, restore_candidates=()):
    """Deliver one priority Esc and share its confirmation with concurrent requests."""
    state = _job(job, session_id)
    with state.input_lock:
        flight = state.interrupt
        leader = flight is None
        if leader:
            state.interrupt = flight = Future()
    if not leader:
        return flight.result()
    state.restore_candidates = [t for t in restore_candidates if isinstance(t, str) and t.strip()]
    try:
        result = _interrupt(session_id, job, transcript_path, state)
    except BaseException as e:
        with state.input_lock:
            state.interrupt = None
            flight.set_exception(e)
        raise
    else:
        with state.input_lock:
            state.interrupt = None
            flight.set_result(result)
        return result


def confirm_switch(session_id, job, title, wanted, what="model"):
    """Claude 2.1.33x asks before a change that re-reads the cached history: "Switch model?" after /model <name>,
    "Change effort level?" after /effort <level>, when the cache is warm. sess only sends these when the user
    picked the value in its menu, so confirm it, but only after checking on the rendered screen that this exact
    dialog is open and option 1 ("Yes, switch to <wanted …>") is selected.
    -> the label Claude showed; raises if the screen is anything else."""
    with _terminal_action(job, session_id) as action:
        _check_holder(session_id, job)
        a = _attach(session_id, job)
        a.action = action
        try:
            if not a.wait_ready():
                raise DriverError("the session terminal is not ready yet", retryable=True)
            rows = [r.strip() for r in _visible_rows(a)]
            if not any(r.startswith(title) for r in rows):
                raise DriverError(f"the {what} switch confirmation isn't open")
            label = next((m.group(1) for r in rows
                          if (m := re.match(r"❯\s*1\.\s*Yes, switch to (.+)$", r))), None)
            if not label or wanted.lower() not in label.lower():
                raise DriverError(f"the switch dialog doesn't offer {wanted}: not confirming")
            a.write(b"\r")
            a.pump(1.2)
            if any(r.strip().startswith(title) for r in _visible_rows(a)):
                raise DriverError(f"the {what} switch dialog is still open")
            return label
        finally:
            a.close()


def confirm_model_switch(session_id, job, family):
    return confirm_switch(session_id, job, "Switch model?", family, "model")


def confirm_effort_switch(session_id, job, level):
    return confirm_switch(session_id, job, "Change effort level?", level, "effort")


def _visible_rows(attached):
    return [attached.screen.row(i) for i in range(attached.screen.lines)]


OPTION = re.compile(r"^(\s*)(\u276f\s+|\s\s)(\d+\.\s+)?(\S.*)$")
RULE = re.compile(r"^\s*[\u2500\u254c\u2501\u2550]{8,}")


def screen_question(rows):
    """A question Claude asks in its terminal, read from the screen: the text above it, the question and its options.

    -> {"text", "question", "options": [label, ...], "selected", "fingerprint"} or None when none is open."""
    rows = [row.rstrip() for row in rows]
    footer = next((i for i in range(len(rows) - 1, -1, -1) if DIALOG_FOOTER.search(rows[i])), None)
    if footer is None:
        return None
    j = footer - 1
    while j >= 0 and not rows[j].strip():
        j -= 1
    # The highlighted option sets the indent of the list. Deeper rows are wrapped text, shallower ones aren't options.
    lead_of = lambda m: len(m.group(1)) + len(m.group(2))
    candidates = []
    while j >= 0 and (m := OPTION.match(rows[j])):
        candidates.insert(0, (j, m))
        j -= 1
    marked = [lead_of(m) for _, m in candidates if "\u276f" in m.group(2)]
    if len(marked) != 1:
        return None
    indent = marked[0]
    while candidates and lead_of(candidates[0][1]) != indent:
        if lead_of(candidates[0][1]) < indent:
            j = candidates[0][0]
        candidates.pop(0)
    j = (candidates[0][0] - 1) if candidates else j
    block = [m for _, m in candidates]
    options, selected, indent = [], None, None
    for m in block:
        lead = len(m.group(1)) + len(m.group(2))
        if indent is None:
            indent = lead
        if lead > indent and options:            # a long option wrapped onto this row
            options[-1] += " " + m.group(4)
            continue
        if lead < indent:                        # not part of the list: start it here
            options, selected, indent = [], None, lead
        options.append((m.group(3) or "") + m.group(4))
        if "\u276f" in m.group(2):
            selected = len(options) - 1
    while j >= 0 and not rows[j].strip():
        j -= 1
    if len(options) < 2 or selected is None or j < 0:
        return None
    question = rows[j].strip()
    top = j - 1
    while top >= 0 and not RULE.match(rows[top]):
        top -= 1
    text = "\n".join(row for row in rows[top + 1:j]).strip("\n")
    fingerprint = hashlib.sha256(json.dumps([text, question, options]).encode()).hexdigest()[:16]
    return {"text": text, "question": question, "options": options, "selected": selected,
            "fingerprint": fingerprint}


def _waiting(session_id, job):
    rec = _check_holder(session_id, job)
    if rec.get("status") != "waiting":
        raise DriverError("Claude isn't asking anything in its terminal right now")
    return rec


def wait_composer(session_id, job):
    """Read-only: True once the session's input box is drawn. A big conversation keeps drawing for a few seconds
    after Claude reports idle; typing into it before that can lose the box mid-message."""
    with _terminal_action(job, session_id) as action:
        a = _attach(session_id, job, rows=60)
        a.action = action
        try:
            return bool(a.wait_ready())
        finally:
            a.close()


def read_screen_question(session_id, job):
    with _terminal_action(job, session_id) as action:
        _waiting(session_id, job)
        a = _attach(session_id, job, rows=60)
        a.action = action
        try:
            if not a.wait_ready() or not a.pump(3, lambda: screen_question(_visible_rows(a)) is not None):
                return None
            a.pump(0.3)        # let a partial repaint finish
            return screen_question(_visible_rows(a))
        finally:
            a.close()


def answer_screen_question(session_id, job, fingerprint, choice):
    """Move to the chosen option, check on screen that exactly it is highlighted, then press Enter."""
    with _terminal_action(job, session_id) as action:
        _waiting(session_id, job)
        a = _attach(session_id, job, rows=60)
        a.action = action
        try:
            if not a.wait_ready() or not a.pump(3, lambda: screen_question(_visible_rows(a)) is not None):
                raise DriverError("the question is no longer on the screen")
            a.pump(0.3)
            seen = screen_question(_visible_rows(a))
            if not seen or seen["fingerprint"] != fingerprint:
                raise DriverError("the question changed since you saw it: look at it again")
            if not 0 <= choice < len(seen["options"]):
                raise DriverError("that option isn't there")
            step = DOWN if choice > seen["selected"] else UP
            for _ in range(abs(choice - seen["selected"])):
                a.write(step)
                a.pump(0.2)

            def on_choice():
                now = screen_question(_visible_rows(a))
                return bool(now and now["fingerprint"] == fingerprint and now["selected"] == choice)

            if not a.pump(2, on_choice) or not on_choice():
                raise DriverError("couldn't highlight that option safely, nothing was answered")
            _waiting(session_id, job)
            a.write(b"\r")
            a.pump(4, lambda: screen_question(_visible_rows(a)) is None
                   or screen_question(_visible_rows(a))["fingerprint"] != fingerprint)
            return {"answered": seen["options"][choice]}
        finally:
            a.close()


AGENT_ROW = re.compile(r"^(\u276f\s)?\s*\S\s+(\S+)\s{2,}.*?\s((?:\d+h\s)?(?:\d+m\s)?\d+s)\b")
AGE_SLACK = 90       # Claude's clock for an agent starts a little later than its launch record
# Hints Claude shows while its agent list (under the status line) has the keyboard focus.
FOOTER_FOCUS = ("to select", "x to stop", "x to clear", "enter to view", "to view tasks")


def _seconds(text):
    return sum(int(n) * {"h": 3600, "m": 60, "s": 1}[u] for n, u in re.findall(r"(\d+)([hms])", text))


def footer_agents(rows):
    """The agent rows under Claude's status line: [(type, age in seconds, highlighted)]"""
    out = []
    for row in rows:
        m = AGENT_ROW.match(row)
        # Finished agents stay listed with their state before the time ("stopped · 1m 34s"): only running ones count.
        if m and m.group(2) != "main" and not re.search(r"\b(stopped|done|completed|failed|killed|error)\s+\u00b7", row):
            out.append((m.group(2), _seconds(m.group(3)), bool(m.group(1))))
    return out


def stop_subagent(session_id, job, agent_type, age):
    """Stop one background subagent the way Claude's footer does: select it, check it, press x."""
    def hint():
        rows = [r.strip() for r in _visible_rows(a) if r.strip()]
        return next((r for r in reversed(rows) if any(h in r for h in FOOTER_FOCUS) or "\u2193 to " in r), "")

    def focused():
        return any(h in hint() for h in FOOTER_FOCUS)

    def leave():
        # Back to the input box. Esc only while the footer list has the focus: two Esc in an empty
        # input box would open Claude's rewind menu.
        for _ in range(4):
            if not focused():
                return True
            a.write(KEYS["esc"])
            a.pump(0.6)
        return not focused()

    with _terminal_action(job, session_id) as action:
        if _check_holder(session_id, job).get("status") == "waiting":
            raise DriverError("answer the open question first")
        a = _attach(session_id, job, rows=60)
        a.action = action
        try:
            if not a.wait_ready():
                raise DriverError("the session terminal is not ready yet", retryable=True)
            composer, dialog = a.view()
            if dialog or composer is None or not _empty_composer(a, composer):
                raise DriverError("Claude's input box isn't empty: stop the agent in its terminal")
            matches = [(t, s) for t, s, _ in footer_agents(_visible_rows(a)) if t == agent_type and abs(s - age) <= AGE_SLACK]
            if len(matches) != 1:
                raise DriverError("couldn't tell this agent apart from the others on the screen: stop it in its terminal")
            try:
                for _ in range(8):
                    rows = footer_agents(_visible_rows(a))
                    chosen = [(t, s) for t, s, on in rows if on]
                    if chosen and chosen[0][0] == agent_type and abs(chosen[0][1] - age) <= AGE_SLACK:
                        break
                    a.write(DOWN)
                    a.pump(0.5)
                else:
                    raise DriverError("couldn't select the agent, nothing was stopped")
                if "x to stop" not in hint():
                    raise DriverError("Claude doesn't offer to stop it here, nothing was stopped")
                a.write(b"x")
                a.pump(3, lambda: not any(t == agent_type and abs(s - age) <= AGE_SLACK and not on
                                          for t, s, on in footer_agents(_visible_rows(a))) or "x to stop" not in hint())
                if not leave():
                    return {"stopped": agent_type,
                            "warning": "Claude's agent list still has the focus: press Esc in its terminal before typing"}
                return {"stopped": agent_type}
            finally:
                leave()
        finally:
            a.close()


_TRUST_DIALOGS = {
    "Accessing workspace:": ("Yes, I trust this folder", "Quick safety check:"),
    "Trust this folder?": ("Yes, I trust this folder", "Files here can run code without asking."),
    "Trust this repository?": ("Yes, I trust this repository", "Files here can run code without asking."),
}
_TRUST_FOOTER = "enter to confirm · esc to cancel"


def _is_trust_footer(row):
    return row.strip().lower() == _TRUST_FOOTER


def _workspace_trust_selection(terminal, cwd):
    rows = [r.lstrip() for r in _visible_rows(terminal) if r.strip()]
    titles = [i for i, row in enumerate(rows) if row in _TRUST_DIALOGS]
    if not titles:
        return None
    title = titles[0]
    yes, notice = _TRUST_DIALOGS[rows[title]]
    if (len(titles) != 1 or rows[title + 1:title + 2] != [cwd]
            or not any(r.startswith(notice) for r in rows[title + 2:])
            or not _is_trust_footer(rows[-1])):
        raise DriverError("Claude's workspace trust dialog doesn't match the expected folder")
    choices = rows[-3:-1]
    if choices == ["❯ No, exit", yes]:
        return "exit"
    if choices == ["No, exit", "❯ " + yes]:
        return "trust"
    raise DriverError("Couldn't verify the options on Claude's workspace trust dialog")


def _workspace_trust_saved(cwd, profile=None):
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    config = profile.config if profile else os.path.join(os.path.expanduser(config_dir or "~"), ".claude.json")
    try:
        with open(config) as stream:
            return json.load(stream)["projects"][cwd]["hasTrustDialogAccepted"] is True
    except (OSError, KeyError, TypeError, ValueError):
        return False


def _workspace_trusted(cwd, profile=None):
    """Whether Claude already trusts cwd: it inherits trust from any trusted parent folder and shows no dialog then."""
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    config = profile.config if profile else os.path.join(os.path.expanduser(config_dir or "~"), ".claude.json")
    try:
        with open(config) as stream:
            projects = json.load(stream).get("projects") or {}
    except (OSError, TypeError, ValueError):
        return False
    folder = Path(cwd)
    return any(isinstance(projects.get(str(path)), dict) and projects[str(path)].get("hasTrustDialogAccepted") is True
               for path in (folder, *folder.parents))


HELPERS = set()     # pids of Claude processes that only answer the trust question: not sessions to show


def trust_workspace(path, *, expected=None, empty=False, profile=None):
    """Use Claude's own trust dialog in a prompt-free interactive session."""
    cwd = os.path.realpath(os.path.expanduser(path))
    folder = expected or os.stat(cwd)

    def verify_folder():
        if (os.path.realpath(cwd) != cwd or not stat.S_ISDIR(folder.st_mode)
                or not os.path.samestat(folder, os.lstat(cwd)) or (empty and os.listdir(cwd))):
            raise DriverError("The folder changed before Claude could trust it")

    if any(unicodedata.category(char) in ("Cc", "Cs") for char in cwd) or cwd[-1].isspace():
        raise DriverError("Claude's workspace path cannot be verified on a single terminal line")
    verify_folder()
    if _workspace_trusted(cwd, profile):
        return False
    terminal = _Terminal(["claude", "--model", "haiku", "--safe-mode"],
                         cwd=cwd, cols=max(140, wcswidth(cwd) + 4), env=profile.env() if profile else None)
    HELPERS.add(terminal.process.pid)
    try:
        def theme_prompt():
            rows = _visible_rows(terminal)
            return (any("Choose the text style that looks best with your terminal" in row for row in rows)
                    and any(row.strip().startswith("❯ ✔ Auto (match terminal)") for row in rows))

        def trust_prompt():
            return any(_is_trust_footer(row) for row in _visible_rows(terminal))

        def security_notes():
            rows = _visible_rows(terminal)
            return (any(row.strip() == "Security notes:" for row in rows)
                    and any(row.strip() == "Press Enter to continue" for row in rows)
                    and any("https://code.claude.com/docs/en/security" in row for row in rows))

        if profile and profile.id != "a":
            for gate in (theme_prompt, security_notes):
                terminal.pump(5, lambda: trust_prompt() or gate() or security_notes())
                if not terminal.closed and gate():
                    terminal.write(b"\r")
        if not terminal.pump(15, trust_prompt):
            message = "Claude exited before showing" if terminal.closed else "Timed out waiting for"
            raise DriverError(f"{message} the workspace trust dialog for {cwd}")
        # Claude can redraw and reset the initial selection after probing terminal capabilities.
        terminal.pump(0.5)
        if terminal.closed or _workspace_trust_selection(terminal, cwd) != "exit":
            raise DriverError("Couldn't verify Claude's workspace trust dialog")
        terminal.write(DOWN)
        if not terminal.pump(3, lambda: _workspace_trust_selection(terminal, cwd) == "trust"):
            raise DriverError("Couldn't select Claude's workspace trust option")
        terminal.pump(0.25)
        verify_folder()
        if terminal.closed or _workspace_trust_selection(terminal, cwd) != "trust":
            raise DriverError("Claude's workspace trust selection changed")
        terminal.write(b"\r")
        terminal.pump(5, lambda: _workspace_trust_saved(cwd, profile))
        for _ in range(2):
            if terminal.closed:
                break
            terminal.write(b"\x03")
            terminal.pump(0.3)
        if not terminal.closed:
            terminal.pump(3)
        if not terminal.closed:
            raise DriverError("Timed out waiting for Claude to exit after the workspace trust dialog")
        if not _workspace_trust_saved(cwd, profile):
            raise DriverError(f"Claude did not save workspace trust for {cwd}")
        return True
    finally:
        terminal.close()
        HELPERS.discard(terminal.process.pid)


def cancel_workspace_move(sid, job, cwd):
    """Dismiss the exact /cd trust dialog so a later retry can send /cd again."""
    title = "Moving to a new directory:"

    def verified(attached):
        rows = [r.lstrip() for r in _visible_rows(attached) if r.strip()]
        if rows.count(title) != 1 or rows[-3:-1] != ["❯ No, stay put", "Yes, move here"] or not _is_trust_footer(rows[-1]):
            return False
        start = rows.index(title)
        return (rows[start + 1:start + 2] == [cwd]
                and any(r.startswith("This session hasn't worked here before.") for r in rows[start + 2:]))

    with _terminal_action(job, sid) as action:
        holder = _check_holder(sid, job)
        a = _attach(sid, job, cols=max(140, wcswidth(cwd) + 4))
        a.action = action
        try:
            if not a.wait_ready() or a.closed or not verified(a):
                return False
            latest = _check_holder(sid, job)
            if latest["pid"] != holder["pid"] or latest.get("_proc_start") != holder.get("_proc_start"):
                raise DriverError("The session changed before its workspace dialog could be dismissed")
            a.write(KEYS["esc"])
            if not a.pump(3, lambda: a.view()[0] is not None and not a.view()[1]):
                raise DriverError("Couldn't dismiss Claude's workspace move dialog")
            return True
        finally:
            a.close()


def _panel_rows(attached, title="Rewind"):
    rows = _visible_rows(attached)
    starts = [i for i, row in enumerate(rows) if row.strip() == title]
    return rows[starts[-1]:] if starts else []


def squash(text):
    """For comparing a text with what Claude or Codex recorded or shows: spacing may differ, and macOS file names
    spell "ü" as u + two dots, which Claude joins into one character."""
    return " ".join(unicodedata.normalize("NFC", text or "").replace("\xa0", " ").split())


_plain = squash


def _shows(shown, expected, images=0):
    """Is this the expected message, whole or cut off with "…" as Claude's rewind screens do with long ones?"""
    shown, expected = _plain(shown), _plain(expected)
    if images:
        shown = _plain(without_image_marks(shown, images) or shown)
    lead = shown.removesuffix("…").rstrip()
    return shown == expected or (shown.endswith("…") and bool(lead) and expected.startswith(lead))


def _picker_has_expected(rows, expected, *, prefix=None, images=0):
    """The prompt must be fully rendered in the panel and its selected row must start with it."""
    if not prefix and any(_shows(row.split("❯", 1)[1], expected, images) for row in rows if "❯" in row):
        return True
    wanted = _plain(prefix or expected)
    if not wanted or wanted not in _plain("\n".join(rows)):
        return False
    lead = wanted[:min(48, len(wanted))]
    return any("❯" in row and lead in _plain(row) for row in rows)


def _rewind_cleanup(attached):
    """Cancel any rewind panel, or clear restored text, without ever confirming a selection."""
    for _ in range(4):
        composer, dialog = attached.view()
        if composer is not None:
            if _empty_composer(attached, composer):
                return True
            attached.write(KEYS["esc"])
            attached.pump(0.25)
            composer, dialog = attached.view()
            if composer is not None and composer.clear_hint and not composer.maybe_empty():
                attached.write(KEYS["esc"])
                attached.pump(0.4)
            composer, dialog = attached.view()
            return bool(composer is not None and _empty_composer(attached, composer))
        attached.write(KEYS["esc"])
        attached.pump(0.4)
    composer, _ = attached.view()
    return bool(composer is not None and _empty_composer(attached, composer))


def rewind_last(session_id, job, expected_text, *, require_idle=False, image_count=0,
                steps=1, picker_prefix=None):
    """Restore the latest prompt into Claude's composer, verify it, then clear it for sess to edit.

    Enter is sent only after both picker stages visibly identify the expected prompt and the
    conversation-only action. Any failure cancels the picker and restores a clean composer.
    """
    expected_text = sanitize(expected_text or "").strip("\n")
    if not expected_text:
        raise DriverError("the latest message has no text to verify in the rewind picker")
    if steps < 1 or (picker_prefix and not expected_text.startswith(picker_prefix)):
        raise DriverError("invalid rewind target")
    visible_text = _plain(picker_prefix or expected_text)
    estimated_rows = sum(1 + len(line) // 64 for line in expected_text.split("\n"))
    rows = min(65535, max(55, 2 * estimated_rows + 25))

    def matches(composer):
        if composer.matches(expected_text):
            return True
        if not image_count:
            return False
        shown = "\n".join(composer.lines).replace("\xa0", " ")
        text = without_image_marks(shown, image_count)
        if not text:
            return False
        prefix = shown[:-len(text)]
        return composer.matches(" ".join(prefix.split()) + " " + expected_text)

    with _terminal_action(job, session_id) as action:
        _check_not_waiting(session_id, job)
        a = _attach(session_id, job, rows=rows)
        a.action = action
        touched = False
        try:
            if not a.wait_ready():
                raise DriverError("the session terminal is not ready yet", retryable=True)
            status = _check_not_waiting(session_id, job).get("status")
            if status == "busy" or (require_idle and status not in ("idle", "shell")):
                raise DriverError("the session is no longer idle", retryable=True)
            composer, dialog = a.view()
            if dialog or composer is None:
                raise DriverError("the session's empty input box isn't visible")
            # Interrupting an early turn can itself put the submitted prompt back in the composer.
            # That is already the desired in-place rewind, but sess must clear the terminal draft.
            if not require_idle and matches(composer):
                touched = True
                if not _rewind_cleanup(a):
                    raise DriverError("the interrupted message was restored, but the input box could not be cleared")
                return {"restored": True, "text": expected_text}
            if not _empty_composer(a, composer):
                raise DriverError("the input box already has text")

            # Esc Esc opens Rewind only from a verified empty composer.
            touched = True
            a.write(KEYS["esc"])
            a.pump(0.2)
            composer, dialog = a.view()
            if dialog or composer is None or not _empty_composer(a, composer):
                raise DriverError("the input box changed before opening Rewind")
            a.write(KEYS["esc"])
            if not a.pump(3, lambda: bool(_panel_rows(a))):
                raise DriverError("the Rewind picker didn't open")

            def at_current():
                return any("❯" in row and "(current)" in row for row in _panel_rows(a))

            if not a.pump(3, at_current):
                raise DriverError("the Rewind picker wasn't on the current conversation")
            panel = _panel_rows(a)
            if (visible_text not in _plain("\n".join(panel)) and not picker_prefix
                    and not any(_shows(row, expected_text, image_count) for row in panel)):
                raise DriverError("the Rewind picker doesn't show the expected latest message")
            for _ in range(steps):
                a.write(UP)
                a.pump(0.2)
            panel = _panel_rows(a)
            if not _picker_has_expected(panel, expected_text, prefix=picker_prefix, images=image_count):
                raise DriverError("the expected latest message wasn't selected")

            a.write(b"\r")
            def confirmation_ready():
                panel = _panel_rows(a)
                return any(re.fullmatch(r"(?:❯ )?\d+\. Restore conversation", _plain(row)) for row in panel)

            def conversation_selected():
                return any(re.fullmatch(r"❯ \d+\. Restore conversation", _plain(row))
                           for row in _panel_rows(a))

            if not a.pump(3, confirmation_ready):
                raise DriverError("the Rewind confirmation didn't open")
            panel = _panel_rows(a)
            if not conversation_selected():
                choice = next((i for i, row in enumerate(panel) if "❯" in row), -1)
                if (choice >= 0 and re.fullmatch(r"❯ \d+\. Restore code and conversation", _plain(panel[choice]))
                        and len(panel) > choice + 1
                        and re.fullmatch(r"\d+\. Restore conversation", _plain(panel[choice + 1]))):
                    a.write(DOWN)
                    a.pump(2, conversation_selected)
                    panel = _panel_rows(a)
            quoted = [row.strip()[1:] for row in panel if row.strip().startswith("│")]
            if quoted and re.fullmatch(r"\(.+ ago\)", quoted[-1].strip()):
                quoted.pop()
            if ((visible_text not in _plain("\n".join(panel))
                 and (picker_prefix or not _shows("\n".join(quoted), expected_text, image_count)))
                    or not conversation_selected()
                    or not any("The code will be unchanged" in row for row in panel)):
                raise DriverError("conversation-only restore wasn't safely selected")

            a.write(b"\r")
            def restored():
                composer, dialog = a.view()
                return bool(not dialog and composer is not None and matches(composer))

            if not a.pump(5, restored):
                raise DriverError("Claude didn't restore the expected text into the input box")
            if not _rewind_cleanup(a):
                raise DriverError("the message was restored, but the input box could not be cleared")
            return {"restored": True, "text": expected_text}
        except ActionInterrupted:
            raise
        except Exception as error:
            message = str(error) or type(error).__name__
            if touched and not _rewind_cleanup(a):
                message += ". The input box or Rewind picker may still be open. Check it before retrying."
            if isinstance(error, DriverError):
                raise DriverError(message, retryable=error.retryable) from error
            raise DriverError(message) from error
        finally:
            a.close()


def transcript_end(path):
    if path:
        try:
            st = os.stat(path)
            return st.st_dev, st.st_ino, st.st_size
        except FileNotFoundError:
            pass
    return None


def validate_profile_input(profile, text):
    first = next(iter(text.split(maxsplit=1)), "").lower()
    if profile.id != "a" and first in ("/rc", "/remote-control", "/remote", "/login", "/logout", "/teleport"):
        raise ValueError(f"{first} is unavailable for {claude_profiles.label(profile.id)} in Simmer.")


def slash_command(text):
    if "\n" in text:
        return None
    parts = text.strip().split(maxsplit=1)
    if parts and re.fullmatch(r"/[\w:-]+", parts[0]):
        return parts[0], parts[1] if len(parts) == 2 else ""
    return None


PASTED = re.compile(r'<pasted_content id="[^"]*">\s*(.*?)\s*</pasted_content id="[^"]*">', re.S)


def same_text(recorded, sent, images=0):
    """Does a transcript prompt match what sess typed? Claude may prefix [Image #N] marks, wrap long pastes
    in <pasted_content id="..."> tags and re-flow whitespace, so compare normalised text."""
    if recorded is None:
        return False
    sent, dropped = split_image_lines(sent or "")
    images += len(dropped)
    rec = PASTED.sub(r"\1", recorded)
    if images:
        rec = without_image_marks(rec, images)
        if rec is None:
            return False
    return squash(rec) == squash(PASTED.sub(r"\1", sent))


def without_image_marks(text, count):
    for _ in range(count):
        text, removed = IMAGE_MARK.subn("", text, count=1)
        if not removed:
            return None
    return text


IMAGE_SOURCE = re.compile(r"\[Image: source: (.+)\]")


def image_sources(record):
    """The files named by Claude's "[Image: source: <path>]" record, or None for any other record."""
    content = (record.get("message") or {}).get("content") if record.get("type") == "user" else None
    if not isinstance(content, list) or not content:
        return None
    names = [IMAGE_SOURCE.fullmatch((block.get("text") or "").strip()) if isinstance(block, dict) else None
             for block in content]
    return [os.path.realpath(m.group(1)) for m in names] if all(names) else None


def delivered(transcript_path, offset, text, image_paths, timeout=10, *, command_only=False,
              wait_command_output=False, picker_open=None):
    """Confirm a matching human prompt appended after the pre-Enter transcript offset.
    -> "delivered" (a human prompt record), "queued" (Claude put it in its own queue: a queue-operation
    enqueue record; it is delivered at the next tool boundary or turn end) or "" (not seen)."""
    # Lines that are image paths were sent as attachments (see send()); count them as images here too.
    text, dropped_images = split_image_lines(text)
    image_paths = list(image_paths) + dropped_images
    text = text.strip()
    command = slash_command(text) if not image_paths else None
    command_seen = False
    if image_paths and not text:
        try:
            image_data = []
            for path in image_paths:
                with open(path, "rb") as image_file:
                    image_data.append(base64.b64encode(image_file.read()).decode("ascii"))
        except OSError:
            return False
    end = time.monotonic() + timeout
    pos = offset[2] if offset else 0
    pictures_only = None
    while time.monotonic() < end:
        try:
            with open(transcript_path, "rb") as f:
                st = os.fstat(f.fileno())
                if (offset and offset[:2] != (st.st_dev, st.st_ino)) or pos > st.st_size:
                    return False
                offset = (st.st_dev, st.st_ino, pos)
                f.seek(pos)
                while (raw := f.readline()).endswith(b"\n"):
                    pos = f.tell()
                    try:
                        record = json.loads(raw)
                    except ValueError:
                        continue
                    if command and transcript.local_command(record) == command:
                        if not wait_command_output:
                            return "delivered"
                        command_seen = True
                    if command_seen and transcript.command_output(record) is not None:
                        return "delivered"
                    if command_only:
                        continue
                    if record.get("type") == "queue-operation" and record.get("operation") == "enqueue":
                        queued = record.get("content")
                        if isinstance(queued, str):
                            queued = queued.strip()
                            if same_text(queued, text, len(image_paths)):
                                return "queued"
                    if pictures_only is not None:
                        # Claude shrinks large photos, so their data differs from the files. The record right after
                        # the message names the files it took: "[Image: source: <path>]".
                        named = image_sources(record)
                        if named is not None:
                            if named == pictures_only:
                                return "delivered"
                            pictures_only = None
                    if (transcript.origin_kind(record) != "human"
                            and record.get("promptSource") not in ("typed", "queued")):
                        continue
                    inp = transcript.human_input(record)
                    if not inp or len(inp[1]) != len(image_paths):
                        continue
                    if not same_text(inp[0], text, len(image_paths)):
                        continue
                    if text or not image_paths or [(b.get("source") or {}).get("data") for b in inp[1]] == image_data:
                        return "delivered"
                    pictures_only = [os.path.realpath(p) for p in image_paths]
        except OSError:
            pass
        if picker_open and picker_open():
            return "picker"
        time.sleep(max(0, min(0.5, end - time.monotonic())))
    return ""


def permission_footer(rows):
    """Only trust a mode indicator below the composer, never text in the conversation."""
    bottom = max((i for i, row in enumerate(rows) if row.startswith("─" * 8)), default=-1)
    if bottom >= 0:
        for row in rows[bottom + 1:]:
            text = row.strip().lstrip("⏸⏵▶︎️ ").casefold()
            for label, mode in (("bypass permissions", "bypassPermissions"), ("accept edits", "acceptEdits"),
                                ("plan mode", "plan"), ("auto mode", "auto"), ("manual mode", "default")):
                if text.startswith(label + " on"):
                    return mode
    return None


def permission_mode(sid, job, pid):
    with _terminal_action(job, sid) as action:
        if _check_holder(sid, job)["pid"] != pid:
            raise DriverError("Claude restarted while checking permissions.")
        terminal = _attach(sid, job)
        terminal.action = action
        try:
            def mode():
                return permission_footer(_visible_rows(terminal)) if terminal.view()[0] else None
            terminal.pump(5, mode)
            terminal.pump(0.25)
            return mode()
        finally:
            terminal.close()
