import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

import actions
import claude_profiles as profiles
import driver
import server


class ContinueAccountTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.a, self.b, state = (root / n for n in ("a", "b", "state"))
        self.sid = str(uuid.uuid4())
        self.path = self.a / "projects" / server.claude_project_folder(str(root)) / (self.sid + ".jsonl")
        self.path.parent.mkdir(parents=True)
        self.b.mkdir()
        (self.b / "projects").symlink_to(self.a / "projects")
        self.owners = {k: dict(accountUuid=str(uuid.uuid4()), organizationUuid=str(uuid.uuid4())) for k in "ab"}
        for label, home in (("a", self.a), ("b", self.b)):
            (home / ".claude.json").write_text(json.dumps({
                "oauthAccount": dict(self.owners[label], emailAddress="x@example.invalid"),
                "remoteControlAtStartup": False, "projects": {str(root): {"hasTrustDialogAccepted": True}}}))
        state.mkdir()
        (state / "settings.json").write_text(json.dumps({"claude_profile_b": str(self.b)}))
        self.enterContext(patch.dict(os.environ, SESS_DIR=str(state), SESS_CLAUDE_HOME=str(self.a)))
        self.enterContext(patch.multiple(server, PATHS={}, CC=str(self.a), TOKEN="test"))
        self.enterContext(patch.multiple(actions, SESS=str(state), LAUNCHED=str(state / "launched.json")))
        profiles.remember(self.sid, "a")
        self.body = dict(sid=self.sid, account="a", target="b", keep=1)
        self.rec = dict(kind="bg", sessionId=self.sid, jobId="same", pid=42, account="a", status="idle",
                        _proc_start=1, cwd=str(root))
        parent = None
        with self.path.open("w") as stream:
            for role in ("user", "assistant", "user", "assistant"):
                key = str(uuid.uuid4())
                msg = dict(role=role, content=[dict(type="text", text="short conversation")])
                if role == "assistant":
                    msg.update(model="claude-haiku-4-5", id=key, usage=dict(input_tokens=123, output_tokens=1))
                print(json.dumps(dict(type=role, uuid=key, parentUuid=parent, sessionId=self.sid, cwd=str(root),
                                      timestamp="2026-12-19T13:00:00Z", message=msg)), file=stream)
                parent = key
        def mock(module, name, **options):
            return self.enterContext(patch.object(module, name, **options))
        self.holder = mock(driver, "registry_record", side_effect=lambda sid: self.rec if self.rec and self.rec["sessionId"] == sid else None)
        self.available = mock(actions, "account_unavailable", return_value=None)
        self.real_jobs = actions.jobs
        self.jobs = mock(actions, "jobs", return_value={})
        self.activity = mock(server, "transcript_activity", return_value=dict(agents=[], tasks=[], workflows=[]))
        self.dialog = mock(server, "session_dialog", return_value=False)
        self.queue = mock(server.outbox, "for_session", return_value=[])
        mock(server, "resume_title", return_value="Demo")
        mock(server, "move_keepalive")
        mock(actions, "rebind_claude")
        self.store = server.SKILLS.StateStore(state, claude_roots=lambda: [self.a])
        self.enterContext(patch.object(server.SKILLS, "STORE", self.store))
        self.enterContext(patch.object(server, "STORE", self.store))
        self.fork = mock(self.store, "stage_account_copy", wraps=self.store.stage_account_copy)
        self.stop = mock(server, "stop_for_restart", side_effect=self.stopped)
        self.kill = mock(os, "kill", side_effect=ProcessLookupError)
        self.real_resume = actions.resume
        self.resume = mock(actions, "resume", side_effect=self.wake)
        self.terminal = mock(driver, "Attached").return_value
        self.terminal.view.return_value = (object(), False)
        self.terminal.interruptible.return_value = False

    def stopped(self, profile, job, pid):
        self.assertEqual((profile.id, job, pid), (self.rec["account"], self.rec["jobId"], self.rec["pid"]))
        sid = self.rec["sessionId"]
        self.rec = None
        self.jobs.return_value = {sid: dict(id=job, state="stopped")}
        if sid != self.sid:
            owner = profile.id
            self.jobs.side_effect = lambda *, fresh, profile: self.jobs.return_value if profile.id == owner else {}

    def wake(self, sid, cwd, perm, title, model, *, same_session, profile, transfer):
        self.assertTrue(same_session)
        self.assertIsNone(self.rec)
        self.rec = dict(sessionId=sid, kind="bg", pid=43, jobId="same", account=profile.id, status="idle",
                        _proc_start=2, cwd=cwd)
        path = profile.home / "jobs/same/state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(sessionId=sid, respawnFlags=[])))
        self.assertTrue(profiles.transferring(sid))
        profiles.remember(sid, profile.id)  # early registry poll
        self.assertEqual(profiles.saved(sid) == profile.id, sid != self.sid)
        return dict(ok=True, sid=sid, job="same")

    def test_quick_preview_keeps_the_same_ticket_without_stripping(self):
        with patch.object(server, "slim_estimate", side_effect=AssertionError):
            quick = server.api_continue_account(dict(self.body, asis_only=True))
        full = server.api_continue_account(self.body)
        self.assertEqual(quick["ticket"], full["ticket"])
        self.assertEqual(quick["modes"], {"asis": full["modes"]["asis"]})

    def request(self, mode="asis"):
        preview = server.api_continue_account(self.body)
        self.assertIn(mode, preview["modes"])
        return dict(self.body, ticket=preview["ticket"], mode=mode)

    def test_warm_price_requires_request_on_new_account(self):
        facts = dict(req_sent=1000, fresh=False)
        launches = {self.sid: dict(account_history=[dict(at=1050)])}
        self.assertIsNone(server.cache_warm_until(facts, 1100, 1200, self.sid, launches))
        facts["req_sent"] = 1060
        self.assertTrue(server.cache_warm_until(facts, 1100, 1200, self.sid, launches))
        marker = profiles.transfer_file(self.sid)
        marker.parent.mkdir()
        marker.touch()
        self.assertIsNone(server.cache_warm_until(facts, 1100, 1200, self.sid, launches))

    def test_menu_preconditions_and_short_auth_cache(self):
        for _ in range(2):
            server.continue_context(self.body, menu=True)
        self.assertEqual(self.available.call_count, 1)
        server.continue_context(self.body)
        self.assertEqual(self.available.call_count, 2)
        with patch.object(server, "distill_work", return_value={"cleaned": False}):
            with self.assertRaisesRegex(ValueError, "distill"):
                server.continue_context(self.body, menu=True)
        self.jobs.side_effect = lambda *, profile, fresh: {self.sid: dict(state="starting")} if profile.id == "b" else {}
        with self.assertRaisesRegex(ValueError, "starting"):
            server.continue_context(self.body, menu=True)
        marker = profiles.transfer_file(self.sid)
        marker.parent.mkdir()
        marker.touch()
        with self.assertRaisesRegex(ValueError, "pending"):
            server.continue_context(self.body, menu=True)

    def test_move_same_sid_and_back_preserves_history_and_owner_after_stop(self):
        for source, target in (("a", "b"), ("b", "a")):
            self.jobs.return_value = {}
            self.body.update(account=source, target=target)
            result = server.api_continue_account(self.request())
            self.assertEqual((result["sid"], result["account"]), (self.sid, target))
            self.assertEqual(actions.launched()[self.sid]["account"], target)
            self.rec = None
            self.assertEqual(profiles.for_session(self.sid).id, target)
        self.assertEqual([x["account"] for x in actions.launched()[self.sid]["account_history"]], ["a", "b"])
        self.assert_branch(self.sid)
        self.fork.assert_not_called()
        self.terminal.write.assert_not_called()

    def test_real_stripper_preserves_source_and_owns_new_id_on_target(self):
        before = self.path.read_bytes()
        result = server.api_continue_account(self.request("offload"))
        fork = result["fork"]
        self.assertNotEqual(fork, self.sid)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertTrue(self.path.with_name(fork + ".jsonl").is_file())
        self.rec = None
        self.assertEqual(profiles.for_session(fork).id, "b")
        self.assertEqual(profiles.for_session(self.sid).id, "a")
        self.fork.assert_called_once_with(fork)

    def own(self, account, path=None, **extra):
        """Owner rows as Claude writes them: before the first prompt, and again further down."""
        path = path or self.path
        row = json.dumps(dict(type="session-owner", **self.owners[account], via="login", sessionId=path.stem, **extra))
        lines = path.read_text().splitlines()
        path.write_text("\n".join([row, *lines[:2], row, *lines[2:], row]) + "\n")

    def owner_rows(self, sid):
        rows = [json.loads(line) for line in self.path.with_name(sid + ".jsonl").read_text().splitlines()]
        return rows, [row for row in rows if row["type"] == "session-owner"]

    def test_every_copy_belongs_to_the_destination_login(self):
        self.own("a")
        before = self.path.read_bytes()
        for mode in ("strip", "offload", "asis"):
            with self.subTest(mode=mode):
                self.jobs.return_value, self.jobs.side_effect, self.rec = {}, None, None
                result = server.api_continue_account(self.request(mode))
                rows, owners = self.owner_rows(result["fork"])
                self.assertEqual(owners, [dict(type="session-owner", **self.owners["b"], via="login",
                                               sessionId=result["fork"])])
                self.assertEqual(rows[0], owners[0])
                self.assertEqual({row["sessionId"] for row in rows if "sessionId" in row}, {result["fork"]})
                self.assertEqual(self.path.with_name(result["fork"] + ".jsonl").stat().st_mode & 0o777, 0o600)
                self.assertEqual(self.path.read_bytes(), before)
                self.assertFalse(list(self.path.parent.glob("*.owner")))
                self.rec = None

    def test_as_is_copies_everything_there_and_back(self):
        self.own("a")
        source = self.sid
        for account, target in (("a", "b"), ("b", "a")):
            self.jobs.return_value, self.jobs.side_effect = {}, None
            self.body.update(sid=source, account=account, target=target)
            preview = server.api_continue_account(self.body)
            self.assertTrue(preview["copy"])
            self.assertFalse(preview["reuse"])
            fork = server.api_continue_account(self.request())["fork"]
            self.assertNotIn(fork, (None, source))
            texts = [[r["message"]["content"] for r in self.owner_rows(s)[0] if "message" in r] for s in (source, fork)]
            self.assertEqual(*texts)
            self.assertEqual(self.owner_rows(fork)[1][-1]["accountUuid"], self.owners[target]["accountUuid"])
            self.assertEqual(profiles.saved(fork), target)
            self.assert_branch(fork)
            source = fork

    def test_as_is_keeps_the_id_when_the_destination_already_owns_it(self):
        self.own("b")
        before = self.path.read_bytes()
        self.assertFalse(server.api_continue_account(self.body)["copy"])
        self.assertEqual(server.api_continue_account(self.request())["sid"], self.sid)
        self.assertEqual(self.path.read_bytes(), before)

    def test_as_is_copy_ignores_an_unusable_old_job(self):
        self.own("a")
        with patch.object(server, "saved_destination", return_value=({}, "different folder")):
            preview = server.api_continue_account(self.body)
            self.assertNotIn("error", preview["modes"]["asis"])
            self.assertTrue(server.api_continue_account(self.request())["fork"])

    def test_restricted_owner_or_unknown_login_never_stops_or_copies(self):
        self.own("a", restricted=["ldr"])
        with self.assertRaisesRegex(ValueError, "restricts"):
            server.api_continue_account(self.body)
        (self.b / ".claude.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "no account details"):
            server.api_continue_account(self.body)
        self.stop.assert_not_called()
        self.assertEqual(len(list(self.path.parent.glob("*.jsonl"))), 1)

    def test_no_copy_organization_refuses_only_another_logins_session(self):
        config = json.loads((self.b / ".claude.json").read_text())
        config["cachedFeatureFlags"] = dict(tengu_calm_fern="no_copy")
        (self.b / ".claude.json").write_text(json.dumps(config))
        self.assertFalse(server.api_continue_account(self.body)["copy"])
        self.own("a")
        with self.assertRaisesRegex(ValueError, "doesn't allow copying"):
            server.api_continue_account(self.body)
        self.stop.assert_not_called()

    def test_owner_words_inside_a_conversation_are_not_owner_rows(self):
        text = json.dumps(dict(type="user", uuid="u", sessionId=self.sid, message=dict(
            role="user", content='{"type":"session-owner","accountUuid":"x"}')))
        self.path.write_text(self.path.read_text() + text + "\n")
        self.assertIsNone(profiles.transcript_owner(self.path, self.sid))
        copy = self.path.with_name(str(uuid.uuid4()) + ".jsonl")
        copy.write_text(self.path.read_text())
        profiles.claim_copy(copy, copy.stem, profiles.login_owner(profiles.get("b")))
        self.assertEqual(copy.read_text().split("\n", 1)[1], self.path.read_text())

    def test_failed_claim_leaves_no_copy_to_open(self):
        self.own("a")
        for mode in ("strip", "asis"):
            self.jobs.return_value, self.jobs.side_effect, self.rec = {}, None, None
            request = self.request(mode)
            with patch.object(profiles, "claim_copy", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(ValueError, "disk full"):
                    server.api_continue_account(request)
        self.assertEqual(list(self.path.parent.glob("*.jsonl")), [self.path])
        self.resume.assert_not_called()

    def test_login_changed_while_slimming_never_launches(self):
        request, slim = self.request("strip"), server.slim.slim
        def relogin(*args, **kwargs):
            made = slim(*args, **kwargs)
            config = json.loads((self.b / ".claude.json").read_text())
            config["oauthAccount"]["accountUuid"] = str(uuid.uuid4())
            (self.b / ".claude.json").write_text(json.dumps(config))
            return made
        with patch.object(server.slim, "slim", side_effect=relogin):
            with self.assertRaisesRegex(ValueError, "destination changed"):
                server.api_continue_account(request)
        self.resume.assert_not_called()

    def test_owner_written_by_the_stopped_turn_still_makes_a_copy(self):
        self.body["stop_work"] = True
        request = self.request()
        def stop(*args):
            self.stopped(*args)
            self.own("a")
        self.stop.side_effect = stop
        self.assertTrue(server.api_continue_account(request)["fork"])

    def assert_branch(self, current):
        view = self.store.view(live=[current], candidates=[self.sid])
        self.assertEqual({view.id_of(sid) for sid in view.facts}, {self.sid})
        self.assertEqual(server.SKILLS.branch_heads(view.facts, view.facts, [current],
                                                    links=view.data["links"]), current)
        return view.data["branches"]

    def test_slim_round_trip_keeps_one_branch_and_relations(self):
        self.store.rename({self.sid: "Custom"}, "user")
        self.store.set_kept(self.sid, True)
        self.store.set_parent(self.sid, "lead")
        self.store.set_parent("worker", self.sid)
        source = self.sid
        for account, target in (("a", "b"), ("b", "a")):
            self.jobs.return_value = {}
            self.body.update(sid=source, account=account, target=target)
            result = server.api_continue_account(self.request("strip"))
            fork = result["fork"]
            branches = self.assert_branch(fork)
            self.assertEqual(branches[self.sid], dict(name="Custom", name_by="user", kept=True, parent="lead"))
            self.assertEqual(branches["worker"]["parent"], self.sid)
            self.assertNotIn(fork, branches)
            self.assertEqual(profiles.saved(fork), target)
            actions.rebind_claude.assert_called_with(source, fork, result["job"])
            server.move_keepalive.assert_called_with(source, fork)
            source = fork
        self.assertEqual([x["account"] for x in actions.launched()[source]["account_history"]], ["a", "b"])

    def add_third(self):
        c = self.a.with_name("c")
        c.mkdir()
        (c / "projects").symlink_to(self.a / "projects")
        config = json.loads((self.b / ".claude.json").read_text())
        self.owners["c"] = config["oauthAccount"] = dict(accountUuid=str(uuid.uuid4()), organizationUuid=str(uuid.uuid4()))
        (c / ".claude.json").write_text(json.dumps(config))
        settings = self.store.dir / "settings.json"
        settings.write_text(json.dumps({"claude_profile_b": str(self.b), "claude_profile_c": str(c)}))

    def test_three_accounts_in_every_direction_keep_one_row(self):
        self.add_third()
        self.own("a")
        self.store.rename({self.sid: "Custom"}, "user")
        self.store.set_kept(self.sid, True)
        self.store.set_parent("worker", self.sid)
        source, path = self.sid, ("a", "b", "c", "b", "a", "c", "a")
        for i, (account, target) in enumerate(zip(path, path[1:])):
            with self.subTest(account + target):
                self.jobs.return_value, self.jobs.side_effect = {}, None
                self.body.update(sid=source, account=account, target=target)
                fork = server.api_continue_account(self.request("strip" if i % 2 else "asis"))["fork"]
                self.assertNotIn(fork, (None, source))
                self.assertEqual(self.owner_rows(fork)[1], [dict(type="session-owner", **self.owners[target], via="login",
                                                                 sessionId=fork)])
                self.assertEqual((profiles.saved(source), profiles.saved(fork)), (account, target))
                branches = self.assert_branch(fork)
                self.assertEqual((branches[self.sid]["name"], branches[self.sid]["kept"]), ("Custom", True))
                self.assertEqual(branches["worker"]["parent"], self.sid)
                self.assertEqual([k for k in branches if branches[k].get("forked_from")], [])
                source = fork
        history = actions.launched()[source]["account_history"]
        self.assertEqual("".join(m["account"] for m in history) + history[-1]["target"], "".join(path))

    def test_continue_needs_another_account_that_shares(self):
        self.add_third()
        for target in ("a", "d", None, "codex"):
            with self.subTest(target), self.assertRaisesRegex(ValueError, "before switching accounts"):
                server.continue_context(dict(self.body, target=target))
        c = self.a.with_name("c")
        (c / "projects").unlink()
        (c / "projects").mkdir()
        with self.assertRaisesRegex(ValueError, "Configure Claude C and share"):
            server.continue_context(dict(self.body, target="c"))
        self.assertEqual(server.continue_context(self.body)[0].id, "b")       # B still works beside a separate C

    def test_migrate_legacy_copy_but_leave_task_and_failed_copies_separate(self):
        self.store.set_kept(self.sid, True)
        self.store.rename({self.sid: "Custom"}, "user")
        fork, failed, task = [server.slim.slim(self.path, "strip", 1)[0] for _ in range(3)]
        for sid in (fork, failed, task):
            self.store.mark_fork(sid, self.sid, "Demo")
        self.store.set_parent("worker", fork)
        with actions.edit_json(actions.LAUNCHED, {}) as launches:
            launches[fork] = dict(account_history=[dict(sid=self.sid, title="Demo", mode="strip"),
                                                   dict(sid=fork, mode="asis")])
            launches[task] = dict(account_history=[dict(sid=task, mode="asis")])
        def transcripts():
            return {p: p.read_bytes() for p in self.path.parent.glob("*.jsonl")}
        before = transcripts()
        for _ in range(2):
            view = server.SKILLS.StateStore(self.store.dir, claude_roots=lambda: [self.a]).view()
            self.assertEqual(view.id_of(fork), self.sid)
            self.assertEqual(view.id_of(failed), failed)
            self.assertEqual(view.id_of(task), task)
            branches = view.data["branches"]
            self.assertNotIn(fork, branches)
            self.assertEqual(branches["worker"]["parent"], self.sid)
            self.assertTrue(branches[self.sid]["kept"])
            self.assertEqual(branches[self.sid]["name"], "Custom")
        self.assertEqual(transcripts(), before)

    def test_legacy_round_trip_uses_final_branch_in_both_uuid_orders(self):
        low, high = sorted([str(uuid.uuid4()), str(uuid.uuid4())])
        for middle, last in ((low, high), (high, low)):
            with self.subTest(middle=middle):
                store = server.SKILLS.StateStore(self.store.dir / middle)
                store.dir.mkdir()
                branches = {
                    self.sid: dict(kept=True),
                    middle: dict(forked_from=self.sid, name="Edited on B", parent="lead-b"),
                    last: dict(forked_from=middle, name="Original", parent="lead-a"),
                    "worker": dict(parent=last),
                    "task": dict(forked_from=middle),
                }
                store.path.write_text(json.dumps(dict(version=1, branches=branches, projects={},
                                                      links={}, splits=[low, high])))
                first = dict(sid=self.sid, mode="strip", title="Original")
                second = dict(sid=middle, mode="strip", title="Edited on B")
                (store.dir / "launched.json").write_text(json.dumps({
                    middle: dict(account_history=[first]), last: dict(account_history=[first, second])}))
                facts = {self.sid: {}, middle: dict(parent=self.sid, continuation=True),
                         last: dict(parent=middle, continuation=True)}
                with patch.object(store, "_facts", return_value=facts):
                    view = store.view()
                self.assertEqual(view.id_of(last), self.sid)
                merged = view.data["branches"]
                self.assertNotIn(middle, merged)
                self.assertNotIn(last, merged)
                self.assertEqual(merged["worker"]["parent"], self.sid)
                self.assertEqual(merged["task"]["forked_from"], self.sid)
                self.assertEqual(merged[self.sid]["name"], "Original")
                self.assertEqual(merged[self.sid]["parent"], "lead-a")
                self.assertTrue(merged[self.sid]["kept"])

    def test_verified_copy_replays_link_and_carry_over_after_interruption(self):
        with patch.object(self.store, "link_continuation", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(ValueError, "interrupted"):
                server.api_continue_account(self.request("strip"))
        fork = self.rec["sessionId"]
        self.assertEqual(self.store.view().id_of(fork), fork)
        server.resolve_transfer(fork)
        self.assert_branch(fork)
        self.assertEqual(len(actions.launched()[fork]["account_history"]), 1)
        actions.rebind_claude.assert_called_once_with(self.sid, fork, "same")
        server.move_keepalive.assert_called_once_with(self.sid, fork)

    def test_continue_consent_covers_calibrated_fork_once(self):
        real_scan = server.scan
        def scan(path, *args):
            facts = real_scan(path, *args)
            if Path(path).stem != self.sid:
                return dict(facts, req_sent=123, ctx=426000)
            return facts
        with patch.object(server, "scan", side_effect=scan):
            result = server.api_continue_account(dict(self.request("strip"), cold_quote=dict(ctx=100, cost=0)))
            fork = result["fork"]
            path = server.transcript_of(fork)
            facts = scan(path, 2)
            quote = actions.take_resume_quote(fork)
            pin, _ = server.SKILLS.prices(facts["model"])
            self.assertTrue(server.resume_quote_covers(quote, self.rec, facts, 426000 * pin * 2 / 1e6, 0, path))
            self.assertIsNone(actions.take_resume_quote(fork))

    def test_unanswered_destination_is_never_approved(self):
        self.terminal.view.return_value = (None, True)
        with self.assertRaisesRegex(ValueError, "account question"):
            server.api_continue_account(self.request())
        self.assertIsNone(self.rec)
        self.assertEqual(profiles.saved(self.sid), "a")
        self.assertNotIn(self.sid, actions.launched())
        self.terminal.write.assert_not_called()

    def test_recheck_before_stop(self):
        body = self.request()
        for change in (dict(status="waiting"), dict(status="busy"), dict(kind="interactive"), dict(pid=77)):
            with patch.dict(self.rec, change), self.assertRaises(ValueError):
                server.api_continue_account(body)
        for mock, value in ((self.available, "Not logged in"), (self.queue, [1]), (self.dialog, True),
                            (self.activity, dict(tasks=[1], agents=[], workflows=[]))):
            old = mock.return_value
            mock.return_value = value
            with self.assertRaises(ValueError):
                server.api_continue_account(body)
            mock.return_value = old
        with self.path.open("a") as out:
            print("{}", file=out)
        with self.assertRaisesRegex(ValueError, "changed"):
            server.api_continue_account(body)
        self.stop.assert_not_called()

    def test_stop_it_and_continue_with_work_running(self):
        """Item 7: a running turn, background work, a dialog or unsent messages never block Continue."""
        self.rec["status"] = "busy"
        self.dialog.return_value = True
        self.activity.return_value = dict(tasks=[1], agents=[dict(finished=False)], workflows=[])
        self.queue.return_value = [dict(state="queued")]
        with self.assertRaises(ValueError):
            server.api_continue_account(self.body)         # without stop_work it still waits
        server.continue_context(self.body, menu=True)       # the menu item stays enabled
        body = dict(self.body, stop_work=True)
        preview = server.api_continue_account(body)
        with self.path.open("a") as out:                    # the running turn keeps writing
            print("{}", file=out)
        with patch.object(server.outbox, "carry") as carry:
            result = server.api_continue_account(dict(body, ticket=preview["ticket"], mode="asis"))
        self.assertEqual((result["sid"], result["account"]), (self.sid, "b"))
        self.stop.assert_called_once()
        carry.assert_not_called()                          # same session: its messages stay with it
        self.assertNotEqual(preview["ticket"], server.api_continue_account(dict(self.body, stop_work=True, account="b",
                                                                                 target="a"))["ticket"])

    def test_stop_it_and_continue_carries_unsent_messages_to_a_fork(self):
        self.rec["status"] = "busy"
        self.queue.side_effect = lambda sid: [dict(state="queued")] if sid == self.sid else []
        body = dict(self.body, stop_work=True)
        preview = server.api_continue_account(body)
        with patch.object(server.outbox, "carry") as carry:
            result = server.api_continue_account(dict(body, ticket=preview["ticket"], mode="strip"))
        self.assertNotEqual(result["sid"], self.sid)
        carry.assert_called_once_with(self.sid, result["sid"])

    def test_stop_it_and_continue_keeps_the_terminal_and_holder_checks(self):
        body = dict(self.body, stop_work=True)
        preview = server.api_continue_account(body)
        with patch.dict(self.rec, kind="interactive"), self.assertRaisesRegex(ValueError, "terminal"):
            server.api_continue_account(dict(body, ticket=preview["ticket"], mode="asis"))
        with patch.dict(self.rec, pid=77), self.assertRaises(ValueError):
            server.api_continue_account(dict(body, ticket=preview["ticket"], mode="asis"))
        with self.assertRaisesRegex(ValueError, "changed"):     # a ticket made without stop_work doesn't fit
            server.api_continue_account(dict(body, ticket=server.api_continue_account(self.body)["ticket"], mode="asis"))
        self.stop.assert_not_called()

    def test_no_shared_folder_or_wrong_target(self):
        with self.assertRaises(ValueError):
            server.api_continue_account(dict(self.body, target="a"))
        (self.b / "projects").unlink()
        with self.assertRaisesRegex(ValueError, "share"):
            server.api_continue_account(self.body)
        self.stop.assert_not_called()

    def test_inventory_uses_saved_route_for_two_stopped_jobs(self):
        row = dict(kind="background", id="same", sessionId=self.sid)
        run = Mock(stdout=json.dumps([row]))
        with patch.object(actions, "_jobs", {}), patch.object(actions.subprocess, "run", return_value=run):
            for account in "ba":
                profiles.remember(self.sid, account)
                rows = self.real_jobs(fresh=True)
                self.assertEqual(rows[self.sid]["account"], account)

    def test_existing_job_options_bound_to_quote_and_cwd_verified_after_launch(self):
        saved = self.b / "jobs/same/state.json"
        saved.parent.mkdir(parents=True)
        self.jobs.return_value = {self.sid: dict(id="same", state="stopped")}
        def write(cwd, model, *extra):
            saved.write_text(json.dumps(dict(sessionId=self.sid, cwd=cwd,
                                             respawnFlags=["--model", model, *extra])))
        cwd = self.rec["cwd"]
        model = server.scan(str(self.path), 0)["model"]
        for directory, name, reason in ((cwd, "other", "model"), (cwd + "/other", model, "folder")):
            write(directory, name)
            with self.assertRaisesRegex(ValueError, reason):
                server.api_continue_account(self.request())
        write(cwd, model)
        body = self.request()
        write(cwd, model, "--permission-mode", "plan")
        with self.assertRaisesRegex(ValueError, "changed"):
            server.api_continue_account(body)
        self.stop.assert_not_called()
        def wrong(*args, **kwargs):
            result = self.wake(*args, **kwargs)
            self.rec["cwd"] = "/wrong"
            return result
        self.resume.side_effect = wrong
        with self.assertRaisesRegex(ValueError, "different folder"):
            server.api_continue_account(self.request())
        self.assertIsNone(self.rec)
        self.assertEqual(profiles.saved(self.sid), "a")

    def test_pending_launch_blocks_send_wake_and_poll_until_stopped(self):
        def blocked(*args, **kwargs):
            self.jobs.return_value = {self.sid: dict(id="same", state="starting")}
            raise ValueError("No verified holder")
        self.resume.side_effect = blocked
        with self.assertRaisesRegex(ValueError, "pending"):
            server.api_continue_account(self.request())
        profiles.remember(self.sid, "b")
        self.assertEqual(profiles.saved(self.sid), "a")
        self.assertTrue(profiles.transferring(self.sid))
        for operation in (server.api_send, server.api_resume):
            with self.assertRaisesRegex(ValueError, "pending"):
                operation({"sid": self.sid})
        self.assertIsNone(server._deliver_queued(self.sid))
        self.jobs.return_value[self.sid]["state"] = "stopped"
        # A cached pre-launch terminal job cannot clear an unobserved wake.
        with self.assertRaisesRegex(ValueError, "pending"):
            server.resolve_transfer(self.sid)
        with patch.object(server, "open_session_terminal") as attach, self.assertRaisesRegex(ValueError, "pending"):
            server.api_open_terminal(self.body, 7)
        attach.assert_not_called()
        marker = profiles.transfer_file(self.sid)
        self.rec = dict(sessionId=self.sid, account="b", jobId="same", pid=42,
                        _proc_start=json.loads(marker.read_text())["at"] + 1)
        with self.assertRaisesRegex(ValueError, "pending"):
            server.resolve_transfer(self.sid)
        self.rec = None
        self.kill.side_effect = None
        with self.assertRaisesRegex(ValueError, "pending"):
            server.resolve_transfer(self.sid)
        self.kill.assert_called_with(42, 0)
        self.assertTrue(profiles.transferring(self.sid))
        self.kill.side_effect = ProcessLookupError
        server.resolve_transfer(self.sid)
        self.assertFalse(profiles.transferring(self.sid))
        self.assertEqual(profiles.saved(self.sid), "a")

    def test_failed_stop_does_not_commit_unready_account(self):
        self.terminal.view.return_value = (None, True)
        def stop(profile, job, pid):
            if profile.id == "b":
                raise ValueError("Failed to stop B")
            self.stopped(profile, job, pid)
        self.stop.side_effect = stop
        with self.assertRaisesRegex(ValueError, "pending"):
            server.api_continue_account(self.request())
        self.assertTrue(profiles.transferring(self.sid))
        self.assertEqual(profiles.saved(self.sid), "a")
        self.assertNotIn(self.sid, actions.launched())

    def test_interruption_after_history_write_recovers_verified_owner_once(self):
        remember = profiles.remember
        def interrupted(sid, owner, **kwargs):
            if kwargs.get("commit"):
                raise OSError("interrupted")
            return remember(sid, owner, **kwargs)
        body = self.request()
        with patch.object(profiles, "remember", side_effect=interrupted), self.assertRaisesRegex(ValueError, "interrupted"):
            server.api_continue_account(body)
        self.assertEqual(profiles.saved(self.sid), "a")
        self.rec = dict(self.rec, account="a", pid=59)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            server.resolve_transfer(self.sid)
        self.assertTrue(profiles.transferring(self.sid))
        self.assertEqual(profiles.saved(self.sid), "a")
        self.rec = None
        server.resolve_transfer(self.sid)
        self.assertEqual(profiles.saved(self.sid), "b")
        self.assertEqual(len(actions.launched()[self.sid]["account_history"]), 1)
        self.assertFalse(profiles.transferring(self.sid))

    def test_untrusted_b_confirms_before_stop_and_strip_then_continues_once(self):
        config = self.b / ".claude.json"
        config.write_text(json.dumps(dict(remoteControlAtStartup=False, oauthAccount=self.owners["b"])))
        preview = server.api_continue_account(self.body)
        self.assertEqual(preview["workspace"]["cwd"], self.rec["cwd"])
        self.assertFalse(server.destination_trust(self.rec["cwd"], profiles.get("a")))
        body = dict(self.body, ticket=preview["ticket"], mode="strip")
        with self.assertRaisesRegex(ValueError, "folder trust"):
            server.api_continue_account(body)
        self.stop.assert_not_called()
        self.fork.assert_not_called()
        body.update(trust_ticket=preview["workspace"]["ticket"])
        def approve(cwd, identity, *, account, profile):
            self.assertEqual((account, profile.home), ("b", self.b))
            self.assertEqual(actions.workspace_identity(cwd), identity)
            self.stop.assert_not_called()
            self.assertEqual(list(self.path.parent.glob("*.jsonl")), [self.path])
            config.write_text(json.dumps({"remoteControlAtStartup": False, "oauthAccount": self.owners["b"],
                                          "projects": {cwd: {"hasTrustDialogAccepted": True}}}))
        with patch.object(actions, "trust_workspace", side_effect=approve) as trust:
            result = server.api_continue_account(body)
        trust.assert_called_once()
        self.stop.assert_called_once()
        self.fork.assert_called_once()
        self.resume.assert_called_once()
        self.assertEqual(profiles.saved(result["fork"]), "b")
        self.assertEqual(profiles.saved(self.sid), "a")

    def test_unconfirmed_or_stale_trust_never_stops_source_or_creates_copy(self):
        (self.b / ".claude.json").write_text(json.dumps(dict(remoteControlAtStartup=False, oauthAccount=self.owners["b"])))
        preview = server.api_continue_account(self.body)
        body = dict(self.body, mode="strip", ticket=preview["ticket"])
        with patch.object(actions, "trust_workspace") as trust:
            with self.assertRaisesRegex(ValueError, "folder trust"):
                server.api_continue_account(dict(body, trust_ticket="stale"))
            trust.assert_not_called()
            with self.assertRaisesRegex(ValueError, "verify workspace"):
                server.api_continue_account(dict(body, trust_ticket=preview["workspace"]["ticket"]))
        self.stop.assert_not_called()
        self.fork.assert_not_called()
        self.resume.assert_not_called()

    def test_late_trust_refusal_archives_only_the_new_stopped_fork(self):
        self.resume.side_effect = actions.WorkspaceNotTrusted(self.rec["cwd"], profile=profiles.get("b"))
        with patch.object(server.SKILLS.STORE, "set_state") as state:
            with self.assertRaisesRegex(ValueError, "stopped and archived") as error:
                server.api_continue_account(self.request("strip"))
        fork = self.fork.call_args.args[0]
        self.assertNotEqual(fork, self.sid)
        state.assert_called_once_with("done", key=fork)
        self.assertFalse(profiles.transferring(fork))
        self.assertNotIn("trust", server.workspace_error(error.exception))

    def test_failed_preflight_clears_marker_for_retry(self):
        request = self.request()
        def resume(*args, **kwargs):
            self.assertTrue(profiles.transferring(self.sid))
            with patch.object(actions, "session_folder", return_value="/no/such/folder"):
                return self.real_resume(*args, **kwargs)
        self.resume.side_effect = resume
        with self.assertRaisesRegex(ValueError, "doesn't exist"):
            server.api_continue_account(request)
        self.assertFalse(profiles.transferring(self.sid))
        self.assertEqual(profiles.saved(self.sid), "a")

    def test_unknown_fork_launch_is_not_hidden_while_potentially_active(self):
        self.resume.side_effect = ValueError("unverified launch")
        with patch.object(server.SKILLS.STORE, "set_state") as state:
            with self.assertRaisesRegex(ValueError, "Could not verify that fork"):
                server.api_continue_account(self.request("strip"))
        state.assert_not_called()
        self.assertTrue(profiles.transferring(self.fork.call_args.args[0]))

    def test_refused_composer_stops_and_archives_new_fork_before_cancel(self):
        self.terminal.view.return_value = (None, True)
        with patch.object(server.SKILLS.STORE, "set_state") as state:
            with self.assertRaisesRegex(ValueError, "stopped and archived"):
                server.api_continue_account(self.request("strip"))
        fork = self.fork.call_args.args[0]
        self.assertEqual(self.stop.call_count, 2)
        self.assertIsNone(self.rec)
        self.assertFalse(profiles.transferring(fork))
        state.assert_called_once_with("done", key=fork)
        self.terminal.write.assert_not_called()

    def test_composer_rejection_allows_only_startup_metadata(self):
        def launch(sid, *args, **kwargs):
            result = self.wake(sid, *args, **kwargs)
            with self.path.with_name(sid + ".jsonl").open("a") as out:
                print(json.dumps(dict(type="custom-title", customTitle="Demo")), file=out)
            return result
        self.resume.side_effect = launch
        self.terminal.view.return_value = (None, True)
        with patch.object(server.SKILLS.STORE, "set_state") as state:
            with self.assertRaisesRegex(ValueError, "stopped and archived"):
                server.api_continue_account(self.request("strip"))
        fork = self.fork.call_args.args[0]
        self.assertEqual(profiles.saved(fork), "b")
        state.assert_called_once_with("done", key=fork)

    def test_publication_and_cleanup_share_the_fork_lock(self):
        def locked(fork):
            with actions.session_lock(fork, blocking=False) as acquired:
                self.assertFalse(acquired)
        self.fork.side_effect = lambda fork, *_: locked(fork)
        self.resume.side_effect = actions.WorkspaceNotTrusted(self.rec["cwd"], profile=profiles.get("b"))
        with patch.object(server.SKILLS.STORE, "set_state", side_effect=lambda state, key: locked(key)):
            with self.assertRaisesRegex(ValueError, "stopped and archived"):
                server.api_continue_account(self.request("strip"))

    def test_changed_fork_or_foreign_job_is_never_archived(self):
        for reason in ("changed", "foreign", "starting"):
            def refused(sid, cwd, *args, **kwargs):
                if reason == "changed":
                    with self.path.with_name(sid + ".jsonl").open("a") as out:
                        print("{}", file=out)
                else:
                    self.jobs.return_value = {sid: dict(id="other", state="done" if reason == "foreign" else "starting")}
                raise actions.WorkspaceNotTrusted(cwd, profile=profiles.get("b"))
            self.resume.side_effect = refused
            with self.subTest(reason=reason), patch.object(server.SKILLS.STORE, "set_state") as state:
                with self.assertRaisesRegex(ValueError, "Could not verify that fork"):
                    server.api_continue_account(self.request("strip"))
                state.assert_not_called()
