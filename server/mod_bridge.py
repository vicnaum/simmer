"""Talks to sess's mod inside Claude Code (mod/, docs/claude.md) over a unix socket only this user can open.

The mod keeps one request open per session (/next) and gets commands as its answer. Its result comes back on /done.
NotSent means the command never reached Claude, so typing into the terminal is still safe. Unanswered means it was
handed over but nothing came back: never send it a second way, look in the transcript."""
from collections import deque
from http.server import BaseHTTPRequestHandler
import itertools
import json
import os
import select
import shutil
import socket
import socketserver
import sys
import threading
import time

import actions

HERE = os.path.dirname(os.path.abspath(__file__))
MOD = os.path.join(actions.SESS, "mod")
SOCKET = os.path.join(actions.SESS, "mod.sock")
POLL = 25


class NotSent(Exception):
    pass


class Unanswered(Exception):
    pass


class _Command:
    def __init__(self, n, body):
        self.n, self.body = n, body
        self.handed, self.done = threading.Event(), threading.Event()
        self.value = None


class _Session:
    def __init__(self):
        self.generation, self.waiting, self.seen = 0, False, 0.0
        self.queue = deque()
        self.running, self.version = None, (None, -1)      # is a turn running? None: the mod can't tell


_changed = threading.Condition()
_sessions, _open = {}, {}
_numbers = itertools.count(1)


def connected(sid):
    """The mod waits for a command, or just took one and is about to ask again."""
    with _changed:
        s = _sessions.get(sid)
        return bool(s and (s.waiting or time.monotonic() - s.seen < 1))


def turn_running(sid):
    """Claude's own word on whether the main conversation is in a turn, or None. The transcript can't always tell:
    a stopped or taken-back message looks like a turn that is still open."""
    with _changed:
        s = _sessions.get(sid)
        return s.running if s and (s.waiting or time.monotonic() - s.seen < 1) else None


def _note_turn(s, body):
    version = body.get("load"), body.get("changes", 0)
    if version[0] == s.version[0] and version[1] < s.version[1]:
        return False        # an older report that arrived late
    running = body.get("running") if isinstance(body.get("running"), bool) else None
    changed, s.running, s.version = running != s.running, running, version
    return changed


def call(sid, op, *, timeout=10, **body):
    if not connected(sid):
        raise NotSent("the mod isn't connected")
    with _changed:
        command = _Command(next(_numbers), {**body, "op": op})
        _open[command.n] = command
        _sessions[sid].queue.append(command)
        _changed.notify_all()
    try:
        if not command.handed.wait(2):
            with _changed:
                if command in _sessions[sid].queue:
                    _sessions[sid].queue.remove(command)
                    raise NotSent("the mod didn't take the command")
            command.handed.wait(2)      # being written right now
            if not command.handed.is_set():
                raise Unanswered("the command may have reached Claude")
        if not command.done.wait(timeout):
            raise Unanswered("Claude took the command but didn't answer")
    finally:
        _open.pop(command.n, None)
    return command.value if isinstance(command.value, dict) else {}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def address_string(self):
        return "mod"

    def log_message(self, *_args):
        pass

    def reply(self, value):
        raw = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        self.wfile.flush()

    def gone(self):
        """A closed session leaves its request behind. It must not take a command."""
        if not select.select([self.connection], [], [], 0)[0]:
            return False
        try:
            return not self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
        except BlockingIOError:
            return False
        except OSError:
            return True

    def do_POST(self):
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            if self.path == "/next":
                self.next_command(str(body["sid"]), body)
            elif self.path == "/turn":
                with _changed:
                    changed = _note_turn(_sessions.setdefault(str(body["sid"]), _Session()), body)
                if changed:
                    actions.DIALOGS.bump()
                self.reply({})
            elif self.path == "/done":
                if command := _open.get(body.get("n")):
                    command.value = body.get("value")
                    command.done.set()
                self.reply({})
            else:
                self.send_error(404)
        except (OSError, ValueError, KeyError, TypeError):
            self.close_connection = True

    def next_command(self, sid, body):
        end, command = time.monotonic() + POLL, None
        with _changed:
            s = _sessions.setdefault(sid, _Session())
            if not s.waiting and time.monotonic() - s.seen >= 1:
                actions.DIALOGS.bump()      # the page shows more buttons now
            _note_turn(s, body)
            s.generation += 1
            mine, s.waiting = s.generation, True
            _changed.notify_all()
            while s.generation == mine and time.monotonic() < end:
                if self.gone():
                    s.waiting = False
                    actions.DIALOGS.bump()
                    self.close_connection = True
                    return
                if s.queue:
                    command = s.queue.popleft()
                    break
                _changed.wait(0.5)
            if s.generation == mine:
                s.waiting, s.seen = False, time.monotonic()
            replaced = s.generation != mine
        if command is None:
            return self.reply({"replaced": True} if replaced else {})
        try:
            self.reply({**command.body, "n": command.n})
        except OSError:
            with _changed:
                s.queue.appendleft(command)     # the next request takes it, or call() gives up on it
            raise
        command.handed.set()


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

    def handle_error(self, *_args):
        pass


def install():
    """Copy the mod to a place that outlives app updates: sessions keep its path as a saved option."""
    for folder, _, names in os.walk(os.path.join(HERE, "mod")):
        target = os.path.join(MOD, os.path.relpath(folder, os.path.join(HERE, "mod")))
        os.makedirs(target, exist_ok=True)
        for name in names:
            if name.startswith("."):
                continue        # Finder's .DS_Store is binary and stopped the server from starting
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                text = f.read().replace("'__SESS_SOCKET__'", json.dumps(SOCKET))
            path = os.path.join(target, name)
            try:
                with open(path, encoding="utf-8") as f:
                    if f.read() == text:
                        continue        # Claude reloads a changed mod in running sessions
            except OSError:
                pass
            with open(path + ".new", "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(path + ".new", path)


def flags():
    return ["--plugin-dir", MOD] if os.path.isfile(os.path.join(MOD, "hooks", "register.ts")) else []


def start():
    """Without the socket everything still works by typing."""
    try:
        install()
        if os.path.exists(SOCKET):
            os.unlink(SOCKET)
        old = os.umask(0o177)
        try:
            server = _Server(SOCKET, _Handler)
        finally:
            os.umask(old)
    except OSError as e:
        print(f"sess: Claude can't be driven through the mod, typing instead: {e}", file=sys.stderr)
        return None
    threading.Thread(target=server.serve_forever, daemon=True, name="mod-bridge").start()
    return server
