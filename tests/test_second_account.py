import unittest_sandbox  # noqa: F401 - isolate homes before importing Simmer's modules

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import actions
import claude_profiles
import second_account
import share_claude_work


class SecondAccountTest(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.a, self.state = directory / "a", directory / "state"
        self.a.mkdir()
        self.state.mkdir()
        self.root = directory
        self.enterContext(patch.dict(os.environ, {"SESS_CLAUDE_HOME": str(self.a), "SESS_DIR": str(self.state)}))
        self.enterContext(patch.object(actions, "SESS", str(self.state)))
        self.enterContext(patch.object(actions, "HOOKS_SETTINGS", str(self.state / "hooks-settings.json")))
        self.enterContext(patch.object(actions.DIALOGS, "bump"))
        # The login check runs Claude: not logged in.
        self.enterContext(patch.object(actions.subprocess, "run",
                                       return_value=Mock(stdout='{"loggedIn": false}', returncode=1)))

    def saved(self):
        return json.loads((self.state / "settings.json").read_text()).get("claude_profile_b")

    def test_nothing_shows_without_a_second_account(self):
        self.assertEqual(second_account.status(), {"folder": None})
        self.assertEqual(len(claude_profiles.configured()), 1)

    def test_new_folder_shares_conversations_and_turns_remote_control_off(self):
        b = self.root / "work"
        status = second_account.choose(str(b))
        self.assertEqual(self.saved(), str(b))
        for name in (*share_claude_work.DIRECTORIES, share_claude_work.HISTORY):
            self.assertTrue((b / name).is_symlink(), name)
            self.assertEqual((b / name).resolve(), (self.a / name).resolve())
        self.assertTrue(status["shared"])
        self.assertFalse(status["logged_in"])
        self.assertIs(json.loads((b / ".claude.json").read_text())["remoteControlAtStartup"], False)
        settings = json.loads((b / "settings.json").read_text())
        self.assertIs(settings["remoteControlAtStartup"], False)
        hooks = json.loads((self.state / "hooks-settings-b.json").read_text())
        self.assertTrue(hooks["statusLine"]["command"].endswith("status_line.py b"))
        self.assertEqual([p.id for p in claude_profiles.configured()], ["a", "b"])

    def test_folder_with_its_own_work_is_used_as_it_is(self):
        b = self.root / "own"
        (b / "projects" / "p").mkdir(parents=True)
        (b / "projects" / "p" / "x.jsonl").write_text("{}\n")
        status = second_account.choose(str(b))
        self.assertFalse((b / "projects").is_symlink())
        self.assertFalse(status["shared"])
        self.assertFalse(any((self.a / "projects").iterdir()) if (self.a / "projects").exists() else False)

    def test_refused_folders_leave_the_setting_alone(self):
        for folder in ("relative/path", str(self.a), str(self.a / "inside")):
            with self.subTest(folder=folder), self.assertRaises(ValueError):
                second_account.choose(folder)
            self.assertFalse((self.state / "settings.json").exists() and self.saved())
        self.assertFalse((self.a / "inside").exists())

    def test_existing_settings_are_kept(self):
        b = self.root / "own"
        (b / "projects" / "p").mkdir(parents=True)
        own = {"model": "haiku", "permissions": {"deny": ["Bash(rm *)", "Read(./secret)"]},
               "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "guard"}]}]}}
        (b / "settings.json").write_text(json.dumps(own))
        (self.a / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash(*)"]}, "model": "opus"}))
        status = second_account.choose(str(b))
        self.assertTrue(status["own_settings"])
        for _ in range(2):          # at choosing, and again as the watcher and every start do
            kept = json.loads((b / "settings.json").read_text())
            self.assertEqual({k: kept[k] for k in own}, own)
            self.assertIs(kept["remoteControlAtStartup"], False)
            self.assertEqual(kept["env"], {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})
            actions.sync_b_settings()
        # A folder without settings of its own follows the first account's.
        second_account.choose(str(self.root / "fresh"))
        self.assertEqual(json.loads((self.root / "fresh" / "settings.json").read_text())["permissions"],
                         {"allow": ["Bash(*)"]})

    def test_only_a_running_session_holds_up_remote_control(self):
        b = self.root / "own"
        (b / "projects").mkdir(parents=True)
        (b / "sessions").mkdir()
        (b / "sessions" / "1.json").write_text(json.dumps({"pid": 999999, "sessionId": "x"}))
        second_account.choose(str(b))
        self.assertIs(json.loads((b / ".claude.json").read_text())["remoteControlAtStartup"], False)
        (b / ".claude.json").write_text("{}")
        (b / "sessions" / "2.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "y"}))
        status = second_account.status(retry=True)
        self.assertIn("Close them, then Check again", status["problem"])
        self.assertEqual(json.loads((b / ".claude.json").read_text()), {})
        (b / "sessions" / "2.json").unlink()
        second_account.status(retry=True)
        self.assertIs(json.loads((b / ".claude.json").read_text())["remoteControlAtStartup"], False)

    def test_a_new_folder_forgets_the_old_plan_value(self):
        second_account.choose(str(self.root / "work"))
        value = self.state / "plan-value-b.json"
        value.write_text('{"ratio": 40, "week": 23, "resets": 1, "ledger_version": 2}')
        second_account.choose(str(self.root / "work"))
        self.assertTrue(value.exists())
        second_account.choose(str(self.root / "other"))
        self.assertFalse(value.exists())
        value.write_text("{}")
        second_account.choose("")
        self.assertFalse(value.exists())

    def test_remove_keeps_the_folder(self):
        b = self.root / "work"
        second_account.choose(str(b))
        self.assertEqual(second_account.choose(""), {"folder": None})
        self.assertIsNone(self.saved())
        self.assertTrue(b.is_dir())
        self.assertEqual(len(claude_profiles.configured()), 1)


if __name__ == "__main__":
    unittest.main()
