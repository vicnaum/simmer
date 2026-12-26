import unittest_sandbox  # noqa: F401 - isolate homes before importing Simmer's modules

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import actions
import defaults
import first_start


class HelpersTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = root / "home"
        self.where = {"resources": str(self.app(root / "Sess.app")), "home": str(self.home), "codex_found": True}
        self.enterContext(patch.object(first_start, "own_command", return_value=False))
        self.moved = {**self.where, "resources": str(self.app(root / "Other/Sess.app"))}

    def app(self, path):
        resources = path / "Contents/Resources"
        (resources / "bin").mkdir(parents=True)
        (resources / "bin/agent-chat").write_text("")
        return resources

    def test_adds_links_and_removes_only_those(self):
        mine = self.home / ".claude/skills/agent-chat"
        mine.mkdir(parents=True)
        other = self.home / ".codex/skills/sess"
        other.parent.mkdir(parents=True)
        other.symlink_to("/somewhere/sess")
        with patch.object(first_start, "own_command", return_value=True):
            first_start.add_helpers(**self.where)
        self.assertFalse(os.path.lexists(self.home / ".local/bin/agent-chat"))
        first_start.add_helpers(**self.where)
        self.assertFalse(mine.is_symlink())
        self.assertEqual(os.readlink(other), "/somewhere/sess")
        tool = self.home / ".local/bin/agent-chat"
        self.assertEqual(os.readlink(tool), self.where["resources"] + "/bin/agent-chat")
        self.assertTrue((self.home / ".claude/skills/sess").is_symlink())
        first_start.add_helpers(**self.moved)
        self.assertEqual(os.readlink(tool), self.moved["resources"] + "/bin/agent-chat")
        first_start.remove_helpers(**self.moved)
        self.assertFalse(os.path.lexists(tool))
        self.assertTrue(mine.is_dir() and other.is_symlink())

    def test_a_checkout_adds_nothing(self):
        first_start.add_helpers(**{**self.where, "resources": str(self.home)})
        self.assertFalse(self.home.exists())


class OwnCommandTest(unittest.TestCase):
    def test_only_a_command_outside_the_app_is_the_users_own(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for folder, own in (("mine", True), ("Sess.app/Contents/Resources/bin", False)):
            tool = root / folder / "agent-chat"
            tool.parent.mkdir(parents=True)
            tool.write_text("")
            tool.chmod(0o755)
            with patch.dict(os.environ, {"PATH": str(tool.parent)}):
                self.assertEqual(first_start.own_command(), own)
        with patch.dict(os.environ, {"PATH": str(root)}):
            self.assertFalse(first_start.own_command())


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.sess = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.claude = self.sess / "claude"
        (self.claude / "agent-chat").mkdir(parents=True)
        (self.claude / "agent-chat/agent-chat").write_text("")
        for name, value in (("SESS", str(self.sess)), ("CLAUDE_HOME", str(self.claude)),
                            ("HOOKS_SETTINGS", str(self.sess / "hooks-settings.json"))):
            self.enterContext(patch.object(actions, name, value))
        self.enterContext(patch.object(defaults, "PATH", str(self.sess / "settings.json")))
        self.enterContext(patch.object(actions.DIALOGS, "bump"))

    def test_status_of_missing_logged_out_and_ready_tools(self):
        def run(*args, **_kwargs):
            answers = {("claude", "--version"): (0, "2.1.346 (Claude Code)\n"),
                       ("claude", "auth", "status"): (1, json.dumps({"loggedIn": False})),
                       ("codex", "--version"): (0, "codex-cli 0.162.0\n"), ("codex", "login", "status"): (0, "")}
            code, out = answers[args]
            return SimpleNamespace(returncode=code, stdout=out)

        with patch.object(first_start, "run", side_effect=run), patch.object(first_start.shutil, "which", return_value="/x"):
            status = first_start.status()
        self.assertEqual(status["claude"], {"found": True, "version": "2.1.346", "logged_in": False})
        self.assertEqual(status["codex"], {"found": True, "version": "0.162.0", "logged_in": True})
        self.assertFalse(status["setup_done"])
        with patch.object(first_start.shutil, "which", return_value=None):
            self.assertEqual(first_start.status()["claude"], {"found": False})

    def test_save_finishes_setup_and_checks_the_choices(self):
        with self.assertRaises(ValueError):
            first_start.save({"new_session_permission": "yolo", "helpers": True})
        self.assertFalse(defaults.load()["setup_done"])
        first_start.save({"new_session_permission": "bypassPermissions", "helpers": True})
        saved = defaults.load()
        self.assertEqual((saved["new_session_permission"], saved["helpers"], saved["setup_done"], saved["keep_warm"]),
                         ("bypassPermissions", True, True, "chosen"))
        with self.assertRaises(ValueError):
            first_start.save({"new_session_permission": "default", "helpers": True, "keep_warm": "always"})
        first_start.save({"new_session_permission": "default", "helpers": True, "keep_warm": "auto", "start_codex": False})
        saved = defaults.load()
        self.assertEqual((saved["keep_warm"], saved["start_codex"]), ("auto", False))

    def chat_events(self):
        actions.write_hooks_settings()
        hooks = json.loads((self.sess / "hooks-settings.json").read_text())["hooks"]
        return sorted(event for event, entries in hooks.items() if "agent-chat" in json.dumps(entries))

    def test_chat_hooks_only_when_allowed_and_not_already_there(self):
        self.assertEqual(self.chat_events(), [])
        defaults.save(helpers=True)
        self.assertEqual(self.chat_events(),
                         ["PermissionRequest", "PostToolUse", "SessionStart", "Stop", "UserPromptSubmit"])
        (self.claude / "settings.json").write_text(json.dumps(
            {"hooks": {"Stop": [{"hooks": [{"command": "~/.claude/agent-chat/agent-chat hook Stop"}]}]}}))
        self.assertEqual(self.chat_events(), [])


if __name__ == "__main__":
    unittest.main()
