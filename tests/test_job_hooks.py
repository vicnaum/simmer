"""The label "no Simmer hooks" goes by the options Claude recorded for a job, whoever started it."""
import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import actions


class JobHooksTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home, self.sess = Path(folder.name) / "home", str(Path(folder.name) / "sess")
        self.enterContext(patch.object(actions, "SESS", self.sess))
        self.enterContext(patch.object(actions.claude_profiles, "get", side_effect=self.profile))
        actions._job_hooks.cache_clear()
        self.addCleanup(actions._job_hooks.cache_clear)

    def profile(self, account="a"):
        if account != "a":
            raise ValueError("not set up")
        return SimpleNamespace(home=self.home)

    def hooks(self, job, flags, pid=1):
        state = self.home / "jobs" / job / "state.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"respawnFlags": flags}))
        return actions.job_hooks("a", job, pid)

    def test_a_settings_file_or_the_same_settings_in_the_command_count(self):
        def inline(command):
            return json.dumps({"hooks": {"PermissionRequest": [{"hooks": [{"command": command}]}]}})
        self.assertTrue(self.hooks("a1", ["--settings", os.path.join(self.sess, "hooks-settings.json")]))
        self.assertTrue(self.hooks("a2", ["--settings=" + os.path.join(self.sess, "hooks-settings-b.json")]))
        self.assertTrue(self.hooks("a3", ["-n", "x", "--settings", inline(f"/bin/sh {self.sess}/hooks/run sess_hook.py")]))
        self.assertFalse(self.hooks("a4", ["--settings", inline("/other/hook.sh")]))
        self.assertFalse(self.hooks("a5", ["--settings", "{}"]))
        self.assertFalse(self.hooks("a6", ["--settings", "/own/settings.json"]))
        self.assertFalse(self.hooks("a7", ["-n", "x", "--model", "opus"]))

    def test_unknown_stays_unknown_and_a_new_process_is_read_again(self):
        for job in (None, "", "../x", "gone"):
            self.assertIsNone(actions.job_hooks("a", job, 1))
        self.hooks("c1", [])
        self.assertIsNone(actions.job_hooks("z", "c1", 1))      # an account that was removed never breaks the list
        self.assertFalse(self.hooks("b1", []))
        self.assertTrue(self.hooks("b1", ["--settings", os.path.join(self.sess, "hooks-settings.json")], pid=2))


if __name__ == "__main__":
    unittest.main()
