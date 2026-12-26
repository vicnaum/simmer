import unittest_sandbox  # noqa: F401 - isolate homes before importing Simmer's modules

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

import actions
import claude_profiles
import defaults
import server  # noqa: F401 - loads the modules the way the app does


class SessionPermissionTests(unittest.TestCase):
    def test_wakes_follow_setup_except_for_session_choice(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        path = root / "jobs/job/state.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(sessionId="sid", state="done",
                                        respawnFlags=["--model", "opus", "--permission-mode=auto"])))
        with (patch.object(actions, "SESS", str(root)), patch.object(actions, "CLAUDE_HOME", str(root)),
              patch.object(defaults, "PATH", str(root / "settings.json")),
              patch.object(actions.driver, "registry_record", return_value=None)):
            for mode in ("default", "bypassPermissions", "plan"):
                if mode == "bypassPermissions":
                    defaults.save(new_session_permission=mode)
                if mode == "plan":
                    actions.remember_permission("sid", mode)
                actions.prepare_permission("sid", "job", claude_profiles.Profile("a", root))
                flags = json.loads(path.read_text())["respawnFlags"]
                self.assertEqual(actions.permission_flags(flags), (mode, ["--model", "opus"]))

    def test_delayed_new_choice_is_bound_to_matching_job(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        path = root / "jobs/job/state.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(sessionId="sid", state="done", respawnFlags=["--permission-mode=plan"])))
        with (patch.object(actions, "SESS", str(root)), patch.object(actions, "CLAUDE_HOME", str(root)),
              patch.object(defaults, "PATH", str(root / "settings.json")),
              patch.object(actions.driver, "registry_record", return_value=None)):
            defaults.save(new_session_permission="bypassPermissions")
            actions.remember_permission(actions.pending_permission_key(root, "job"), "plan")
            actions.reconcile_permissions(root, {"wrong": {"id": "job"}})
            self.assertEqual(actions.session_permission("wrong"), "bypassPermissions")
            actions.prepare_permission("sid", "job", claude_profiles.Profile("a", root))
            self.assertEqual(actions.session_permission("sid"), "plan")


class PermissionTests(unittest.TestCase):
    sid = "22222222-2222-4222-8222-222222222222"
    job = "deadbeef"

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.home / "jobs" / self.job / "state.json"
        self.path.parent.mkdir(parents=True)
        self.row = dict(id=self.job, sessionId=self.sid, name="old", state="done")
        self.flags = ["--model", "opus", "--permission-mode=auto", "--permission-prompts", "x"]
        self.path.write_text(json.dumps(dict(self.row, respawnFlags=self.flags)))
        self.profile = Mock(id="a", home=self.home)
        self.profile.env.return_value = {}
        for obj, key, value in (
                (actions, "SESS", str(self.home)), (actions, "_wait_for_end", Mock()),
                (actions, "jobs", Mock(return_value={self.sid: self.row})),
                (actions, "session_folder", Mock(return_value=str(self.home))),
                (actions.driver, "registry_record", Mock(return_value=None)),
                (actions, "_add_mod", Mock()), (actions, "hooks_settings", Mock(return_value="hooks")),
                (claude_profiles, "transferring", Mock(return_value=False))):
            self.enterContext(patch.object(obj, key, value))
        self.enterContext(patch.object(defaults, "PATH", str(self.home / "settings.json")))
        defaults.save(new_session_permission="bypassPermissions")

    def prepare(self, name=None, transfer=None):
        return actions._prepare_resume(self.sid, str(self.home), "auto", name, None, False,
                                       self.profile, None, transfer)[3]

    def test_waking_continues_the_job_also_under_another_name(self):
        self.assertEqual(self.prepare(), ["claude", "--bg", "--resume", self.sid])
        expected = ["--model", "opus", "--dangerously-skip-permissions"]
        self.assertEqual(json.loads(self.path.read_text())["respawnFlags"], expected)
        # With any option, Claude would start a copy: a renamed lead woke up without its latest work.
        self.assertEqual(self.prepare("new"), ["claude", "--bg", "--resume", self.sid])

    def test_transfer_checks_original_flags_then_applies_choice(self):
        self.profile.id = "b"
        options = actions.transfer_options(self.profile, self.sid, self.row)
        actions.remember_permission(self.sid, "plan")
        with patch.object(actions, "ensure_b_hooks"):
            self.prepare(transfer=options)
        self.assertEqual(json.loads(self.path.read_text())["respawnFlags"][-2:], ["--permission-mode", "plan"])

    def test_no_job_ignores_transcript_mode(self):
        actions.jobs.return_value = {}
        self.assertIn("--dangerously-skip-permissions", self.prepare())
        actions.remember_permission(self.sid, "default")
        self.assertEqual(actions.permission_flags(self.prepare())[0], "default")

    def test_new_and_slim_preserve_explicit_choice(self):
        with (patch.object(claude_profiles, "get", return_value=self.profile),
              patch.object(actions.driver, "validate_profile_input"),
              patch.object(actions, "_remember_launch"),
              patch.object(actions.subprocess, "run", return_value=Mock(
                  stdout="backgrounded · deadbeef", stderr="", returncode=0)) as run):
            actions.new_session(str(self.home), perm_mode="acceptEdits")
            self.assertEqual(actions.permission_flags(run.call_args.args[0])[0], "acceptEdits")
        self.assertEqual(actions.session_permission(self.sid), "acceptEdits")
        with (patch.object(server, "transcript_of", return_value="source.jsonl"),
              patch.object(server.slim, "slim", return_value=("child", None)),
              patch.object(claude_profiles, "inherit"), patch.object(server, "move_keepalive")):
            server.slim_into_fork(self.sid, "short", 5)
            self.assertEqual(actions.session_permission("child"), "acceptEdits")

    def test_terminal_closed_job_only(self):
        row = dict(cli="claude", sid=self.sid, job=self.job, running=False, cwd=str(self.home))
        with (patch.object(server, "session_snapshot", return_value={"projects": [{"sessions": [row]}]}),
              patch.object(server, "session_profile", return_value=self.profile),
              patch.object(server.shutil, "which", return_value="/fake/claude"),
              patch.object(server.subprocess, "run", return_value=Mock(returncode=0))):
            server.open_session_terminal(self.sid, 1)
            self.assertIn("--dangerously-skip-permissions", json.loads(self.path.read_text())["respawnFlags"])
            row["running"] = True
            with patch.object(actions, "prepare_permission") as update:
                server.open_session_terminal(self.sid, 1)
                update.assert_not_called()

    def test_delayed_new_only_reconciles_matching_profile_job_and_sid(self):
        actions.jobs.return_value = {}
        with (patch.object(claude_profiles, "get", return_value=self.profile),
              patch.object(claude_profiles, "records", return_value=[]),
              patch.object(actions.driver, "validate_profile_input"),
              patch.object(actions.time, "sleep"),
              patch.object(actions.subprocess, "run", return_value=Mock(
                  stdout="backgrounded · deadbeef", stderr="", returncode=0))):
            self.assertIsNone(actions.new_session(str(self.home), perm_mode="plan")["sid"])
        self.path.write_text(json.dumps(dict(self.row, respawnFlags=["--permission-mode", "plan"])))
        actions.reconcile_permissions(self.home / "other", {self.sid: self.row})
        actions.reconcile_permissions(self.home, {"wrong": self.row})
        self.assertEqual(actions.session_permission("wrong"), "bypassPermissions")
        self.assertEqual(actions.session_permission(self.sid), "bypassPermissions")
        actions.jobs.return_value = {self.sid: self.row}
        self.prepare()
        self.assertEqual(actions.session_permission(self.sid), "plan")
        self.assertEqual(json.loads(self.path.read_text())["respawnFlags"], ["--permission-mode", "plan"])


if __name__ == "__main__":
    unittest.main()
