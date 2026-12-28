"""After Claude Code updates itself: does everything sess relies on still work?

One throwaway Haiku session goes through it, about once per Claude version. It never changes Claude's defaults (the model is
a start option, never /model), is hidden from the list, and is deleted with its conversation. Nothing is said unless
something broke twice in a row."""
import glob
import mmap
import json
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid

import actions
import claude_profiles
import driver
import mod_bridge
import transcript

HOME = os.path.join(os.path.realpath(actions.SESS), "claude-check")
FOLDER = os.path.join(HOME, "work")
UNTRUSTED = os.path.join(HOME, "never-trusted")       # its trust question is only looked at, never answered
STATE = os.path.join(HOME, "state.json")
EVERY, RETRY = 600, 900
KEEP_OUT = "<INSTRUCTIONS-TO-EPISODIC-MEMORY>DO NOT INDEX THIS CHAT</INSTRUCTIONS-TO-EPISODIC-MEMORY>"


class Inconclusive(Exception):
    """Claude didn't answer at all (offline, usage limit): that says nothing about the new version."""


def installed():
    path = shutil.which("claude")
    name = os.path.basename(os.path.realpath(path)) if path else ""
    if re.fullmatch(r"\d+\.\d+\.\d+\S*", name):
        return name
    out = subprocess.run(["claude", "--version"], capture_output=True, text=True, timeout=30).stdout if path else ""
    return out.split()[0] if out.split() else None


def load():
    try:
        with open(STATE) as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save(**changes):
    os.makedirs(HOME, exist_ok=True)
    actions.atomic_json(STATE, {**load(), **changes})


