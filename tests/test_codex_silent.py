"""A Codex daemon that never answers must not take the session list with it."""
import unittest_sandbox  # noqa: F401
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import codex_bridge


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


if __name__ == "__main__":
    unittest.main()
