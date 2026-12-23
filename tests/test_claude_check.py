"""When the check for new Claude versions runs, when it speaks up, and that it cleans up."""
import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import actions
import claude_check


class CheckTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"SESS_DIR": home}))
        self.enterContext(patch.object(claude_check, "HOME", home))
        self.enterContext(patch.object(claude_check, "STATE", os.path.join(home, "state.json")))
        self.enterContext(patch.object(actions.DIALOGS, "bump"))
        self.version = self.enterContext(patch.object(claude_check, "installed", return_value="2.2.0"))
        self.removed = self.enterContext(patch.object(claude_check, "remove"))
        self.check = self.enterContext(patch.object(claude_check, "Check"))
        self.real_ready = claude_check.ready_to_check
        self.ready = self.enterContext(patch.object(claude_check, "ready_to_check", return_value=True))
        self.result([])

    def result(self, value):
        self.check.return_value.run.side_effect = value if isinstance(value, Exception) else None
        self.check.return_value.run.return_value = value

    def runs(self):
        return self.check.return_value.run.call_count

    def later(self):
        claude_check.save(again_at=1)

    def test_waits_for_the_setup_page_and_a_login(self):
        self.ready.return_value = False
        claude_check.once(None)
        self.assertEqual(self.runs(), 0)
        self.assertIsNone(claude_check.load().get("version"))       # asked again later, nothing recorded
        self.ready.side_effect = claude_check.Inconclusive("Not logged in.")
        claude_check.once(None)
        self.assertEqual(self.runs(), 0)
        self.assertEqual(claude_check.load()["failed"], [])

    def test_ready_needs_setup_done_and_a_working_login(self):
        self.enterContext(patch.object(claude_check, "ready_to_check", self.real_ready))
        import defaults
        with patch.object(defaults, "load", return_value={"setup_done": False}):
            self.assertFalse(claude_check.ready_to_check())
        with (patch.object(defaults, "load", return_value={"setup_done": True}),
              patch.object(actions, "account_unavailable", return_value="Not logged in. Sign in to Claude A.")):
            with self.assertRaises(claude_check.Inconclusive):
                claude_check.ready_to_check()
        with (patch.object(defaults, "load", return_value={"setup_done": True}),
              patch.object(actions, "account_unavailable", return_value=None)):
            self.assertTrue(claude_check.ready_to_check())

    def test_no_settings_file_means_no_saved_defaults(self):
        with patch.object(actions, "CLAUDE_SETTINGS", os.path.join(claude_check.HOME, "absent.json")):
            self.assertEqual(claude_check.defaults(), {"model": None, "effortLevel": None, "modelSettings": None})

    def test_trust_steps_skip_under_a_trusted_folder(self):
        config = Path(claude_check.HOME) / "claude.json"
        work = Path(claude_check.HOME).resolve() / "a" / "b"
        profile = SimpleNamespace(config=config)
        self.assertFalse(claude_check.trusted_above(work, profile))
        config.write_text(json.dumps({"projects": {str(work.parent): {"hasTrustDialogAccepted": True}}}))
        self.assertTrue(claude_check.trusted_above(work, profile))
        self.assertFalse(claude_check.trusted_above(Path(claude_check.HOME).resolve(), profile))

    def test_once_per_version(self):
        claude_check.once(None)
        claude_check.once(None)
        self.assertEqual((self.runs(), claude_check.warning()), (1, None))
        self.version.return_value = "2.2.1"
        claude_check.once(None)
        self.assertEqual(self.runs(), 2)

    def test_only_a_second_failure_in_a_row_is_shown(self):
        self.result([{"step": "stopping a turn", "why": "x"}])
        claude_check.once(None)
        self.assertIsNone(claude_check.warning())
        claude_check.once(None)                 # not due yet
        self.assertEqual(self.runs(), 1)
        self.later()
        claude_check.once(None)
        self.assertIn("stopping a turn", claude_check.warning())
        claude_check.once(None)                 # and then it is quiet until the next version
        self.assertEqual(self.runs(), 2)
        self.version.return_value = "2.2.1"
        self.assertIsNone(claude_check.warning())

    def test_chance_failure_is_forgotten(self):
        self.result([{"step": "subagents", "why": "x"}])
        claude_check.once(None)
        self.later()
        self.result([])
        claude_check.once(None)
        self.assertIsNone(claude_check.warning())

    def test_no_answer_from_claude_is_not_a_failure(self):
        self.result(claude_check.Inconclusive("usage limit"))
        claude_check.once(None)
        self.assertIsNone(claude_check.warning())
        self.assertGreater(claude_check.load()["again_at"], 1)

    def test_an_interrupted_check_is_cleaned_up_first(self):
        claude_check.save(running={"job": "j", "sid": "s"}, copies=[["k", "t"]], version="2.2.0")
        claude_check.once(None)
        self.assertEqual([c.args for c in self.removed.call_args_list], [("j", "s"), ("k", "t")])
        self.assertEqual(claude_check.load()["copies"], [])
        self.assertIsNone(claude_check.load()["running"])
        self.assertEqual(self.runs(), 0)

    def test_no_claude_no_check(self):
        self.version.return_value = None
        claude_check.once(None)
        self.assertEqual(self.runs(), 0)


class StartTests(unittest.TestCase):
    def test_production_check_uses_a_for_launch_trust_and_verification(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        with patch.dict(os.environ, {"SESS_CLAUDE_HOME": str(home), "CLAUDE_CONFIG_DIR": "/inherited-b"}), \
                patch.object(claude_check, "FOLDER", str(home / "project")), \
                patch.object(claude_check, "save"), patch.object(claude_check, "until"), \
                patch.object(claude_check.driver, "trust_workspace") as trust, \
                patch.object(claude_check.subprocess, "run",
                             return_value=SimpleNamespace(stdout="backgrounded · example", stderr="")) as run, \
                patch.object(actions, "_verified_launch", autospec=True, return_value="sid") as verify:
            check = claude_check.Check(None)
            check.start()
            profile = claude_check.claude_profiles.get("a")
        self.assertEqual(trust.call_args.kwargs["profile"], profile)
        self.assertEqual(run.call_args.kwargs["env"]["CLAUDE_CONFIG_DIR"], str(home))
        verify.assert_called_once_with("example", profile)
        self.assertEqual(check.sid, "sid")


class RemoveTests(unittest.TestCase):
    def test_only_the_throwaway_conversation_is_deleted(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        folder = os.path.join(home, "projects", "p")
        ours, other = "a" * 8 + "-1111-1111-1111-" + "a" * 12, "b" * 8 + "-1111-1111-1111-" + "b" * 12
        os.makedirs(os.path.join(folder, ours, "subagents"))
        for name in (ours, other):
            open(os.path.join(folder, name + ".jsonl"), "w").close()
        launched = os.path.join(home, "launched.json")
        with open(launched, "w") as f:
            json.dump({ours: {}, other: {}}, f)
        import outbox
        with patch.object(actions, "CLAUDE_HOME", home), patch.object(actions, "LAUNCHED", launched), \
                patch.object(outbox, "OUTBOX", os.path.join(home, "outbox.json")), \
                patch.object(claude_check.subprocess, "run") as run:
            claude_check.remove("job", ours)
            claude_check.remove("job", "../" + other)
        self.assertEqual(os.listdir(folder), [other + ".jsonl"])
        self.assertEqual([c.args[0][1:] for c in run.call_args_list][:2], [["stop", "job"], ["rm", "job"]])
        with open(launched) as f:
            self.assertEqual(list(json.load(f)), [other])


if __name__ == "__main__":
    unittest.main()
