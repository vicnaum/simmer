"""The bridge to sess's mod, with a stand-in for the mod."""
import http.client
import json
import os
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

import driver
import mod_bridge
import server
import transcript
import usage_ledger


class Mod(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("sess", timeout=10)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(10)
        self.sock.connect(self.path)

    def ask(self, path, body):
        self.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        return json.loads(self.getresponse().read())

    def serve(self, sid, answer, count=1):
        def work():
            while self.left > 0:
                if "n" in (c := self.ask("/next", {"sid": sid})):
                    self.left -= 1
                    self.got.append(c)
                    if (value := answer(c)) is not None:
                        self.ask("/done", {"n": c["n"], "value": value})
        self.left, self.got = count, []
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        return thread


class BridgeTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))
        self.enterContext(patch.object(mod_bridge, "SOCKET", os.path.join(folder, "mod.sock")))
        self.enterContext(patch.object(mod_bridge, "MOD", os.path.join(folder, "mod")))
        mod_bridge._sessions.clear()
        running = mod_bridge.start()
        self.addCleanup(running.server_close)
        self.addCleanup(running.shutdown)

    def mod(self):
        mod = Mod(mod_bridge.SOCKET)
        self.addCleanup(mod.close)
        return mod

    def wait(self, sid, generation=1):
        with mod_bridge._changed:
            self.assertTrue(mod_bridge._changed.wait_for(
                lambda: (s := mod_bridge._sessions.get(sid)) and s.waiting and s.generation >= generation, 5))

    def test_a_command_goes_out_and_its_answer_comes_back(self):
        mod = self.mod()
        mod.serve("a", lambda c: {"sent": c["text"]})
        self.wait("a")
        self.assertEqual(mod_bridge.call("a", "send", text="zażółć\n" * 2000), {"sent": "zażółć\n" * 2000})

    def test_without_the_mod_nothing_is_sent(self):
        with self.assertRaises(mod_bridge.NotSent):
            mod_bridge.call("nobody", "send", text="x")

    def test_no_answer_after_the_handover_is_not_the_same_as_not_sent(self):
        self.mod().serve("a", lambda _c: None)
        self.wait("a")
        with self.assertRaises(mod_bridge.Unanswered):
            mod_bridge.call("a", "send", timeout=0.1, text="x")

    def test_a_closed_session_never_takes_a_command(self):
        dead = self.mod()
        dead.request("POST", "/next", json.dumps({"sid": "a"}))
        self.wait("a")
        dead.close()
        with self.assertRaises(mod_bridge.NotSent):
            mod_bridge.call("a", "send", text="x")
        mod = self.mod()
        mod.serve("a", lambda _c: {"sent": True})
        self.wait("a", 2)
        self.assertEqual(mod_bridge.call("a", "send", text="y"), {"sent": True})
        self.assertEqual([c["text"] for c in mod.got], ["y"])       # the abandoned one is gone for good

    def test_the_newest_connection_replaces_the_old_one(self):
        old, answer = self.mod(), []
        thread = threading.Thread(target=lambda: answer.append(old.ask("/next", {"sid": "a"})))
        thread.start()
        self.wait("a")
        self.mod().serve("a", lambda _c: {"sent": True})
        thread.join(5)
        self.assertEqual(answer, [{"replaced": True}])

    def test_install_fills_in_the_socket_and_only_rewrites_changes(self):
        module = os.path.join(mod_bridge.MOD, "hooks", "register.ts")
        with open(module) as f:
            self.assertIn(f'const SOCKET = {json.dumps(mod_bridge.SOCKET)}\n', f.read())
        before = os.stat(module).st_mtime_ns
        mod_bridge.install()
        self.assertEqual(os.stat(module).st_mtime_ns, before)
        self.assertEqual(os.stat(mod_bridge.SOCKET).st_mode & 0o777, 0o600)
        self.assertEqual(mod_bridge.flags(), ["--plugin-dir", mod_bridge.MOD])