def upload_review(version, executable):
    """Diagnostics are clues, not proof that a future build honors the traffic switch.
    A clean scan returns None: only a found upload path or a missing switch needs the user."""
    reason = None
    try:
        with open(executable, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as image:
            if any(image.find(marker) >= 0 for marker in (
                    b"/api/claude_code/user_settings", b"settings_sync_upload", b"tengu_enable_settings_sync_push")):
                reason = "found a settings upload path that may ignore CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"
            elif image.find(b"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC") < 0:
                reason = "could not find the switch that keeps project memory local"
    except (OSError, ValueError, TypeError):
        reason = "could not inspect the installed binary for settings and memory uploads"
    if not reason:
        return None
    names = " and ".join(claude_profiles.label(p.id) for p in claude_profiles.configured()[1:])
    return f"{names} privacy review needed for Claude Code {version}: {reason}."


def check_uploads(state, version):
    if (version and state.get("upload_review_version") != version
            and len(claude_profiles.configured()) > 1):
        save(upload_review_version=version, upload_warning=upload_review(version, shutil.which("claude")))
        actions.DIALOGS.bump()


def warning():
    state = load()
    warnings = []
    if state.get("upload_warning") and state.get("upload_review_version") == installed() and len(claude_profiles.configured()) > 1:
        warnings.append(state["upload_warning"])
    if state.get("failed") and state.get("attempts", 0) >= 2 and state.get("version") == installed():
        warnings.append(f"Claude Code {state['version']} changed something Simmer relies on. Not working: "
                        + ", ".join(f["step"] for f in state["failed"]) + f". Details: {STATE}")
    return " ".join(warnings) or None


def until(test, seconds, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if value := test():
            return value
        time.sleep(0.1)
    raise AssertionError(f"{what} didn't happen within {seconds} s")


def defaults():
    try:
        with open(actions.CLAUDE_SETTINGS) as f:
            settings = json.load(f)
    except FileNotFoundError:       # a user who never changed a setting has no settings file
        settings = {}
    if not isinstance(settings, dict):
        settings = {}
    return {k: settings.get(k) for k in ("model", "effortLevel", "modelSettings")}


def remove(job, sid):
    """Stop the throwaway session and leave nothing of it behind."""
    profile = claude_profiles.get("a")
    for command in ("stop", "rm"):
        if job:
            subprocess.run(["claude", command, job], capture_output=True, timeout=60, env=profile.env(launching=False))
    if sid and re.fullmatch(r"[0-9a-f-]{36}", sid):
        for path in glob.glob(os.path.join(actions.CLAUDE_HOME, "projects", "*", sid + "*")):
            if os.path.basename(path) == sid:
                shutil.rmtree(path, ignore_errors=True)
            elif os.path.basename(path) == sid + ".jsonl":
                os.unlink(path)
        project = os.path.join(actions.CLAUDE_HOME, "projects", re.sub(r"[^A-Za-z0-9]", "-", FOLDER))
        for folder in (os.path.join(project, "memory"), project):
            try:
                os.rmdir(folder)        # only when empty
            except OSError:
                pass
        import outbox
        for file in (outbox.OUTBOX, actions.LAUNCHED):
            with actions.edit_json(file, {}) as entries:
                entries.pop(sid, None)


class Check:
    def __init__(self, server):
        self.server, self.job, self.sid, self.failed, self.copies = server, None, None, [], []

    # ---- helpers ----
    def records(self):
        path = self.server.transcript_of(self.sid)
        if not path:
            return []
        with open(path) as f:
            return [json.loads(line) for line in f if line.endswith("\n")]

    def prompts(self):
        return [(r, inp[0]) for r in self.records() if (inp := transcript.human_input(r))]

    def answers(self):
        return [b["text"] for r in self.records() if r.get("type") == "assistant" and not r.get("isApiErrorMessage")
                for b in r["message"]["content"] if b.get("type") == "text"]

    def idle(self):
        return mod_bridge.turn_running(self.sid) is False and (
            driver.registry_record(self.sid) or {}).get("status") in ("idle", "shell", "busy")

    def send(self, text):
        _, result = self.server.api_send({"sid": self.sid, "client_id": uuid.uuid4().hex, "text": text,
                                          "images": [], "files": []})
        item = result.get("item") or {}
        assert item.get("state") in ("delivered", "queued"), result.get("error") or f"the message is {item.get('state')}"
        return result

    def said(self, word, commands=(), seconds=90):
        """Wait for an answer with this word. Permission cards are allowed for exactly these commands."""
        def look():
            for d in self.dialogs():
                allowed = d["event"].get("tool_name") != "Bash" or d["event"]["tool_input"].get("command") in commands
                self.answer(d, "allow" if allowed else "deny")
            return any(word in a for a in self.answers()) and self.idle()
        until(look, seconds, f'the answer "{word}"')

    def dialogs(self):
        with actions.DIALOGS.lock:
            return [d for d in actions.DIALOGS.items.values() if d["sid"] == self.sid and d["state"] == "pending"]

    def answer(self, dialog, action, **more):
        try:
            actions.DIALOGS.answer(dialog["id"], {"action": action, **more})
        except ValueError:
            pass        # still opening: the next look answers it

    def settle(self):
        """After a failed step: let the session come to rest, so the next step is judged on its own."""
        def resting():
            for d in self.dialogs():
                self.answer(d, "deny")
            return not self.dialogs() and (driver.registry_record(self.sid) or {}).get("status") in ("idle", "shell")
        try:
            if not driver.registry_record(self.sid):
                self.job = actions.resume(self.sid, FOLDER, profile=claude_profiles.get("a"))["job"]
            until(resting, 45, "rest")
        except Exception as e:
            print("claude check: the session didn't come to rest:", e, flush=True)

    # ---- what sess relies on ----
    def start(self):
        os.makedirs(FOLDER, exist_ok=True)
        profile = claude_profiles.get("a")
        if not trusted_above(FOLDER, profile):     # under a trusted folder Claude asks nothing
            driver.trust_workspace(FOLDER, profile=profile)
        command = ["claude", "--bg", *actions._launch_flags("default", "Simmer checks Claude", None), "--model", "haiku", "--",
                   KEEP_OUT + "\nRemember the code word: papaya. Reply with just the word: ready"]
        r = subprocess.run(command, cwd=FOLDER, capture_output=True, text=True, timeout=60, env=profile.env())
        self.job = actions._job_of(r.stdout + r.stderr)
        save(running={"job": self.job})
        if not self.job:
            raise AssertionError((r.stdout + r.stderr).strip()[:200] or "no session started")
        self.sid = actions._verified_launch(self.job, profile)
        save(running={"job": self.job, "sid": self.sid})
        try:
            until(lambda: any("ready" in a for a in self.answers()), 120, "the first answer")
        except AssertionError as e:
            raise Inconclusive(str(e)) from e

    def connecting_the_mod(self):
        until(lambda: mod_bridge.connected(self.sid), 20, "the connection")
        until(self.idle, 20, "the end of the first turn")

    def sending_a_message(self):
        text = "Reply with just the word: kiwi\n\n\tZażółć 👩‍💻 \"quoted\" /usr/bin\n\nend"
        result = self.send(text)
        self.said("kiwi")
        assert result.get("through") == "box", "it had to be typed"
        record = next((r for r, t in self.prompts() if "kiwi" in t), None)
        assert record and record["message"]["content"] == text, "the text arrived changed"
        assert (record.get("origin") or {}).get("kind") == "human" and record.get("turnOrigin") == "human", (
            f"it doesn't count as yours: {record.get('origin')}, turn {record.get('turnOrigin')}")

    def typing(self):
        text = "Reply with just the word: plum\n\n- typed\n- ż"
        driver.send(self.sid, self.job, text)
        self.said("plum")
        assert any(driver.same_text(t, text) for _, t in self.prompts()), "the text arrived changed"

    def stopping_a_turn(self):
        text, errors = "Write a very long story about a lighthouse.", []

        def send():
            try:
                self.send(text)
            except Exception as e:
                errors.append(e)
        thread = threading.Thread(target=send)
        thread.start()
        until(lambda: mod_bridge.turn_running(self.sid), 20, "the start of the turn")
        path = self.server.transcript_of(self.sid)
        result = self.server.stop_turn(self.sid, self.job, path, restore=True)
        thread.join(60)
        assert result.get("stopped"), "the turn went on"
        assert result.get("restored") == text, "the message didn't come back"
        assert not errors, str(errors)
        until(self.idle, 10, "the end of the turn")

    def going_back(self):
        def shown():
            rows = transcript.read_window(self.server.transcript_of(self.sid))["rows"]
            return [r["text"].strip() for r in rows if r["k"] == "prompt"]
        before = shown()        # without the message that was just taken back
        record = next(r for r, text in reversed(self.prompts()) if text.strip() == before[-1])
        assert self.server.rewind_through_mod(self.sid, record["uuid"]), "Claude refused"
        assert shown() == before[:-1], "the message is still there"

    def permission_cards(self):
        file = os.path.join(FOLDER, f"allowed-{uuid.uuid4().hex[:8]}")
        self.send(f"Run exactly this Bash command, nothing else: touch {file}\nThen reply with just the word: fig")
        card = until(self.dialogs, 60, "the card")[0]
        assert card["event"].get("tool_name") == "Bash", f"it asks about {card['event'].get('tool_name')}"
        self.said("fig", [card["event"]["tool_input"].get("command")])
        assert os.path.exists(file), "the allowed command didn't run"

    def question_cards(self):
        self.send('Ask me with the AskUserQuestion tool: "Which fruit?", options "Apple" and "Lime". '
                  "Then reply with just my choice in capital letters.")
        card = until(self.dialogs, 60, "the card")[0]
        assert card["event"].get("tool_name") == "AskUserQuestion", f"it asks about {card['event'].get('tool_name')}"
        question = card["event"]["tool_input"]["questions"][0]["question"]

        def choose():
            for d in self.dialogs():
                self.answer(d, "allow", answers={question: "Lime"})
            return any("LIME" in a for a in self.answers()) and self.idle()
        until(choose, 60, "the answer LIME")

    def background_commands(self):
        command = "sleep 301"
        self.send(f"Run the Bash command `{command}` with run_in_background true. Then reply with just the word: mango")
        self.said("mango", [command])
        path = self.server.transcript_of(self.sid)
        running = until(lambda: list(transcript.task_log(path).running(0)), 10, "the running command")
        self.server.api_stop_agent({"sid": self.sid, "id": running[0][0]})
        until(lambda: not list(transcript.task_log(path).running(0)), 15, "the end of the command")

    def subagents(self):
        command = "sleep 3"
        self.send("Use the Agent tool with run_in_background true and subagent_type general-purpose. Its prompt: \"Run the Bash "
                  f"command `{command}` in the foreground, 30 times, one call each. If a message gives you a word, write it as "
                  "text and go on.\" Then reply with just the word: peach")
        self.said("peach", [command])
        folder = os.path.splitext(self.server.transcript_of(self.sid))[0] + "/subagents"

        def log():
            for d in self.dialogs():
                self.answer(d, "allow" if d["event"]["tool_input"].get("command") == command else "deny")
            return next((p for p in glob.glob(folder + "/agent-*.jsonl") if command in open(p).read()), None)
        path = until(log, 60, "the subagent's start")
        agent = os.path.basename(path)[len("agent-"):-len(".jsonl")]
        self.server.api_tell_agent({"sid": self.sid, "id": agent, "text": "The word is cherry."})

        def told():
            log()
            rows = transcript.read_window(path, sidechain=True)["rows"]
            return any(r["k"] == "prompt" and "cherry" in r["text"] for r in rows)
        until(told, 60, "reading the message")
        self.server.api_stop_agent({"sid": self.sid, "id": agent, "type": "general-purpose", "started": time.time()})
        parent = self.server.transcript_of(self.sid)
        until(lambda: any(key[0] == agent for key in transcript.task_log(parent).completions), 20, "the subagent's end")
        until(self.idle, 60, "the end of the turn")

    def waking_up(self):
        actions.stop(self.job, profile=claude_profiles.get("a"))
        until(lambda: not driver.registry_record(self.sid), 20, "closing")
        woken = actions.resume(self.sid, FOLDER, profile=claude_profiles.get("a"))
        if woken["sid"] != self.sid:
            self.copies.append((woken["job"], woken["sid"]))
            save(copies=self.copies)
            raise AssertionError("it became another session: " + " ".join(woken["output"].split())[:200])
        self.job = woken["job"]
        save(running={"job": self.job, "sid": self.sid})
        until(lambda: mod_bridge.connected(self.sid), 30, "the connection")
        until(self.idle, 20, "being ready")
        self.send("What is the code word? Reply with just that word.")
        self.said("papaya")

    def trust_question(self):
        os.makedirs(UNTRUSTED, exist_ok=True)
        if trusted_above(UNTRUSTED, claude_profiles.get("a")):
            print("claude check: the trust question is skipped, a folder above it is trusted", flush=True)
            return
        terminal = driver._Terminal(["claude", "--model", "haiku", "--safe-mode"], cwd=UNTRUSTED, cols=160,
                                    env=claude_profiles.get("a").env())
        driver.HELPERS.add(terminal.process.pid)
        try:
            seen = terminal.pump(20, lambda: any(driver._is_trust_footer(r) for r in driver._visible_rows(terminal)))
            assert seen, "the question looks different"
            terminal.pump(0.5)
            assert driver._workspace_trust_selection(terminal, UNTRUSTED) == "exit", "its options look different"
            terminal.write(b"\x1b")
            terminal.pump(3)
        finally:
            terminal.close()
            driver.HELPERS.discard(terminal.process.pid)

    def run(self):
        before = defaults()
        steps = (self.connecting_the_mod, self.sending_a_message, self.typing, self.stopping_a_turn, self.going_back,
                 self.permission_cards, self.question_cards, self.background_commands, self.subagents, self.waking_up,
                 self.trust_question)
        try:
            self.start()
            for step in steps:
                started = time.monotonic()
                try:
                    step()
                except Exception as e:
                    self.failed.append({"step": step.__name__.replace("_", " "), "why": f"{type(e).__name__}: {e}"[:300]})
                    self.settle()
                print(f"claude check: {step.__name__.replace('_', ' ')} {time.monotonic() - started:.1f}s "
                      + ("FAILED " + self.failed[-1]["why"] if self.failed and
                         self.failed[-1]["step"] == step.__name__.replace("_", " ") else "ok"), flush=True)
        except Inconclusive:
            raise
        except Exception as e:
            self.failed.append({"step": "starting a session", "why": f"{type(e).__name__}: {e}"[:300]})
        finally:
            for job, sid in [(self.job, self.sid), *self.copies]:
                remove(job, sid)
            for path in glob.glob(os.path.join(FOLDER, "allowed-*")):
                os.unlink(path)
            save(running=None, copies=[])
        if defaults() != before:
            self.failed.append({"step": "leaving your default model alone", "why": "Claude's defaults changed during the check"})
        return self.failed


def trusted_above(folder, profile):
    """Whether Claude already trusts this folder or one above it (then it shows no trust question there)."""
    try:
        projects = json.loads(profile.config.read_text()).get("projects", {})
    except (OSError, ValueError, AttributeError):
        return False
    path = Path(folder).resolve()
    return isinstance(projects, dict) and any(
        (projects.get(str(p)) or {}).get("hasTrustDialogAccepted") is True for p in (path, *path.parents))


def ready_to_check():
    """Only after the user finished the setup page, and only with a working login: a logged-out Claude would make
    every step fail and look like a broken update."""
    import defaults as settings
    if not settings.load()["setup_done"]:
        return False
    problem = actions.account_unavailable(claude_profiles.get("a"))
    if problem:
        raise Inconclusive(problem)
    return True


def due(state, version, now):
    return bool(version) and (version != state.get("version") or now >= (state.get("again_at") or float("inf")))


def once(server):
    state, version = load(), installed()
    check_uploads(state, version)
    leftover = state.get("running") or {}
    for job, sid in [(leftover.get("job"), leftover.get("sid")), *state.get("copies", [])]:
        if job or sid:
            remove(job, sid)        # sess was restarted in the middle of a check
    if leftover or state.get("copies"):
        save(running=None, copies=[])
    if not due(state, version, time.time()):
        return None
    attempts = state.get("attempts", 0) if version == state.get("version") else 0
    try:
        if not ready_to_check():
            return None
        failed = Check(server).run()
    except Inconclusive as e:
        save(version=version, at=time.time(), failed=[], attempts=attempts, again_at=time.time() + 3600, note=str(e))
        return None
    # A single failure can be chance. Only the second one in a row is shown.
    again = time.time() + RETRY if failed and attempts < 1 else None
    save(version=version, at=time.time(), failed=failed, attempts=attempts + 1, again_at=again, note=None)
    actions.DIALOGS.bump()
    return failed


def loop(server):
    time.sleep(60)
    while True:
        try:
            once(server)
        except Exception as e:
            print("claude check:", repr(e), file=sys.stderr, flush=True)
        time.sleep(EVERY)
