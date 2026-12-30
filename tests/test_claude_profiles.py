import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

import actions
import claude_profiles
import driver
import server
from usage_ledger import Ledger


class ClaudeProfilesTest(unittest.TestCase):
    sid = "22222222-2222-4222-8222-222222222222"

    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.a, self.b, self.state = (directory / name for name in ("a", "b", "state"))
        self.b.mkdir()
        self.state.mkdir()
        self.config = self.b / ".claude.json"
        self.config.write_text('{"remoteControlAtStartup": false}')
        self.settings = self.state / "settings.json"
        self.settings.write_text(json.dumps({"claude_profile_b": str(self.b)}))
        self.enterContext(patch.dict(os.environ, {"SESS_CLAUDE_HOME": str(self.a), "SESS_DIR": str(self.state)}))
        self.enterContext(patch.object(actions, "SESS", str(self.state)))

    def test_the_remembered_accounts_and_status_files_follow_every_change(self):
        def ids():
            return [p.id for p in claude_profiles.configured()]

        self.assertEqual(ids(), ["a", "b"])
        with patch.object(claude_profiles, "_read_configured", side_effect=AssertionError("nothing changed")):
            self.assertEqual(ids(), ["a", "b"])
        self.settings.write_text("{}")
        self.assertEqual(ids(), ["a"])
        self.settings.write_text(json.dumps({"claude_profile_b": str(self.b)}))
        self.assertEqual(ids(), ["a", "b"])
        (self.b / "sessions").symlink_to(self.state)        # a link that may not be there is seen at once
        with self.assertRaisesRegex(ValueError, "separate config directory"):
            claude_profiles.configured()
        (self.b / "sessions").unlink()

        b = claude_profiles.configured()[1]
        self.assertEqual(list(claude_profiles.records(b)), [])
        (self.b / "sessions").mkdir()
        one, two = self.b / "sessions" / "1.json", self.b / "sessions" / "2.json"
        one.write_text('{"sessionId": "x1"}')
        two.write_text('{"sessionId": "y"}')

        def seen():
            return sorted(r["sessionId"] for _, r in claude_profiles.records(b))
        self.assertEqual(seen(), ["x1", "y"])
        with patch.object(claude_profiles.json, "load", side_effect=AssertionError("nothing changed")):
            self.assertEqual(seen(), ["x1", "y"])
        for _, row in claude_profiles.records(b):
            row["sessionId"] = "changed by a caller"
        one.write_text('{"sessionId": "x2"}')               # same length, same file
        two.unlink()
        self.assertEqual(seen(), ["x2"])
        one.write_text('{"sess')                            # half written: left out, back when complete
        self.assertEqual(seen(), [])
        one.write_text('{"sessionId": "x2"}')
        self.assertEqual(seen(), ["x2"])

    def test_a_status_snapshot_without_an_account_follows_the_marked_one_beside_it(self):
        sid = "8" * 8 + "-8888-8888-8888-888888888888"
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            self.assertEqual(claude_profiles.snapshot_account(sid, {"sid": sid}, {}, state), "a")
            (state / "status").mkdir()
            (state / "status" / f"b-{sid}.json").write_text("{}")
            self.assertEqual(claude_profiles.snapshot_account(sid, {"sid": sid}, {}, state), "b")

    def test_an_older_simmer_never_sees_a_letter_it_does_not_know(self):
        """It refuses to list any session when a record in claude-accounts names another account than a or b."""
        first, more = self.state / "claude-accounts", self.state / "claude-accounts-more"
        for account in "abcbdcaca":
            claude_profiles.remember(self.sid, account)
            self.assertEqual(claude_profiles.saved(self.sid), account)
            self.assertEqual([(d.name, p.read_text()) for d in (first, more) if d.exists() for p in d.iterdir()],
                             [(claude_profiles.owner_folder(account), account)])

    def test_a_shared_and_a_separate_account_beside_each_other(self):
        """B links the first account's projects, C keeps its own: each session goes to its account, never by a guess."""
        c = self.state.with_name("c")
        c.mkdir()
        (c / ".claude.json").write_text('{"remoteControlAtStartup": false}')
        (self.a / "projects" / "p").mkdir(parents=True)
        (self.b / "projects").symlink_to(self.a / "projects")
        (c / "projects" / "p").mkdir(parents=True)
        self.settings.write_text(json.dumps({"claude_profile_c": str(c), "claude_profile_b": str(self.b)}))
        profiles = claude_profiles.configured()
        self.assertEqual("".join(p.id for p in profiles), "abc")
        self.assertEqual([p.id for p in claude_profiles.separate(profiles)], ["c"])
        self.assertFalse(server.one_folder())
        sids = {k: k * 8 + "-1111-4111-8111-111111111111" for k in "abc"}
        for k, home in (("a", self.a), ("b", self.a), ("c", c)):
            (home / "projects" / "p" / (sids[k] + ".jsonl")).write_text("{}\n")
        claude_profiles.remember(sids["b"], "b")
        self.enterContext(patch.object(driver, "registry_record", return_value=None))
        with patch.object(server, "PATHS", {}), patch.object(server, "CC", str(self.a)):
            for k, sid in sids.items():
                path = server.transcript_of(sid)
                self.assertTrue(path.startswith(str(c if k == "c" else self.a)))
                self.assertEqual(claude_profiles.for_session(sid, path).id, k)
                self.assertEqual(claude_profiles.for_session(sid).id, k)
                self.assertEqual(server.row_account(sid, {}, path), k)
        # C is taken out of Simmer: its sessions are refused, B's and the first account's go on.
        self.settings.write_text(json.dumps({"claude_profile_b": str(self.b)}))
        with self.assertRaisesRegex(ValueError, "Claude C profile is no longer configured"):
            claude_profiles.for_session(sids["c"], c / "projects" / "p" / (sids["c"] + ".jsonl"))
        claude_profiles.remember(sids["c"], "c")
        with self.assertRaisesRegex(ValueError, "Claude C profile is no longer configured"):
            claude_profiles.for_session(sids["c"])
        self.assertEqual([claude_profiles.for_session(sids[k]).id for k in "ab"], ["a", "b"])

    def test_every_account_has_its_own_usage_and_marked_snapshots(self):
        c = self.state.with_name("c")
        c.mkdir()
        (c / ".claude.json").write_text('{"remoteControlAtStartup": false}')
        self.settings.write_text(json.dumps({"claude_profile_b": str(self.b), "claude_profile_c": str(c)}))
        status = self.state / "status"
        status.mkdir()
        later = time.time() + 3600
        for used, letter in ((10, "a"), (20, "b"), (30, "c")):
            sid = letter * 8 + "-1111-4111-8111-111111111111"
            row = {"sid": sid, "ts": time.time(), "rate_limits": {"seven_day": {"used_percentage": used, "resets_at": later}}}
            (status / f"{sid}.json").write_text(json.dumps(row))        # the user's own status line: no account in it
            if letter != "a":
                (status / f"{letter}-{sid}.json").write_text(json.dumps({**row, "account": letter}))
        with patch.object(server, "STATUS_DIR", str(status)), patch.object(server, "_usage_cache", {"at": time.time(), "codex": None}):
            usage = server.usage(server.status_snapshots(refresh=True), time.time())
        self.assertEqual({k: v and v["week"] for k, v in usage.items()},
                         {"claude": 10, "codex": None, "claude-b": 20, "claude-c": 30})
        with Ledger(self.a, self.state / "codex", self.state) as ledger:
            ledger.refresh()
            self.assertEqual(dict(ledger.conn.execute("SELECT provider, used FROM meters")),
                             {"claude": 10, "claude-b": 20, "claude-c": 30})
        self.assertIsNotNone(server.usage_period("claude-c"))
        self.assertIsNone(server.usage_period("claude-d"))

    def test_new_requires_verified_b_login_before_creating_a_folder(self):
        self.assertIn("Not configured", actions.account_unavailable(None))
        with patch.object(actions.subprocess, "run") as run:
            run.return_value = Mock(stdout='{"loggedIn": false}', returncode=1)
            target = self.state / "not-created"
            with self.assertRaisesRegex(ValueError, "Not logged in"):
                actions.new_session(str(target), account="b", create_folder=True)
            self.assertFalse(target.exists())
            self.assertEqual(run.call_args.args[0], ["claude", "auth", "status"])
            self.assertEqual(run.call_args.kwargs["env"]["CLAUDE_CONFIG_DIR"], str(self.b))
            run.return_value = Mock(stdout='{"loggedIn":true}', returncode=0)
            self.assertIsNone(actions.account_unavailable(claude_profiles.get("b")))
            run.return_value = Mock(stdout="unreadable", returncode=0)
            self.assertIn("Could not check", actions.account_unavailable(claude_profiles.get("b")))

    def test_fork_wakes_on_its_own_profile(self):
        path = self.b / "projects/fixture" / f"{self.sid}.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"type": "user", "cwd": str(self.state)}) + "\n")
        with patch.object(driver, "registry_record", return_value=None), patch.object(actions, "rebind_claude"), \
                patch.object(actions, "resume", return_value={"sid": self.sid, "job": "fixture"}) as resume:
            server.resume_fork(self.sid, str(path), {}, name="fork", cwd=str(self.state))
            self.assertEqual(resume.call_args.kwargs["profile"], claude_profiles.get("b"))

    def test_selects_credentials_environment_without_modifying_parent(self):
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/other", "ANTHROPIC_API_KEY": "fixture"}):
            self.assertEqual(claude_profiles.get("a").env()["CLAUDE_CONFIG_DIR"], str(self.a))
            default = claude_profiles.Profile("a", Path.home() / ".claude")
            self.assertNotIn("CLAUDE_CONFIG_DIR", default.env())
            env = claude_profiles.get("b").env()
            self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(self.b))
            self.assertNotIn("ANTHROPIC_API_KEY", env)
            self.assertEqual(os.environ["CLAUDE_CONFIG_DIR"], "/other")
        self.config.write_text('{"remoteControlAtStartup": true}')
        with self.assertRaisesRegex(ValueError, "Remote Control"):
            claude_profiles.get("b").env()

    def test_a_removed_b_profile_never_falls_back_to_a(self):
        path = self.b / "projects" / "fixture" / f"{self.sid}.jsonl"
        path.parent.mkdir(parents=True)
        path.touch()
        self.assertEqual(claude_profiles.for_session(self.sid, path).id, "b")
        self.settings.write_text("{}")
        with self.assertRaisesRegex(ValueError, "no longer configured"):
            claude_profiles.for_session(self.sid, path)
        with self.assertRaisesRegex(ValueError, "no longer configured"):
            claude_profiles.for_session(self.sid)

    def test_duplicate_sid_is_rejected_even_with_cached_transcript(self):
        for home in (self.a, self.b):
            path = home / "projects/fixture" / f"{self.sid}.jsonl"
            path.parent.mkdir(parents=True)
            path.touch()
        with patch.object(server, "PATHS", {self.sid: str(path)}):
            with self.assertRaisesRegex(ValueError, "More than one Claude account"):
                server.transcript_of(self.sid)
            with self.assertRaisesRegex(ValueError, "More than one Claude account"):
                server.session_profile(self.sid)

    def test_job_without_a_transcript_stays_on_b(self):
        path = self.b / "jobs/different-job/state.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"sessionId": self.sid}))
        self.assertEqual(claude_profiles.for_session(self.sid).id, "b")

    def test_linked_b_project_folder_cannot_route_into_a(self):
        a_project = self.a / "projects/fixture"
        a_project.mkdir(parents=True)
        (a_project / f"{self.sid}.jsonl").touch()
        b_project = self.b / "projects/fixture"
        b_project.parent.mkdir()
        b_project.symlink_to(a_project)
        with self.assertRaisesRegex(ValueError, "resolves outside"):
            claude_profiles.for_session(self.sid, b_project / f"{self.sid}.jsonl")

    def test_isolated_port_cannot_use_the_live_state_dir(self):
        with patch.object(server, "primary_port", return_value=8787), patch.dict(os.environ, {
            "CODEX_HOME": str(self.state / "codex"), "AGENT_CHAT_HOME": str(self.state / "chat"),
        }):
            server.verify_isolated(8897)
            with patch.dict(os.environ, {"SESS_DIR": str(Path.home() / ".claude/sess")}):
                with self.assertRaisesRegex(ValueError, "SESS_DIR"):
                    server.verify_isolated(8897)
            with patch.dict(os.environ, {"SESS_CLAUDE_HOME": str(Path.home() / ".claude")}):
                with self.assertRaisesRegex(ValueError, "SESS_CLAUDE_HOME"):
                    server.verify_isolated(8897)

    def test_refuses_unrelated_linked_projects(self):
        (self.b / "projects").symlink_to(self.a / "unrelated")
        with self.assertRaisesRegex(ValueError, "separate"):
            claude_profiles.get("b")

    def test_jobs_stay_in_the_originating_daemon(self):
        def run(*args, env, **kwargs):
            account = "b" if env.get("CLAUDE_CONFIG_DIR") == str(self.b) else "a"
            return type("Response", (), {"stdout": json.dumps([
                {"kind": "background", "id": "same-job", "sessionId": account},
            ]), "returncode": 0})()

        with patch.object(actions, "_jobs", {}), patch.object(actions.subprocess, "run", side_effect=run) as command:
            rows = actions.jobs(fresh=True)
            self.assertEqual([rows[account]["account"] for account in "ab"], ["a", "b"])
            actions.stop("same-job", profile=claude_profiles.get("b"))
            self.assertEqual(command.call_args.kwargs["env"]["CLAUDE_CONFIG_DIR"], str(self.b))
            self.assertEqual(command.call_args.args[0], ["claude", "stop", "same-job"])

    def test_trust_offer_cannot_be_replayed_against_a(self):
        cwd = str(self.state)
        with patch.object(server, "TOKEN", "fixture"), patch.object(actions, "trust_workspace") as trust:
            offer = server.workspace_error(actions.WorkspaceNotTrusted(cwd, account="b"))["trust"]
            with self.assertRaises(ValueError):
                server.api_trust_workspace({**offer, "account": "a"})
            trust.assert_not_called()
            server.api_trust_workspace(offer)
            self.assertEqual(trust.call_args.kwargs["account"], "b")

    def test_trust_offer_cannot_be_replayed_after_changing_b_path(self):
        cwd = str(self.state)
        with patch.object(server, "TOKEN", "fixture"), patch.object(actions, "trust_workspace") as trust:
            offer = server.workspace_error(actions.WorkspaceNotTrusted(cwd, account="b"))["trust"]
            self.settings.write_text(json.dumps({"claude_profile_b": str(self.b.with_name("another-b"))}))
            with self.assertRaisesRegex(ValueError, "expired"):
                server.api_trust_workspace(offer)
            trust.assert_not_called()

    def test_created_workspace_identity_is_account_specific(self):
        path = self.state / "created-workspaces.json"
        identity = actions.workspace_identity(str(self.state))
        path.write_text(json.dumps({str(self.state): identity}))
        self.assertTrue(actions.known_workspace(str(self.state), identity))
        self.assertFalse(actions.known_workspace(str(self.state), identity, account="b"))

    def test_a_folder_trusted_on_one_account_is_known_on_the_others(self):
        folder = self.state / "repos" / "law"
        folder.mkdir(parents=True)
        cwd = os.path.realpath(folder)
        identity = actions.workspace_identity(cwd)
        config = claude_profiles.get("a").config
        config.parent.mkdir(parents=True, exist_ok=True)
        for trusted in (False, True):
            config.write_text(json.dumps({"projects": {os.path.dirname(cwd): {"hasTrustDialogAccepted": trusted}}}))
            self.assertIs(actions.known_workspace(cwd, identity, account="b"), trusted)
        # Only another account's word counts here: this one was just asked by Claude itself.
        self.assertFalse(actions.known_workspace(cwd, identity, account="a"))

    def test_saved_b_job_cannot_enable_remote_control_on_attach(self):
        profile = claude_profiles.get("b")
        job = self.b / "jobs" / "example"
        job.mkdir(parents=True)
        (job / "state.json").write_text(json.dumps({"sessionId": self.sid, "respawnFlags": ["--remote-control"]}))
        with patch.object(claude_profiles, "for_session", return_value=profile), patch.object(driver, "Attached") as attach:
            with self.assertRaisesRegex(ValueError, "Remote Control"):
                driver._attach(self.sid, "example")
            attach.assert_not_called()
        for text in ("/rc", "/remote-control name", "/remote-control\nname", "/login"):
            with self.assertRaises(ValueError):
                driver.validate_profile_input(profile, text)
            driver.validate_profile_input(claude_profiles.get(), text)

    def test_unmarked_snapshot_of_a_b_session_counts_for_b(self):
        now = time.time()
        sid = "268c71a6-81ab-40ac-9ca9-df815dcf8665"
        (self.state / "claude-accounts").mkdir(exist_ok=True)
        (self.state / "claude-accounts" / sid).write_text("b")
        snapshots = {
            "a-sid": {"sid": "a-sid", "account": "a", "ts": now - 50,
                      "rate_limits": {"seven_day": {"used_percentage": 99, "resets_at": now + 60}}},
            sid: {"sid": sid, "ts": now - 1,  # the user's own status line: no account field
                  "rate_limits": {"seven_day": {"used_percentage": 6, "resets_at": now + 60}}},
        }
        with patch.object(claude_profiles, "state_home", return_value=self.state):
            self.assertEqual(server.claude_usage(snapshots, now, "a")["week"], 99)
            self.assertEqual(server.claude_usage(snapshots, now, "b")["week"], 6)

    def test_same_id_snapshot_history_and_old_ledger_sample(self):
        status = self.state / "status"
        status.mkdir()
        launches = {self.sid: dict(account_history=[dict(account="a", target="b", at=20)])}
        (self.state / "launched.json").write_text(json.dumps(launches))
        for prefix, at, pct in [("b-", 10, 95), ("", 30, 7)]:
            (status / f"{prefix}{self.sid}.json").write_text(json.dumps(dict(
                sid=self.sid, ts=at, rate_limits=dict(seven_day=dict(used_percentage=pct, resets_at=100)))))
        with patch.object(server, "STATUS_DIR", str(status)), patch.object(actions, "launched", return_value=launches):
            snaps = server.status_snapshots()
            self.assertEqual(server.claude_usage(snaps, 40, "a")["week"], 95)
            self.assertEqual(server.claude_usage(snaps, 40, "b")["week"], 7)
        with Ledger(self.a, self.state / "codex", self.state) as ledger:
            transcript = self.a / "projects" / "demo" / (self.sid + ".jsonl")
            transcript.parent.mkdir(parents=True)
            transcript.write_text(json.dumps(dict(type="rate_limit_event", timestamp=5, rate_limits=dict(
                seven_day=dict(used_percentage=90, resets_at=100)))) + "\n")
            ledger.refresh()
            # Simulate the old collector with an already indexed transcript.
            ledger.conn.execute("DROP TABLE legacy_claude_meters")
            ledger.conn.execute("DELETE FROM meters WHERE ts > 5")
            ledger.conn.execute("INSERT INTO meters VALUES ('claude','weekly','account',25,6,100)")
            ledger.conn.execute("INSERT INTO meters VALUES ('claude','weekly','account',30,7,100)")
            ledger.conn.commit()
            ledger.refresh()
            self.assertEqual(ledger.conn.execute("SELECT count(*) FROM legacy_claude_meters").fetchone()[0], 3)
            for path in status.glob("*.json"):
                path.unlink()
            ledger.refresh()
            self.assertEqual(ledger.conn.execute("SELECT provider,used FROM meters ORDER BY ts").fetchall(),
                             [("claude", 90), ("claude", 95), ("claude-b", 7)])

    def test_meter_uses_separate_account_and_expiry(self):
        now = time.time()
        status = self.state / "status"
        status.mkdir()
        snapshots = {}
        for account, pct in (("a", 19), ("b", 81)):
            snapshot = {"account": account, "ts": now - 1,
                        "rate_limits": {"seven_day": {"used_percentage": pct, "resets_at": now + 60}}}
            (status / f"{account}.json").write_text(json.dumps(snapshot))
            snapshots[account] = snapshot
        self.assertEqual(server.claude_usage(snapshots, now, "a")["week"], 19)
        self.assertEqual(server.claude_usage(snapshots, now, "b")["week"], 81)
        self.assertIsNone(server.claude_usage(snapshots, now + 100, "b")["week"])
        ledger = Ledger(claude_home=self.a, codex_home=self.state / "codex", sess_dir=self.state)
        with ledger:
            ledger.refresh()
        self.assertEqual(ledger.read_period("claude", now=now)["used_pct"], 19)
        self.assertEqual(ledger.read_period("claude-b", now=now)["used_pct"], 81)

    def share(self):
        path = self.a / "projects/fixture" / f"{self.sid}.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"sessionId": self.sid, "type": "user", "cwd": str(self.state)}) + "\n")
        (self.b / "projects").symlink_to(self.a / "projects")
        self.enterContext(patch.object(server, "CC", str(self.a)))
        self.enterContext(patch.object(server, "PATHS", {}))
        return path

    def test_shared_transcript_wakes_on_recorded_account_even_after_registry_disappears(self):
        path = self.share()
        self.assertEqual(server.transcript_of(self.sid), str(path))
        with patch.object(driver, "registry_record", return_value=None):
            self.assertEqual(server.session_profile(self.sid).id, "a")
        with patch.object(driver, "registry_record", return_value={"account": "b"}):
            self.assertEqual(server.session_profile(self.sid).id, "b")
        with patch.object(driver, "registry_record", return_value=None), patch.object(actions, "rebind_claude"), \
                patch.object(actions, "resume", return_value={"sid": self.sid, "job": "fixture"}) as resume:
            server.PATHS.clear()
            server.resume_fork(self.sid, server.transcript_of(self.sid), {}, cwd=str(self.state))
            self.assertEqual(resume.call_args.kwargs["profile"].home, self.b)
            self.assertEqual(server.projects_root(self.sid, str(path)), str(self.a / "projects"))
            self.settings.write_text("{}")
            with self.assertRaisesRegex(ValueError, "no longer configured"):
                server.session_profile(self.sid)

    def test_shared_fork_and_slim_inherit_b(self):
        path = self.share()
        child = "33333333-3333-4333-8333-333333333333"
        claude_profiles.remember(self.sid, "b")
        with patch.object(driver, "registry_record", return_value=None), \
                patch.object(server.slim, "slim", return_value=(child, {})), patch.object(server, "move_keepalive"):
            server.slim_into_fork(self.sid, "all", 10)
            self.assertEqual(claude_profiles.for_session(child, path.with_name(child+".jsonl")).id, "b")

    def test_shared_history_and_ledger_count_once(self):
        path = self.share()
        history = self.a / "history.jsonl"
        history.write_text(json.dumps({"sessionId": self.sid, "display": "hello", "timestamp": 1000}) + "\n")
        (self.b / "history.jsonl").symlink_to(history)
        with patch.object(server, "HISTORY", str(history)), patch.object(server, "_hist_cache", {"key": None}):
            self.assertEqual(server.history()[self.sid]["n"], 1)
        side = path.parent / self.sid / "subagents/agent-1.jsonl"
        side.parent.mkdir(parents=True)
        side.touch()
        with Ledger(claude_home=self.a, codex_home=self.state / "codex", sess_dir=self.state) as ledger:
            ledger.refresh()
            claude_profiles.remember(self.sid, "b")
            ledger.refresh()
            self.assertEqual(ledger.conn.execute("SELECT provider FROM files").fetchall(),
                             [("claude-b",), ("claude-b",)])

    def test_b_terminal_uses_profile_traffic_guard(self):
        row = dict(cli="claude", account="b", job="1234abcd", sid=self.sid, cwd=str(self.state))
        with patch.object(server, "session_snapshot", return_value={"projects": [{"sessions": [row]}]}), \
                patch.object(server, "session_profile", return_value=claude_profiles.get("b")), \
                patch.object(actions, "verify_job"), patch.object(server.shutil, "which", return_value="/bin/claude"), \
                patch.object(server.subprocess, "run", return_value=Mock(returncode=0)) as run:
            server.open_session_terminal(self.sid, 7)
        command = run.call_args.args[0][-1]
        self.assertIn("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1", command)
        self.assertIn("CLAUDE_CONFIG_DIR=" + str(self.b), command)

    def test_hooks_created_when_b_is_enabled_after_startup(self):
        path = Path(actions.hooks_settings(claude_profiles.get("b")))
        with patch.object(actions, "HOOKS_SETTINGS", str(self.state / "hooks-settings.json")):
            actions.sync_settings()
            self.assertTrue(json.loads(path.read_text())["statusLine"]["command"].endswith("status_line.py b"))
            path.unlink()
            flags = actions._launch_flags(None, None, None, profile=claude_profiles.get("b"))
            self.assertIn(str(path), flags)
            self.assertIn("PermissionRequest", json.loads(path.read_text())["hooks"])

    def test_mirror_settings_tracks_deletions_and_keeps_private_defaults(self):
        self.a.mkdir()
        source, target = self.a / "settings.json", self.b / "settings.json"
        source.write_text('{"remoteControlAtStartup":true,"agentPushNotifEnabled":true,"model":"first"}')
        target.write_text('{"theme":"auto"}')
        before = source.stat()
        stamp = actions.sync_settings()
        self.assertEqual(source.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(json.loads(target.read_text()), {"remoteControlAtStartup": False,
                         "agentPushNotifEnabled": False, "theme": "auto", "env": {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}, "model": "first"})
        source.write_text('{"effortLevel":"high"}')
        actions.sync_settings(stamp)
        self.assertEqual(json.loads(target.read_text()), {"remoteControlAtStartup": False,
                         "agentPushNotifEnabled": False, "theme": "auto", "env": {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}, "effortLevel": "high"})
        self.settings.write_text("{}")
        source.write_text("{}")
        self.assertIsNone(actions.sync_settings())
        self.assertIn("effortLevel", json.loads(target.read_text()))

    def test_refuse_mirror_into_a(self):
        self.a.mkdir()
        source = self.a / "settings.json"
        source.write_text('{"remoteControlAtStartup":true}')
        (self.b / "settings.json").symlink_to(source)
        with self.assertRaises(ValueError):
            actions.sync_settings()
        self.assertTrue(json.loads(source.read_text())["remoteControlAtStartup"])

    def test_ambiguous_live_account_does_not_change_owner(self):
        claude_profiles.remember(self.sid, "a")
        other = "33333333-3333-4333-8333-333333333333"
        rows = ([{"sessionId": self.sid, "account": key, "pid": 1000 + i} for i, key in enumerate(("a", "b"))]
                + [{"sessionId": other, "account": "b", "pid": 1002}])
        with patch.object(server, "SKILLS", Mock(live_sessions=lambda: rows)), \
                patch.object(server, "_live_cache", {"at": 0}):
            listed = server.live()
        # the unclear session is left out and keeps its owner; the rest of the list still comes through
        self.assertEqual([r["sessionId"] for r in listed], [other])
        self.assertEqual(claude_profiles.saved(self.sid), "a")
        self.assertEqual(claude_profiles.saved(other), "b")

    def test_only_local_skill_links_and_no_a_routing(self):
        src, dst = self.a / "skills", self.b / "skills"
        for root in (src, dst):
            (root / "synced").mkdir(parents=True)
            (root / "own").mkdir()
        (src / "first").mkdir()
        (self.a / "settings.json").write_text(json.dumps({"apiKeyHelper": "a", "extraKnownMarketplaces": {},
            "env": {"ANTHROPIC_API_KEY": "fixture", "CLAUDE_CODE_PLUGIN_CACHE_DIR": "a", "EDITOR": "vi"}}))
        (self.b / "settings.json").write_text('{"apiKeyHelper":"b","env":{"CUSTOM":"mine"}}')
        stamp = actions.sync_settings()
        self.assertEqual((dst / "first").resolve(), src / "first")
        self.assertFalse((dst / "synced").is_symlink())
        self.assertFalse((dst / "own").is_symlink())
        (src / "first").rename(src / "second")
        actions.sync_settings(stamp)
        self.assertFalse((dst / "first").is_symlink())
        self.assertEqual((dst / "second").resolve(), src / "second")
        out = json.loads((self.b / "settings.json").read_text())
        self.assertEqual(out["apiKeyHelper"], "b")
        self.assertNotIn("extraKnownMarketplaces", out)
        self.assertEqual(out["env"], {"CUSTOM": "mine", "EDITOR": "vi", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})

    def test_version_review_is_conservative_for_new_binaries(self):
        import claude_check
        binary = self.state / "binary"
        binary.write_bytes(b"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC /api/claude_code/user_settings")
        self.assertIn("settings upload path", claude_check.upload_review("3.0", binary))
        binary.write_bytes(b"no switch here")
        self.assertIn("memory local", claude_check.upload_review("3.0", binary))
        binary.write_bytes(b"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")
        self.assertIsNone(claude_check.upload_review("3.0", binary))     # clean scan: no warning
        with patch.object(claude_check, "save") as save, patch.object(claude_check.shutil, "which", return_value=binary), \
                patch.object(claude_check.claude_profiles, "configured", return_value=["a", "b"]):
            claude_check.check_uploads({"upload_review_version": "3.0"}, "3.0")
            save.assert_not_called()
            claude_check.check_uploads({}, "3.0")
            self.assertEqual(save.call_args.kwargs["upload_review_version"], "3.0")
            self.assertIsNone(save.call_args.kwargs["upload_warning"])

    def test_migration_plan_only_and_preflight(self):
        import share_claude_work as share
        for name in share.DIRECTORIES:
            (self.a / name).mkdir(parents=True)
        (self.a / share.HISTORY).touch()
        (self.b / "settings.json").write_text(json.dumps({"remoteControlAtStartup": False,
            "env": {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}}))
        path = self.b / "projects" / "fixture" / (self.sid + ".jsonl")
        path.parent.mkdir(parents=True)
        path.touch()
        (path.parent / "memory").mkdir()
        (path.parent / "memory/work.md").write_text("private")
        (self.b / "file-history" / self.sid).mkdir(parents=True)
        (self.b / "file-history" / self.sid / "saved").touch()
        (self.b / share.HISTORY).write_text(json.dumps({"sessionId": self.sid}) + "\n")
        steps = share.plan(self.a, self.b, [self.sid])
        self.assertIn(("move", "projects/fixture/memory/work.md"), steps)
        self.assertNotIn(("append", share.HISTORY), steps)
        self.assertNotIn(("move", f"file-history/{self.sid}/saved"), steps)
        self.assertEqual(share.preflight(self.a, self.b, self.state, steps), {self.sid})
        (self.b / ".config.json").write_text('{"remoteControlAtStartup":true}')
        with self.assertRaisesRegex(ValueError, "Remote Control"):
            share.preflight(self.a, self.b, self.state, steps)
        (self.b / ".config.json").write_text('{"remoteControlAtStartup":false}')
        (self.a / "projects/fixture").mkdir()
        (self.a / "projects/fixture" / path.name).touch()
        with self.assertRaisesRegex(ValueError, "conflict"):
            share.preflight(self.a, self.b, self.state, steps)
        self.assertTrue(path.is_file())

    def test_existing_copy_drops_matching_a_routing_and_preserves_distinct_b_fields(self):
        self.a.mkdir()
        original = {"apiKeyHelper": "a", "extraKnownMarketplaces": {"shop": "a"}, "env": {
            "ANTHROPIC_API_KEY": "fixture", "CLAUDE_CODE_PLUGIN_CACHE_DIR": "a", "EDITOR": "vi"}}
        (self.a / "settings.json").write_text(json.dumps(original))
        (self.b / "settings.json").write_text(json.dumps({**original, "theme": "auto"}))
        actions.sync_settings()
        out = json.loads((self.b / "settings.json").read_text())
        self.assertNotIn("apiKeyHelper", out)
        self.assertNotIn("extraKnownMarketplaces", out)
        self.assertEqual(out["theme"], "auto")
        self.assertEqual(out["env"], {"EDITOR": "vi", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})

    def test_migration_marker_is_complete_and_exclusive(self):
        import share_claude_work as share
        share.publish_owner(self.state, self.sid)
        marker = self.state / self.sid
        inode = marker.stat().st_ino
        share.publish_owner(self.state, self.sid)
        self.assertEqual(marker.stat().st_ino, inode)
        self.assertEqual(marker.read_text(), "b")
        marker.write_text("a")
        with self.assertRaisesRegex(ValueError, "no longer belongs"):
            share.publish_owner(self.state, self.sid)
        self.assertEqual(marker.read_text(), "a")

    def test_rotated_a_provider_copy_cannot_launch_b(self):
        self.a.mkdir()
        (self.a / "settings.json").write_text('{"apiKeyHelper":"current"}')
        for stale in ({"apiKeyHelper": "old"}, {"env": {"ANTHROPIC_AUTH_TOKEN": "old"}}):
            (self.b / "settings.json").write_text(json.dumps(stale))
            actions.sync_settings()
            with self.assertRaisesRegex(ValueError, "Remove provider"):
                claude_profiles.get("b").env()