class RoutingTests(unittest.TestCase):
    def test_what_claude_only_handles_when_typed_is_typed(self):
        for text in ("/compact", "!ls", "# note", "ultracode: fix it", "", "  "):
            self.assertFalse(mod_bridge.can_send(text, []), text)
        self.assertFalse(mod_bridge.can_send("what is this?", ["/tmp/a.png"]))
        for text in ("hello", "mail me at a@b.pl", "1/2 of it", "see ~/github/sess", "look at @src/main.py", "it costs $5!\n\nline"):
            self.assertTrue(mod_bridge.can_send(text, []), text)

    def send(self, outcome, text="hello"):
        with patch.object(mod_bridge, "connected", return_value=True), \
                patch.object(driver, "_check_not_waiting", return_value={"status": "idle"}), \
                patch.object(mod_bridge, "call", side_effect=outcome if isinstance(outcome, type) else None,
                             return_value=outcome):
            return server.send_through_mod("s", "j", text, [], lambda: None, False)

    def test_it_is_typed_only_when_the_mod_never_got_it(self):
        self.assertIsNone(self.send(mod_bridge.NotSent))
        self.assertTrue(self.send(mod_bridge.Unanswered)[0]["submitted"])
        self.assertTrue(self.send({"sent": True})[0]["submitted"])
        self.assertTrue(self.send({"queued": True})[0]["claude_queued"])
        with self.assertRaises(driver.DriverError) as busy:
            self.send({"busy": True})
        self.assertTrue(server.retryable_delivery(busy.exception))
        with self.assertRaisesRegex(driver.DriverError, "not now"):
            self.send({"drop": "not now"})

    def test_stop_presses_esc_when_the_mod_has_no_turn(self):
        for outcome in ({"stopped": False}, None):
            with patch.object(mod_bridge, "call", side_effect=None if outcome else mod_bridge.NotSent,
                              return_value=outcome):
                self.assertIsNone(server.stop_through_mod("s", "j", None, []))

    def test_only_an_unanswered_message_comes_back(self):
        prompt = {"type": "user", "promptSource": "system", "message": {"content": "my text"},
                  "origin": {"kind": "plugin", "name": "sess", "asUser": True}}
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl") as f:
            f.write(json.dumps(prompt) + "\n")
            f.flush()
            self.assertEqual(server.unanswered_prompt(f.name, ["other", "my text"]), "my text")
            self.assertIsNone(server.unanswered_prompt(f.name, ["other"]))
            f.write(json.dumps({"type": "assistant", "message": {"content": []}}) + "\n")
            f.flush()
            self.assertIsNone(server.unanswered_prompt(f.name, ["my text"]))


class OriginTests(unittest.TestCase):
    """Recorded by Claude Code 2.1.351 for messages sess sent through its mod."""
    ours = {"kind": "plugin", "name": "sess", "asUser": True}

    def prompt(self, origin):
        return {"type": "user", "message": {"role": "user", "content": "hello"}, "origin": origin,
                "promptSource": "system", "turnOrigin": "system"}

    def test_a_message_sent_from_sess_is_the_users(self):
        record = self.prompt(self.ours)
        self.assertEqual(transcript.human_input(record), ("hello", []))
        self.assertEqual(transcript.spoken_text(record), ("user", "hello"))
        self.assertEqual(transcript.rows_from_record(record, 0)[0]["source"], "typed")
        self.assertEqual(usage_ledger._prompt_source(record), "typed")

    def test_another_plugins_message_is_not(self):
        for origin in ({**self.ours, "name": "other"}, {"kind": "plugin", "name": "sess"}):
            record = self.prompt(origin)
            self.assertIsNone(transcript.human_input(record))
            self.assertIsNone(usage_ledger._prompt_source(record))

    def test_a_mid_turn_message_is_shown_as_the_users(self):
        record = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "also this",
                                                       "origin": self.ours, "sentAs": "system"}}
        self.assertEqual([r["k"] for r in transcript.rows_from_record(record, 0)], ["prompt"])


if __name__ == "__main__":
    unittest.main()
