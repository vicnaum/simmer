"""A step started from the page can always be asked for: how far it is, how it ended, or that it never started."""
import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import http.client
import json
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import patch

import actions
import server
import steps


class StepsTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(actions, "SESS", self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(patch.object(steps, "_steps", {}))
        self.enterContext(patch.object(steps, "_before", None))
        self.enterContext(patch.object(server, "TOKEN", "token"))
        self.http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.enterContext(patch.object(server.Handler, "port", self.http.server_port))
        threading.Thread(target=self.http.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.id = str(uuid.uuid4())

    def call(self, path, body=None, timeout=5):
        origin = f"http://127.0.0.1:{self.http.server_port}"
        c = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=timeout)
        self.addCleanup(c.close)
        c.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None,
                  {"Content-Type": "application/json", "Origin": origin, "X-Sess-Token": "token"})
        r = c.getresponse()
        return r.status, json.loads(r.read())

    def ask(self):
        return self.call("/api/step", {"id": self.id})[1]

    def test_a_page_that_stopped_waiting_still_learns_how_it_ended(self):
        go_on = threading.Event()
        self.addCleanup(go_on.set)

        def slow(body):
            self.assertNotIn("step", body)
            steps.phase("Making the smaller copy")
            go_on.wait(10)
            return {"ok": True, "sid": "new", "fork": "new"}
        with patch.object(server, "api_resume", side_effect=slow) as resume:
            with self.assertRaises(TimeoutError):
                self.call("/api/resume", {"sid": "old", "slim": "strip", "step": self.id}, timeout=.5)
            step = self.call("/api/step?sid=old")[1]["step"]
            self.assertEqual((step["id"], step["phase"], step["slim"], step["action"]),
                             (self.id, "Making the smaller copy", True, "resume"))
            self.assertIsNone(self.call("/api/step?sid=other")[1]["step"])
            self.assertEqual(self.ask()["state"], "running")
            go_on.set()
            end = time.time() + 5
            while (step := self.ask())["state"] == "running" and time.time() < end:
                time.sleep(.02)
            resume.assert_called_once()
        self.assertEqual((step["state"], step["status"], step["result"]["fork"]), ("done", 200, "new"))
        self.assertIsNone(self.call("/api/step?sid=old")[1]["step"])

    def test_a_failure_is_kept_with_its_reason(self):
        with patch.object(server, "api_resume", side_effect=ValueError("no room")):
            self.assertEqual(self.call("/api/resume", {"sid": "old", "step": self.id})[0], 400)
        step = self.ask()
        self.assertEqual((step["state"], step["status"], step["result"]["error"]), ("done", 400, "no room"))

    def test_nothing_happened_is_a_promise(self):
        self.assertEqual(self.ask()["state"], "void")
        with patch.object(server, "api_resume") as resume:       # the request arrives after all
            self.assertEqual(self.call("/api/resume", {"sid": "old", "step": self.id})[0], 400)
            resume.assert_not_called()

    def test_a_step_cut_off_by_a_restart_is_told_apart(self):
        steps.begin(self.id, "slim", {"sid": "old"})
        steps._steps.clear()            # a new server process
        steps._before = None
        self.assertEqual(self.ask()["state"], "interrupted")

    def test_calls_without_a_number_work_as_before(self):
        with patch.object(server, "api_resume", return_value={"ok": True}):
            self.assertEqual(self.call("/api/resume", {"sid": "old"}), (200, {"ok": True}))
            self.assertEqual(self.call("/api/resume", {"sid": "old", "step": "x"})[0], 400)
        self.assertEqual(steps._steps, {})


if __name__ == "__main__":
    unittest.main()
