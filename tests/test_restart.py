import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import actions
import claude_profiles
import driver
import server


class RestartTests(unittest.TestCase):
    sid = "22222222-2222-4222-8222-222222222222"

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        a, b, state = (root / key for key in ("a", "b", "state"))
        self.file = b / "jobs/job/state.json"
        self.file.parent.mkdir(parents=True)
        self.saved = {"sessionId": self.sid, "state": "done", "other": 1,
                      "respawnFlags": ["--permission-mode", "default", "--model", "haiku"]}
        self.file.write_text(json.dumps(self.saved))
        (b / ".claude.json").write_text('{"remoteControlAtStartup": false}')
        state.mkdir()
        (state / "settings.json").write_text(json.dumps({"claude_profile_b": str(b)}))
        self.enterContext(patch.dict(os.environ, {"SESS_CLAUDE_HOME": str(a), "SESS_DIR": str(state)}))
        self.enterContext(patch.object(actions, "SESS", str(state)))
        self.enterContext(patch.object(server, "TOKEN", "test"))
        self.enterContext(patch.object(server, "_restart_modes", {}))
        self.enterContext(patch.object(server, "_stopping", {}))
        self.enterContext(patch.object(server, "distill_guard"))
        self.enterContext(patch.object(server, "transcript_of", return_value=None))
        self.enterContext(patch.object(server.outbox, "for_session", return_value=[]))
        self.dialogs = self.enterContext(patch.object(actions.DIALOGS, "pending", return_value=[]))
        self.body = dict(sid=self.sid, job="job", account="b")
        self.rec = dict(sessionId=self.sid, jobId="job", account="b", kind="bg", pid=42, _proc_start=1,
                        status="idle", cwd=str(root))
        self.row = dict(id="job", pid=42, cwd=str(root))
        self.enterContext(patch.object(actions, "jobs", return_value={self.sid: self.row}))
        self.enterContext(patch.object(server, "live_rec", side_effect=lambda sid: self.rec))
        self.stop = self.enterContext(patch.object(actions, "stop", side_effect=self.stopped))
        self.wait = self.enterContext(patch.object(actions, "_wait_for_end"))
        self.started = self.enterContext(patch.object(server, "process_start", return_value=1))
        self.kill = self.enterContext(patch.object(os, "kill", side_effect=ProcessLookupError))
        self.resume = self.enterContext(patch.object(actions, "resume", side_effect=self.wake))
        self.mode = self.enterContext(patch.object(driver, "permission_mode", return_value="plan"))

    def stopped(self, job, profile):
        self.old = self.rec
        self.rec = None

    def wake(self, sid, cwd, **options):
        self.assertIsNone(self.rec)
        self.assertEqual(options, {"same_session": True, "profile": claude_profiles.get("b"), "required_job": "job"})
        self.rec = dict(self.old, pid=43, status="idle")
        return {"sid": sid, "job": "job"}

    def install(self):
        self.enterContext(patch.object(actions, "HOOKS_SETTINGS", str(self.file.parent / "hooks-settings.json")))
        self.enterContext(patch.object(actions, "chat_hooks", return_value={}))
        actions.write_hooks_settings()
        self.body["repair"] = True

    def fake_resume(self, flags):
        from hooks.sess_hook import ASK_RULE
        value = flags[flags.index("--settings") + 1]
        settings = json.loads(value if value.startswith("{") else Path(value).read_text())
        cmd = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        event = json.dumps(dict(hook_event_name="SessionStart", source="resume", session_id=self.sid))
        reply = subprocess.check_output(["/bin/sh", "-c", cmd], input=event, text=True)
        self.assertEqual(json.loads(reply)["hookSpecificOutput"]["additionalContext"], ASK_RULE)

    def test_repair_keeps_job_and_live_mode_and_runs_session_start(self):
        self.install()
        self.saved.update(name="demo")
        self.saved["respawnFlags"] += ["--settings", '{"env":{"EXAMPLE":"1"}}']
        self.file.write_text(json.dumps(self.saved))
        with patch.object(server, "scan", return_value={"pending": ["Build docs"], "in_flight": False}):
            preview = server.api_restart(dict(self.body, start=True, confirm=True))
            self.assertEqual(preview["risks"], ["Build docs"])
            request = dict(self.body, ticket=preview["ticket"], mode="plan")
            with self.assertRaisesRegex(ValueError, "confirmation"):
                server.api_restart(request)
            self.stop.assert_not_called()
            self.assertEqual(server.api_restart(dict(request, confirm=True))["mode"], "plan")
        saved = json.loads(self.file.read_text())
        flags = saved["respawnFlags"]
        self.assertEqual(saved["name"], "demo")
        self.assertEqual(flags[flags.index("--model") + 1], "haiku")
        self.assertEqual(json.loads(flags[flags.index("--settings") + 1])["env"]["EXAMPLE"], "1")
        self.fake_resume(flags)

    def test_repair_direct_uses_only_the_live_mode(self):
        self.install()
        result = server.api_restart(dict(self.body, start=True, mode="bypassPermissions"))
        self.assertEqual(result["mode"], "plan")
        self.stop.assert_called_once()
        self.fake_resume(json.loads(self.file.read_text())["respawnFlags"])

    def test_repair_direct_refuses_unknown_or_changing_permissions(self):
        self.install()
        self.mode.side_effect = [None, "plan", "default"]
        for reason in ("Cannot verify", "permissions changed"):
            with self.assertRaisesRegex(ValueError, reason):
                server.api_restart(dict(self.body, start=True))
        self.stop.assert_not_called()

    def test_repair_keeps_custom_hooks_and_settings_without_duplicates(self):
        self.install()
        profile = claude_profiles.get("b")
        own = {"hooks": [{"type": "command", "command": "echo example"}]}
        settings = {"statusLine": own["hooks"][0], "hooks": {"SessionStart": [own]}}
        first = actions.with_session_hooks(["--settings=" + json.dumps(settings)], profile)
        self.assertEqual(actions.with_session_hooks(first, profile), first)
        merged = json.loads(first[1])
        self.assertEqual(merged["statusLine"], settings["statusLine"])
        self.assertEqual(merged["hooks"]["SessionStart"][0], own)
        self.assertEqual(len(merged["hooks"]["SessionStart"]), 2)

    def test_repair_names_what_only_runs_in_the_background_and_needs_a_yes(self):
        self.install()
        self.rec.update(status="shell")         # the turn is over, a background command still runs
        for pending, named in ([], ["a command in the background"]), (["Bash \"Long calculation\""], ["Bash \"Long calculation\""]):
            with patch.object(server, "scan", return_value={"pending": pending, "in_flight": False}):
                preview = server.api_restart(dict(self.body, start=True))
                self.assertEqual(preview["risks"], named)
                self.stop.assert_not_called()
        request = dict(self.body, ticket=preview["ticket"], mode="plan")
        with patch.object(server, "scan", return_value={"pending": pending, "in_flight": False}):
            with self.assertRaisesRegex(ValueError, "confirmation"):
                server.api_restart(request)
            self.stop.assert_not_called()
            self.assertEqual(server.api_restart(dict(request, confirm=True))["mode"], "plan")
        self.stop.assert_called_once()

    def test_a_running_turn_is_never_background_work(self):
        self.install()
        self.rec.update(status="shell")
        with patch.object(server, "request_running", return_value=True), self.assertRaisesRegex(ValueError, "idle"):
            server.api_restart(dict(self.body, start=True))
        self.stop.assert_not_called()

    def test_repair_rechecks_idle_and_live_permissions(self):
        self.install()
        request = dict(self.body, ticket=server.api_restart(self.body)["ticket"], mode="plan", confirm=True)
        for status in ("busy", "waiting"):
            self.rec.update(status=status)
            with self.assertRaisesRegex(ValueError, "idle"):
                server.api_restart(request)
        self.rec.update(status="idle")
        self.mode.return_value = "default"
        with self.assertRaisesRegex(ValueError, "permissions changed"):
            server.api_restart(request)
        self.stop.assert_not_called()

    def test_repair_failed_wake_restores_original_job(self):
        self.install()
        self.resume.side_effect = ValueError("launch failed")
        with self.assertRaisesRegex(ValueError, "Resume the session"):
            server.api_restart(dict(self.body, ticket=server.api_restart(self.body)["ticket"], mode="plan"))
        self.assertEqual(json.loads(self.file.read_text()), self.saved)
        self.assertEqual(actions.session_permission(self.sid), "plan")

    def test_recovery_wakes_by_id_and_restores_features(self):
        with (patch.object(server, "transcript_of", return_value=str(self.file)),
              patch.object(server, "scan", return_value={}),
              patch.object(server.skills_api, "require"),
              patch.object(server, "resume_claude") as resume):
            server.api_resume(dict(sid=self.sid, recover=True))
            resume.assert_called_once_with(self.sid, str(self.file), {}, same_session=True, convert=True)

    def test_terminal_conversion_resumes_by_id_and_runs_session_start(self):
        self.install()
        self.rec.update(kind="interactive")
        self.row.update(pid=None, sessionId=self.sid, state="done")
        profile = claude_profiles.get("b")
        with (patch.object(server, "transcript_of", return_value=str(self.file)),
              patch.object(server, "session_profile", return_value=profile),
              patch.object(server, "head_facts", return_value={}),
              patch.object(server, "wake_model", return_value=None),
              patch.object(server, "scan", return_value={"pending": []}),
              patch.object(server.skills_api, "require") as skills,
              patch.object(driver, "registry_record", return_value=None),
              patch.object(actions, "rebind_claude")):
            def move(sid, cwd, *args, **kwargs):
                skills.return_value.stop_process.assert_called_once()
                self.kill.assert_called_with(42, 0)
                self.assertTrue(kwargs["same_session"])
                cmd = actions._prepare_resume(sid, cwd, *args, True, profile, None, None, kwargs["convert"])[3]
                self.assertEqual(cmd, ["claude", "--bg", "--resume", self.sid])
                self.fake_resume(json.loads(self.file.read_text())["respawnFlags"])
                return dict(sid=sid, job="job")
            self.resume.side_effect = move
            self.assertEqual(server.api_move(self.body)["sid"], self.sid)

    def test_reused_pid_does_not_block_recovery(self):
        server._stopping[self.sid] = (42, 1)
        self.kill.side_effect = None
        self.started.return_value = 2
        server.check_stopped(self.sid)
        self.started.assert_called_once_with(42)
        self.assertNotIn(self.sid, server._stopping)

    def test_foreign_pid_does_not_block_recovery(self):
        server._stopping[self.sid] = (42, 1)
        self.kill.side_effect = PermissionError
        server.check_stopped(self.sid)
        self.assertNotIn(self.sid, server._stopping)

    def test_refused_stop_does_not_register_an_exiting_process(self):
        self.rec.update(kind="interactive")
        with (patch.object(server, "transcript_of", return_value=str(self.file)),
              patch.object(server, "session_profile", return_value=claude_profiles.get("b")),
              patch.object(server, "scan", return_value={"pending": []}),
              patch.object(server.skills_api, "require") as skills,
              patch.object(actions, "jobs", return_value={})):
            skills.return_value.stop_process.side_effect = RuntimeError("busy")
            with self.assertRaisesRegex(RuntimeError, "busy"):
                server.api_move(self.body)
        self.assertNotIn(self.sid, server._stopping)

    def test_terminal_conversion_waits_for_exit_even_if_registry_disappears(self):
        self.rec.update(kind="interactive")
        self.kill.side_effect = None
        with (patch.object(server, "transcript_of", return_value=str(self.file)),
              patch.object(server, "session_profile", return_value=claude_profiles.get("b")),
              patch.object(server, "scan", return_value={"pending": []}),
              patch.object(server.skills_api, "require"), patch.object(server.time, "sleep"),
              patch.object(actions, "jobs", return_value={}),
              self.assertRaisesRegex(ValueError, "has not exited")):
            server.api_move(self.body)
        with (patch.object(server, "transcript_of", return_value=str(self.file)),
              patch.object(server, "scan", return_value={}),
              patch.object(server.skills_api, "require"),
              self.assertRaisesRegex(ValueError, "has not exited")):
            server.api_resume(dict(sid=self.sid, recover=True))
        self.resume.assert_not_called()

    def test_repair_does_not_replace_external_settings(self):
        self.install()
        self.saved["respawnFlags"] += ["--settings=custom.json"]
        self.file.write_text(json.dumps(self.saved))
        with self.assertRaisesRegex(ValueError, "custom settings file custom.json"):
            server.api_restart(self.body)
        self.stop.assert_not_called()

    def test_repair_explains_recovery_if_job_changes_after_stop(self):
        self.install()
        request = dict(self.body, ticket=server.api_restart(self.body)["ticket"], mode="plan")
        def stop(job, profile):
            self.stopped(job, profile)
            self.file.write_text(json.dumps({**self.saved, "respawnFlags": []}))
        self.stop.side_effect = stop
        with self.assertRaisesRegex(ValueError, "resume the session"):
            server.api_restart(request)
        self.resume.assert_not_called()

    def test_live_mode_and_exact_job(self):
        preview = server.api_restart(self.body)
        self.assertEqual(preview["current"], "plan")
        self.stop.assert_not_called()
        self.mode.return_value = "bypassPermissions"
        result = server.api_restart(dict(self.body, ticket=preview["ticket"], mode="bypassPermissions"))
        self.assertEqual(result["sid"], self.sid)
        self.stop.assert_called_once_with("job", profile=claude_profiles.get("b"))
        self.wait.assert_called_once_with("job", profile=claude_profiles.get("b"))
        self.assertEqual(json.loads(self.file.read_text()), {**self.saved, "respawnFlags": [
            "--model", "haiku", "--dangerously-skip-permissions"]})

    def test_all_risks_require_confirmation_bound_to_process_and_dialog(self):
        self.rec["status"] = "busy"
        self.dialogs.return_value = [{"sid": self.sid, "id": "first"}]
        with patch.object(server, "scan", return_value={"pending": ["work"], "pending_tasks": {"1": "work"}}):
            preview = server.api_restart(self.body)
            self.assertEqual(preview["risks"], ["the current turn", "the waiting dialog", "background work"])
            request = dict(self.body, ticket=preview["ticket"], mode="plan")
            with self.assertRaisesRegex(ValueError, "confirmation"):
                server.api_restart(request)
            self.dialogs.return_value[0]["id"] = "next"
            with self.assertRaisesRegex(ValueError, "confirmation"):
                server.api_restart(dict(request, confirm=True))
            self.stop.assert_not_called()
            request.update(ticket=server.api_restart(self.body)["ticket"], confirm=True)
            self.assertEqual(server.api_restart(request)["mode"], "plan")
            self.assertEqual(actions.session_permission(self.sid), "plan")

    def test_mismatch_and_changed_owner(self):
        ticket = server.api_restart(self.body)["ticket"]
        with self.assertRaises(ValueError):
            server.api_restart(dict(self.body, ticket=ticket, account="a", mode="auto"))
        self.rec["pid"] = self.row["pid"] = 44
        with self.assertRaises(ValueError):
            server.api_restart(dict(self.body, ticket=ticket, mode="auto"))
        self.stop.assert_not_called()
        with self.assertRaisesRegex(ValueError, "verify"):
            server.api_restart(dict(self.body, ticket=server.api_restart(self.body)["ticket"], mode="auto"))

        self.assertIsNone(self.rec)
        self.assertEqual(self.stop.call_count, 2)
        self.assertEqual(json.loads(self.file.read_text()), self.saved)

    def test_obscured_footer_never_preselects_a_historical_mode(self):
        self.mode.return_value = None
        self.rec.update(status="busy", _proc_start=100)
        self.file.write_text(json.dumps({**self.saved, "respawnFlags": ["--dangerously-skip-permissions"]}))
        self.assertIsNone(server.api_restart(self.body)["current"])
        path = self.file.parent / "fixture.jsonl"
        with patch.object(server, "transcript_of", return_value=str(path)), patch.object(server, "scan", return_value={"in_flight": False}):
            path.write_text(json.dumps(dict(type="user", sessionId=self.sid, permissionMode="bypassPermissions",
                                            timestamp="1970-01-01T00:02:00Z")))
            for status in ("busy", "waiting", "idle"):
                self.rec["status"] = status
                self.assertIsNone(server.api_restart(self.body)["current"])

    def test_unreadable_footer_stops_only_new_holder_and_restores_flags(self):
        preview = server.api_restart(self.body)
        self.mode.return_value = None
        with self.assertRaisesRegex(ValueError, "Restored"):
            server.api_restart(dict(self.body, ticket=preview["ticket"], mode="bypassPermissions"))
        self.assertIsNone(self.rec)
        self.assertEqual(self.stop.call_count, 2)
        self.assertEqual(json.loads(self.file.read_text()), self.saved)

    def test_process_must_exit_before_edit(self):
        self.kill.side_effect = None
        with self.assertRaisesRegex(ValueError, "has not exited"):
            server.api_restart(dict(self.body, ticket=server.api_restart(self.body)["ticket"], mode="auto"))
        self.assertEqual(json.loads(self.file.read_text()), self.saved)
        self.resume.assert_not_called()

    def test_options_and_footer(self):
        flags = ["--remote-control", "--permission-mode=auto", "--dangerously-skip-permissions", "--", "test"]
        self.assertEqual(actions.permission_flags(flags, "acceptEdits")[1],
                         ["--remote-control", "--permission-mode", "acceptEdits", "--", "test"])
        for label, mode in zip(("bypass permissions", "auto mode", "accept edits", "plan mode", "manual mode"),
                               actions.RESTART_MODES):
            self.assertEqual(driver.permission_footer(["─" * 50, "  ⏵⏵ " + label + " on · ← for agents"]), mode)
        self.assertIsNone(driver.permission_footer(["⏸ plan mode on", "─" * 50, "other"]))
        self.file.write_text(json.dumps({**self.saved, "respawnFlags": flags}))
        with self.assertRaisesRegex(ValueError, "Remote Control"):
            server.api_restart(self.body)
        self.stop.assert_not_called()

    def test_failed_wake_restores_permissions_while_stopped(self):
        self.resume.side_effect = ValueError("launch failed")
        with self.assertRaisesRegex(ValueError, "Restored"):
            server.api_restart(dict(self.body, ticket=server.api_restart(self.body)["ticket"], mode="bypassPermissions"))
        self.assertEqual(json.loads(self.file.read_text()), self.saved)

    def test_daemon_reorders_model_before_failed_verification(self):
        ticket = server.api_restart(self.body)["ticket"]

        def unreadable(*args):
            saved = json.loads(self.file.read_text())
            saved["respawnFlags"] = ["--dangerously-skip-permissions", "--model", "haiku"]
            self.file.write_text(json.dumps(saved))

        self.mode.side_effect = unreadable
        with self.assertRaisesRegex(ValueError, "Restored"):
            server.api_restart(dict(self.body, ticket=ticket, mode="bypassPermissions"))
        self.assertEqual(json.loads(self.file.read_text()), self.saved)
