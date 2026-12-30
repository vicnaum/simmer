"""Loopback HTTP tests with fake sessions and isolated files."""
import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import http.client
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import events
import server


def read_event(response):
    lines = []
    while True:
        line = response.readline()
        if not line:
            raise EOFError
        if line == b"\n":
            break
        lines.append(line)
    ident, event, data = lines
    assert ident.startswith(b"id: ")
    return event, json.loads(data[6:])


def receive(response, name):
    event, data = read_event(response)
    assert event == f"event: {name}\n".encode(), event
    return data


class StreamTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.row = dict(key="branch", sid="s", title="A", first_prompt="unused")
        self.data = dict(projects=[dict(cwd="/p", sessions=[self.row])], usage={}, warnings=[],
                         dialogs=[], totals={}, codex=True, codex_models=[], days=30, now=0)
        self.snapshot = Mock(return_value=self.data)
        self.hub = events.Hub(self.snapshot, server.event_conversation, lambda: 1)
        self.patch(server, "EVENTS", self.hub)
        self.patch(server, "TOKEN", "token")
        self.patch(events.outbox, "load", lambda: {})
        self.patch(events, "DIST", self.root.resolve())

        class Handler(server.Handler):
            days = 30

        self.http = server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        Handler.port = self.http.server_port
        self.origin = f"http://127.0.0.1:{Handler.port}"
        threading.Thread(target=self.http.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.addCleanup(self.wait_idle)

    def patch(self, obj, key, value):
        p = patch.object(obj, key, value)
        p.start()
        self.addCleanup(p.stop)

    def wait_idle(self):
        for worker in (self.hub.worker, self.hub.watcher):
            if worker:
                worker.join(3)
                self.assertFalse(worker.is_alive())
        self.assertFalse(self.hub.pages)

    def request(self, path, headers=None, body=None):
        c = http.client.HTTPConnection(*self.http.server_address, timeout=4)
        self.addCleanup(c.close)
        c.request("POST" if body else "GET", path, body=body, headers=headers or {})
        response = c.getresponse()
        self.addCleanup(response.close)
        return response

    def stream(self, query="", initial=None):
        r = self.request("/api/events" + query, {"Origin": self.origin})
        self.assertEqual(r.getheader("Content-Type"), "text/event-stream; charset=utf-8")
        hello = receive(r, "hello")
        self.assertEqual(hello["v"], 1)
        self.assertEqual(hello["boot"], events.BOOT)
        if initial:
            # The conversation watcher and the list run independently. Require
            # both initial events, whichever thread sends first.
            pair = dict(read_event(r) for _ in range(2))
            event = f"event: {initial}\n".encode()
            self.assertEqual(set(pair), {b"event: snapshot\n", event})
            snapshot = pair[b"event: snapshot\n"]
        else:
            snapshot = receive(r, "snapshot")
        self.assertEqual(snapshot["order"], ["/p"])
        self.assertEqual(snapshot["projects"]["/p"]["sessions"], ["branch"])
        self.assertNotIn("first_prompt", snapshot["sessions"]["branch"])
        return (r, pair[event]) if initial else r

    def test_share_snapshot_and_immediate_post(self):
        self.assertFalse(self.snapshot.called)
        a, b = self.stream("?days=30"), self.stream()
        self.assertEqual(self.snapshot.call_count, 1)

        def rename(*args, **kwargs):
            self.row["title"] = "B"

        api = Mock()
        api.STORE.rename.side_effect = rename
        self.patch(server.skills_api, "require", lambda: api)
        headers = {"Content-Type": "application/json", "Origin": self.origin, "X-Sess-Token": "token"}
        start = time.monotonic()
        self.assertEqual(self.request("/api/rename", headers, '{"key":"branch","name":"B"}').status, 200)
        for response in (a, b):
            self.assertEqual(receive(response, "patch"), {"sessions": {"branch": {"title": "B"}}})
        self.assertLess(time.monotonic() - start, .9)
        self.snapshot.assert_called_with(30, force=True)
        a.close()
        b.close()
        self.wait_idle()

    def test_account_and_both_windows_reach_react(self):
        self.row["account"] = "b"
        self.data["usage"] = {"claude": {"week": 75}, "claude-b": {"week": 30, "five_hour": 42, "five_resets": 99}}
        snapshot = events.normalize(self.data)
        self.assertEqual(snapshot["sessions"]["branch"]["account"], "b")
        self.assertEqual(snapshot["usage"], self.data["usage"])

    def test_the_auto_slim_setting_reaches_react_and_patches(self):
        self.assertIs(events.normalize(self.data)["auto_slim"], True)
        before = events.normalize(self.data)
        self.data["auto_slim"] = False
        self.assertEqual(events.changes(before, events.normalize(self.data)), {"auto_slim": False})

    def test_a_new_page_shows_the_last_list_while_the_next_one_is_still_being_built(self):
        first = self.stream()
        building, go_on = threading.Event(), threading.Event()
        self.addCleanup(go_on.set)

        def slow(*_args, **_kw):
            building.set()
            go_on.wait(10)
            self.row["title"] = "renamed"
            return self.data
        self.snapshot.side_effect = slow
        self.hub.changed()
        self.assertTrue(building.wait(5))
        start = time.monotonic()
        second = self.stream()              # gets its list although the next one is stuck
        self.assertLess(time.monotonic() - start, 2)
        go_on.set()
        for page in (first, second):
            self.assertEqual(receive(page, "patch")["sessions"], {"branch": {"title": "renamed"}})

    def test_a_list_from_long_ago_is_not_shown(self):
        self.hub.latest = {30: (time.time() - events.LATEST_FOR - 1, {"order": ["/old"]})}
        self.stream()                       # checks that the order is the present one

    def test_idle_and_removal(self):
        self.data["usage"] = {"claude": {"week": 10, "pace": 1}}
        before = events.normalize(self.data)
        self.data["usage"]["claude"]["pace"] = 2
        self.data["now"] += 60
        self.assertEqual(events.changes(before, events.normalize(self.data)), {})
        self.data["projects"].clear()
        self.assertEqual(events.changes(before, events.normalize(self.data)),
                         dict(sessions={"branch": None}, projects={"/p": None}, order=[]))

    def test_slow_codex_read_does_not_block_patches(self):
        self.hub.distill = Mock(return_value={"active": False})
        started = threading.Event()
        release = threading.Event()

        def read(tid):
            started.set()
            release.wait(5)
            return None, "new", [{"text": "line"}], {}

        self.patch(server.BRIDGE, "read", read)
        try:
            response = self.stream("?sid=codex:s&conv=old")
            self.assertTrue(started.wait(1))
            self.row.pop("title")
            self.hub.changed()
            self.assertEqual(receive(response, "patch"), {"sessions": {"branch": {"title": None}}})
        finally:
            release.set()
        self.assertEqual(receive(response, "conv"),
                         dict(sid="codex:s", end="new", rows=[{"text": "line"}], replace=True, start=None))
        self.hub.distill.assert_not_called()

    def test_distill_matches_get_and_changes_without_transcript_growth(self):
        sid = "11111111-1111-4111-8111-111111111111"
        self.patch(server.actions, "SESS", str(self.root))
        self.patch(server, "live_rec", lambda actor: None)
        self.patch(server, "transcript_of", lambda actor: None)
        self.patch(server, "distill_plan_status", lambda *args: (None, None))
        self.hub.distill = server.distill_status
        self.hub.conversation = Mock(return_value={"rows": [], "end": "same"})
        work = server.distill_file(sid, "work.json")
        work.parent.mkdir()
        response, first = self.stream("?sid=" + sid + "&conv=same", initial="distill")

        def check_status(data):
            status = json.loads(self.request("/api/distill?sid=" + sid).read())
            self.assertEqual(data, dict(sid=sid, **status))

        check_status(first)
        # An unchanged poll must deliver only the new activity.
        self.hub.conversation.return_value = {"rows": [], "end": "same", "activity": {"status": "idle"}}
        self.hub.changed()
        self.assertEqual(receive(response, "activity"), {"sid": sid, "status": "idle"})
        work.write_text(json.dumps(dict(id="job", mode="fork", actor=sid, discussion_after=0,
                                        size={}, goal="shorten", error=None)))
        self.hub.changed()
        check_status(receive(response, "distill"))
        server.distill_file(sid, "result.json").write_text('{"id":"job","fork":"new"}')
        work.unlink()
        self.hub.changed()
        check_status(receive(response, "distill"))

    def test_cost_and_outbox_do_not_mutate_source(self):
        cost = dict(first=1, last=2, usd=3, tokens={"total": 42}, unpriced_requests=0)
        self.row["api_cost"] = dict(cost, members=[dict(sid="s", cost=cost), dict(sid="old", cost=cost)])
        receipt = {"sid": "s", "after": 123, "attempted_text": "duplicate"}
        box = {"s": [dict(text="message", state="delivered", receipt=receipt)]}
        row = events.session_row(self.row, box)
        self.assertNotIn("members", row["api_cost"])
        self.assertNotIn("tokens", row["api_cost"])
        self.assertEqual(row["api_cost"]["current"], {"usd": 3, "unpriced_requests": 0})
        self.assertEqual(row["outbox"][0]["receipt"], {"sid": "s", "after": 123})
        self.assertIn("attempted_text", receipt)
        self.assertIn("tokens", cost)

    def test_hover_cost_matches_stream_and_invalidates_on_detail_change(self):
        member = dict(first=1, last=2, usd=None, tokens={"total": 42, "input": 20}, unpriced_requests=1)
        cost = self.row["api_cost"] = dict(member, members=[dict(sid="s", cost=member)])
        self.patch(server, "session_snapshot", self.snapshot)
        before = events.normalize(self.data)
        summary = before["sessions"]["branch"]["api_cost"]
        self.assertEqual(summary["tokens"], {"total": 42})
        self.assertEqual(summary["current"]["tokens"], {"total": 42})
        response = self.request("/api/branch-cost?key=branch&days=3650")
        self.assertEqual(json.loads(response.read()), dict(key="branch", sid="s", api_cost=cost,
                                                           version=summary["version"]))
        self.snapshot.assert_called_once_with(3650)
        member["last"] += 1
        after = events.normalize(self.data)
        updated = after["sessions"]["branch"]["api_cost"]
        self.assertNotEqual(updated["version"], summary["version"])
        self.assertEqual(events.changes(before, after), {"sessions": {"branch": {"api_cost": updated}}})
        self.assertEqual(self.request("/api/branch-cost?key=unknown").status, 404)
        self.assertEqual(self.request("/api/branch-cost?key=branch&days=nan").status, 400)
        self.assertEqual(self.request("/api/branch-cost").status, 400)

    def test_conversation_cursor_activity_rewind(self):
        path = self.root / "sample.jsonl"
        record = '{"uuid":"a","type":"user","message":{"role":"user","content":"one"}}\n'
        path.write_text(record)
        self.patch(server, "transcript_of", lambda sid: str(path))
        activity = Mock(return_value={"status": "idle"})
        self.patch(server, "transcript_activity", activity)
        self.patch(server, "distill_rewound_end", lambda *args: None)

        def window(after=""):
            url = "/api/transcript?sid=s" + ("&after=" + after if after else "")
            return dict(json.loads(self.request(url).read()), sid="s")

        first = window()
        r, initial = self.stream("?sid=s&conv=" + first["end"], initial="activity")
        self.assertEqual(initial, dict(sid="s", status="idle"))
        with path.open("a") as f:
            f.write(record.replace('"a"', '"b"').replace("one", "two"))
        self.hub.changed()
        second = receive(r, "conv")
        self.assertEqual(second, window(first["end"]))
        activity.return_value = {"status": "busy"}
        self.hub.changed()
        self.assertEqual(receive(r, "activity"), dict(sid="s", status="busy"))
        path.write_text(record)
        self.hub.changed()
        replaced = receive(r, "conv")
        self.assertTrue(replaced["replace"])
        self.assertEqual(replaced, window(second["end"]))

    def test_slow_reader(self):
        self.patch(events, "WRITE_TIMEOUT", .2)
        self.row["title"] = "x" * (12 * 1024 * 1024)
        sock = socket.socket()
        self.addCleanup(sock.close)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.settimeout(3)
        sock.connect(self.http.server_address)
        sock.sendall(f"GET /api/events HTTP/1.0\r\nHost: 127.0.0.1:{self.http.server_port}\r\n\r\n".encode())
        self.assertIn(b"200", sock.recv(1024))
        self.assertTrue(sock.recv(1024))
        self.wait_idle()

    def test_headers_and_assets(self):
        (self.root / "index.html").write_text("__SESS_TOKEN__")
        assets = self.root / "assets"
        assets.mkdir()
        (assets / "main-1234abcd.js").write_text("ok")
        (assets / "link-1234abcd.js").symlink_to(Path(__file__).resolve())
        self.assertEqual(self.request("/next", {"Host": "invalid"}).status, 403)
        self.assertEqual(self.request("/next", {"Sec-Fetch-Site": "cross-site"}).status, 200)   # a link from another app
        for path in ("/api/events", "/api/branch-cost"):
            for header in ({"Host": "invalid"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
                self.assertEqual(self.request(path, header).status, 403)
        for path in ("/next/../server.py", "/next/%2e%2e/server.py", "/next/assets/link-1234abcd.js"):
            self.assertEqual(self.request(path).status, 404)
        for path in ("/", "/index.html", "/next", "/next/", "/next/index.html"):
            r = self.request(path)
            self.assertEqual(r.read(), b"token")
            self.assertEqual(r.getheader("Cache-Control"), "no-store")
            self.assertEqual(r.getheader("Content-Security-Policy"), "frame-ancestors " + events.CHROMEX)
        for path in ("/api/token", "/next/assets/main-1234abcd.js", "/next/missing"):
            r = self.request(path)
            self.assertEqual(r.getheader("X-Frame-Options"), "DENY")
            self.assertEqual(r.getheader("Content-Security-Policy"), "frame-ancestors 'none'")
            r.read()
        asset = self.request("/next/assets/main-1234abcd.js")
        self.assertIn("immutable", asset.getheader("Cache-Control"))
        self.assertEqual(asset.read(), b"ok")


class ListRhythmTest(unittest.TestCase):
    def test_a_slow_list_rests_but_the_users_own_action_shows_at_once(self):
        built, revision = [], [0]
        first, second = threading.Event(), threading.Event()

        def snapshot(days, force=False):
            built.append(force)
            time.sleep(.25)
            (second if force else first).set()
            return {"projects": [], "rev": revision[0]}

        def current():
            revision[0] += 1            # agents at work: something is different every time
            return revision[0]
        hub = events.Hub(snapshot, lambda *_: {}, current)
        hub.pages.add(events.Page(7, None, None))
        with patch.object(events, "normalize", side_effect=lambda d: d):
            worker = threading.Thread(target=hub._run, args=(0,), daemon=True)
            worker.start()
            self.assertTrue(first.wait(5))
            time.sleep(.2)
            self.assertEqual(built, [False])
            hub.changed()
            self.assertTrue(second.wait(5))
            self.assertEqual(built, [False, True])
            with hub.condition:
                hub.pages.clear()
                hub.condition.notify_all()
            worker.join(5)
        self.assertFalse(worker.is_alive())

    def test_a_list_that_takes_longer_than_its_interval_still_rests(self):
        clock, built = [100.0], []
        hub = events.Hub(None, lambda *_: {}, None)
        hub.pages.add(events.Page(7, None, None))

        def snapshot(days, force=False):
            built.append(clock[0])
            clock[0] += 6                   # a busy Mac
            return {"projects": [], "rev": 1}

        def turn(*_args, **_kw):            # stands in for the wait of one second between two looks
            clock[0] += 1
            if clock[0] > 160:
                hub.pages.clear()
        hub.snapshot, hub.revision = snapshot, lambda: clock[0]
        with patch.object(events, "normalize", side_effect=lambda d: d), \
                patch.object(events.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(hub.condition, "wait_for", side_effect=turn):
            hub._run(0)
        gaps = [b - a - 6 for a, b in zip(built, built[1:])]
        self.assertTrue(gaps and all(8 <= g <= 10 for g in gaps), gaps)

    def test_a_question_to_the_user_does_not_wait_for_the_next_list(self):
        dialogs, seen = server.actions.Dialogs(), []
        dialogs.urgent = lambda: seen.append(dialogs.lock.locked())
        dialogs.add({"session_id": "s", "hook_event_name": "PermissionRequest"})
        self.assertEqual(seen, [False])     # told once, and never while the store is locked
        self.assertEqual(server.actions.DIALOGS.urgent, server.EVENTS.changed)
