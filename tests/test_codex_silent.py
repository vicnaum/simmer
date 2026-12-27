"""A Codex daemon that never answers must not take the session list with it."""
import unittest_sandbox  # noqa: F401
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import codex_bridge
import codexws


class SilentDaemonTest(unittest.TestCase):
    def setUp(self):
        self.bridge = codex_bridge.Bridge()
        self.client = Mock()
        self.client.request.side_effect = TimeoutError("model/list")
        self.enterContext(patch.object(self.bridge, "conn", return_value=self.client))
        self.enterContext(patch("builtins.print"))

    def test_threads_are_listed_and_the_daemon_is_asked_once_a_minute(self):
        for _ in range(3):
            shown = self.bridge.thread_settings({"id": "t", "model": "gpt-6.3-astra", "reasoningEffort": "high"})
            self.assertEqual((shown["reasoning_effort"], shown["daybreak_availability"]), ("high", "unavailableForModel"))
            self.assertEqual(self.bridge.models_shown(), [])
        self.assertEqual(self.client.request.call_count, 1)

    def test_the_last_known_models_stay(self):
        self.bridge.model_cache = (1, [{"id": "m", "isDefault": True, "daybreakAvailability": "available"}])
        self.assertEqual([m["id"] for m in self.bridge.models_shown()], ["m"])
        self.assertEqual(self.bridge.thread_settings({"id": "t"})["daybreak_availability"], "available")


class ThreadListTest(unittest.TestCase):
    def setUp(self):
        self.file = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "codex-threads.json")
        self.asked, self.clock = [], [1000.0]
        self.enterContext(patch.object(codex_bridge.time, "time", side_effect=lambda: self.clock[0]))
        self.enterContext(patch.object(codex_bridge, "shared_terminals", return_value={}))
        self.enterContext(patch("builtins.print"))

    def bridge(self, answer):
        bridge = codex_bridge.Bridge()
        client = Mock(alive=True)

        def request(method, params, timeout=60):
            if method == "thread/loaded/list":
                return {"data": []}
            self.asked.append(bool(params.get("archived")))
            self.clock[0] += 4                      # a busy daemon
            return answer(params)
        client.request.side_effect = request
        bridge.client = client
        self.enterContext(patch.object(bridge, "conn", return_value=client))
        bridge.load_threads(self.file)
        return bridge

    def threads(self, params):
        if params.get("archived"):
            return {"data": [{"id": "old", "updatedAt": 990}]}
        return {"data": [{"id": "new", "updatedAt": 1000, "status": {"type": "active"}}]}

    def ids(self, bridge):
        return sorted(t["id"] for t in bridge.list(wait=True))

    def test_a_slow_daemon_is_asked_less_often_and_rarely_for_the_archive(self):
        bridge = self.bridge(self.threads)
        self.assertEqual(self.ids(bridge), ["new", "old"])
        self.assertEqual(self.asked, [False, True])
        self.clock[0] += 39                         # it took 8 s: rest 40
        self.ids(bridge)
        self.assertEqual(len(self.asked), 2)
        self.clock[0] += 2
        self.assertEqual(self.ids(bridge), ["new", "old"])
        self.assertEqual(self.asked, [False, True, False])
        bridge._notify(bridge.generation, "thread/archived", {"threadId": "new"})
        self.ids(bridge)                            # a change shows at once
        self.assertEqual(self.asked[3:], [False, True])

    def test_only_a_rare_walk_goes_through_everything(self):
        rows = [{"id": f"t{i}", "updatedAt": 900 - i} for i in range(5)]
        archive, pages = [], []

        def answer(params):
            data = archive if params.get("archived") else rows
            at = int(params.get("cursor") or 0)
            pages.append(at)
            self.assertEqual(params["sortKey"], "updated_at")
            data = sorted(data, key=lambda t: -t["updatedAt"])
            return {"data": [dict(t) for t in data[at:at + 2]], "nextCursor": str(at + 2) if at + 2 < len(data) else None}
        bridge = self.bridge(answer)
        self.assertEqual(len(self.ids(bridge)), 5)
        self.assertEqual(pages, [0, 2, 4, 0])           # everything once, and the archive

        def later(seconds):
            pages.clear()
            self.clock[0] += seconds
            return self.ids(bridge)
        later(100)
        self.assertEqual(pages, [0])                    # nothing changed: one page
        rows[4]["updatedAt"] = 990                      # an old one goes on, a new one starts
        rows.append({"id": "t5", "updatedAt": 995})
        self.assertIn("t5", later(100))
        self.assertEqual(pages, [0, 2])
        self.assertEqual(bridge.threads["t4"]["updatedAt"], 990)
        del rows[1]                                     # gone without a word: the rare walk notices
        self.assertIn("t1", later(100))
        self.assertNotIn("t1", later(6 * 3600))
        bridge._notify(bridge.generation, "thread/archived", {"threadId": "t2"})
        self.assertTrue(bridge.threads["t2"]["_archived"])
        bridge._notify(bridge.generation, "thread/deleted", {"threadId": "t3"})
        self.assertNotIn("t3", bridge.threads)

    def test_after_a_restart_the_last_list_shows_until_codex_answers(self):
        self.ids(self.bridge(self.threads))
        self.assertEqual(os.stat(self.file).st_mode & 0o777, 0o600)

        def silent(params):
            raise TimeoutError("thread/list")
        again = self.bridge(silent)
        self.assertEqual(self.ids(again), ["new", "old"])
        self.assertEqual(again.threads["new"]["status"], {"type": "notLoaded"})     # not known to run now


class DaemonSocketTest(unittest.TestCase):
    def test_an_empty_answer_falls_back_to_the_usual_place(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"CODEX_HOME": home}), \
                patch.object(codexws.subprocess, "run", return_value=Mock(stdout="", stderr="Error: timed out probing\n")):
            with self.assertRaisesRegex(RuntimeError, "version' failed: Error: timed out probing"):
                codexws.daemon_socket()
            usual = Path(home, "app-server-control", "app-server-control.sock")
            usual.parent.mkdir()
            usual.touch()
            self.assertEqual(codexws.daemon_socket(), str(usual))


if __name__ == "__main__":
    unittest.main()
