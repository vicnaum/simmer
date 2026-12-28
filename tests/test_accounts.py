import unittest_sandbox  # noqa: F401 - isolate homes before importing Simmer's modules

import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

import actions
import claude_profiles
import accounts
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
        self.assertEqual(accounts.status(), {"folder": None})
        self.assertEqual(len(claude_profiles.configured()), 1)

    def test_new_folder_shares_conversations_and_turns_remote_control_off(self):
        b = self.root / "work"
        status = accounts.choose(str(b))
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
        status = accounts.choose(str(b))
        self.assertFalse((b / "projects").is_symlink())
        self.assertFalse(status["shared"])
        self.assertFalse(any((self.a / "projects").iterdir()) if (self.a / "projects").exists() else False)

    def test_closed_sessions_of_an_account_with_its_own_folder_are_found(self):
        import server
        sids = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
        shared = accounts.choose(str(self.root / "shared"), "c")
        self.assertTrue(shared["shared"])
        folder = self.root / "own" / "projects" / "p"
        folder.mkdir(parents=True)
        for sid, age in zip((*sids, "x"), (10, 5000, 10)):
            (folder / (sid + ".jsonl")).write_text("{}\n")
            os.utime(folder / (sid + ".jsonl"), (1_000_000 - age,) * 2)
        accounts.choose(str(self.root / "own"))
        self.assertEqual(server.separate_sessions(1_000_000 - 60), {sids[0]})

    def test_refused_folders_leave_the_setting_alone(self):
        for folder in ("relative/path", str(self.a), str(self.a / "inside")):
            with self.subTest(folder=folder), self.assertRaises(ValueError):
                accounts.choose(folder)
            self.assertFalse((self.state / "settings.json").exists() and self.saved())
        self.assertFalse((self.a / "inside").exists())

    def test_existing_settings_are_kept(self):
        b = self.root / "own"
        (b / "projects" / "p").mkdir(parents=True)
        own = {"model": "haiku", "permissions": {"deny": ["Bash(rm *)", "Read(./secret)"]},
               "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "guard"}]}]}}
        (b / "settings.json").write_text(json.dumps(own))
        (self.a / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash(*)"]}, "model": "opus"}))
        status = accounts.choose(str(b))
        self.assertTrue(status["own_settings"])
        for _ in range(2):          # at choosing, and again as the watcher and every start do
            kept = json.loads((b / "settings.json").read_text())
            self.assertEqual({k: kept[k] for k in own}, own)
            self.assertIs(kept["remoteControlAtStartup"], False)
            self.assertEqual(kept["env"], {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"})
            actions.sync_settings()
        # A folder without settings of its own follows the first account's.
        accounts.choose(str(self.root / "fresh"), "c")
        self.assertEqual(json.loads((self.root / "fresh" / "settings.json").read_text())["permissions"],
                         {"allow": ["Bash(*)"]})

    def days(self, home):
        return share_claude_work.kept_days(json.loads((home / "settings.json").read_text()))

    def linked_with(self, b, letter="b"):
        """Set b up, and return how long it kept conversations at the moment of each link."""
        seen, link = [], Path.symlink_to

        def watched(path, target, **options):
            if path.parent == b:
                seen.append(self.days(b))
            return link(path, target, **options)
        with patch.object(Path, "symlink_to", watched):
            accounts.choose(str(b), letter)
        self.assertGreaterEqual(len(seen), len(share_claude_work.DIRECTORIES) + 1)
        return seen

    def test_nothing_is_linked_before_the_folder_keeps_the_first_accounts_conversations(self):
        """Seen in a real folder: logged in, no work yet, and a settings.json that Claude had made by itself. It was
        taken for the user's own and linked without cleanupPeriodDays: Claude would have deleted the first account's
        conversations after 30 days."""
        (self.a / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 100500, "model": "opus"}))
        login = {"oauthAccount": {"accountUuid": "u"}, "remoteControlAtStartup": False}
        for letter, name, settings in (("b", "new", None), ("c", "made-by-claude", {"remoteControlAtStartup": False}),
                               ("d", "own", {"model": "haiku"}), ("e", "own-short", {"model": "haiku", "cleanupPeriodDays": 7})):
            with self.subTest(name):
                b = self.root / name
                if settings is not None:
                    (b / "sessions").mkdir(parents=True)
                    (b / "settings.json").write_text(json.dumps(settings))
                    (b / ".claude.json").write_text(json.dumps(login))
                self.assertEqual(set(self.linked_with(b, letter)), {100500})
                kept = json.loads((b / "settings.json").read_text())
                self.assertEqual(kept["cleanupPeriodDays"], 100500)
                self.assertEqual(kept["model"], "haiku" if name.startswith("own") else "opus")
                if settings is not None:
                    self.assertEqual(json.loads((b / ".claude.json").read_text()), login)

    def test_without_a_setting_of_the_first_account_claudes_30_days_count(self):
        b = self.root / "own"
        b.mkdir()
        (b / "settings.json").write_text(json.dumps({"model": "haiku", "cleanupPeriodDays": 7}))
        self.assertEqual(set(self.linked_with(b)), {30})
        longer = self.root / "longer"
        longer.mkdir()
        (longer / "settings.json").write_text(json.dumps({"model": "haiku", "cleanupPeriodDays": 365}))
        self.assertEqual(set(self.linked_with(longer, "c")), {365})

    def test_unreadable_settings_leave_the_folder_unlinked(self):
        for broken in (self.a, self.root / "work"):
            with self.subTest(broken.name):
                (self.root / "work").mkdir(exist_ok=True)
                (broken / "settings.json").write_text('{"cleanup')
                with self.assertRaises(ValueError):
                    accounts.choose(str(self.root / "work"))
                self.assertFalse(any(p.is_symlink() for p in (self.root / "work").iterdir()))
                (broken / "settings.json").unlink()

    def test_a_folder_linked_by_an_earlier_version_is_repaired(self):
        b = self.root / "work"
        accounts.choose(str(b))
        (self.a / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 100500}))
        for mirrored in (True, False):          # both as 0.4.0 and 0.5.0 could leave them
            with self.subTest(mirrored=mirrored):
                (self.state / "settings.json").write_text(json.dumps(
                    {"claude_profile_b": str(b), "claude_profile_b_mirror": mirrored}))
                (b / "settings.json").write_text('{"remoteControlAtStartup": false}')
                stamp = actions.sync_settings()       # as at every start
                self.assertEqual(self.days(b), 100500)
                (b / "settings.json").write_text(json.dumps(
                    {**json.loads((b / "settings.json").read_text()), "cleanupPeriodDays": 7}))
                actions.sync_settings(stamp)          # and as the watcher does
                self.assertEqual(self.days(b), 100500)

    def test_a_folder_that_shares_nothing_keeps_its_own_time(self):
        b = self.root / "own"
        (b / "projects" / "p").mkdir(parents=True)
        (b / "settings.json").write_text(json.dumps({"model": "haiku", "cleanupPeriodDays": 7}))
        (self.a / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 100500}))
        accounts.choose(str(b))
        self.assertEqual(self.days(b), 7)

    def test_a_folder_that_followed_the_first_account_follows_it_again(self):
        (self.a / "settings.json").write_text('{"model": "opus"}')
        b = self.root / "work"
        accounts.choose(str(b))
        accounts.choose("")
        self.assertFalse(accounts.choose(str(b))["own_settings"])

    def test_only_a_running_session_holds_up_remote_control(self):
        b = self.root / "own"
        (b / "projects").mkdir(parents=True)
        (b / "sessions").mkdir()
        (b / "sessions" / "1.json").write_text(json.dumps({"pid": 999999, "sessionId": "x"}))
        accounts.choose(str(b))
        self.assertIs(json.loads((b / ".claude.json").read_text())["remoteControlAtStartup"], False)
        (b / ".claude.json").write_text("{}")
        (b / "sessions" / "2.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "y"}))
        status = accounts.status(retry=True)
        self.assertIn("Close them, then Check again", status["problem"])
        self.assertEqual(json.loads((b / ".claude.json").read_text()), {})
        (b / "sessions" / "2.json").unlink()
        accounts.status(retry=True)
        self.assertIs(json.loads((b / ".claude.json").read_text())["remoteControlAtStartup"], False)
        # Off already: an open session holds nothing up.
        (b / "sessions" / "2.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "y"}))
        self.assertNotIn("Remote Control", accounts.status(retry=True)["problem"] or "")

    def test_a_letter_stays_with_its_folder(self):
        """The owner records name only the letter: given to another folder, its old sessions got the wrong login."""
        work, other = self.root / "work", self.root / "other"
        accounts.choose(str(work))
        value = self.state / "plan-value-b.json"
        value.write_text('{"ratio": 40, "week": 23, "resets": 1, "ledger_version": 2}')
        accounts.choose(str(work))
        self.assertTrue(value.exists())
        with self.assertRaisesRegex(ValueError, "as another one"):
            accounts.choose(str(other))
        self.assertEqual((self.saved(), other.exists()), (str(work), False))
        accounts.choose("")
        self.assertFalse(value.exists())
        with self.assertRaisesRegex(ValueError, "as another one"):
            accounts.choose(str(other))
        self.assertEqual([accounts.proposal(), accounts.proposal(str(other)), accounts.proposal(str(work))], ["c", "c", "b"])
        accounts.choose(str(work), accounts.proposal(str(work)))
        self.assertEqual(self.saved(), str(work))
        self.assertNotIn("claude_profiles_former", json.loads((self.state / "settings.json").read_text()))

    def test_several_accounts_side_by_side(self):
        """B, C and D each get their own files, letters and settings; one that goes doesn't touch the others."""
        (self.a / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 400, "model": "opus"}))
        (self.a / "CLAUDE.md").write_text("rules")
        (self.a / ".claude.json").write_text(json.dumps(
            {"mcpServers": {"episodic-memory": {"command": "search"}, "other": {"command": "x"}}}))
        homes = {letter: self.root / ("home-" + letter) for letter in "bcd"}
        for letter, home in homes.items():
            self.assertTrue(accounts.choose(str(home), letter)["shared"])
        self.assertEqual([p.id for p in claude_profiles.configured()], ["a", "b", "c", "d"])
        for letter, home in homes.items():
            config = json.loads((home / ".claude.json").read_text())
            self.assertIs(config["remoteControlAtStartup"], False)
            self.assertEqual(config["mcpServers"], {"episodic-memory": {"command": "search"}})
            self.assertEqual((home / "CLAUDE.md").resolve(), (self.a / "CLAUDE.md").resolve())
            hooks = json.loads((self.state / f"hooks-settings-{letter}.json").read_text())
            self.assertTrue(hooks["statusLine"]["command"].endswith("status_line.py " + letter))
        # A change of the first account's settings, also one that takes a key away, reaches all of them.
        (self.a / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 500}))
        actions.sync_settings()
        for home in homes.values():
            settings = json.loads((home / "settings.json").read_text())
            self.assertEqual((settings["cleanupPeriodDays"], "model" in settings), (500, False))
        # One broken account doesn't hold up the others' settings.
        (homes["b"] / "settings.json").write_text("{")
        (self.a / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 600}))
        with self.assertRaisesRegex(ValueError, "^Claude B: "):
            actions.sync_settings()
        self.assertEqual(self.days(homes["d"]), 600)
        accounts.choose("", "c")
        self.assertEqual([p.id for p in claude_profiles.configured()], ["a", "b", "d"])
        with self.assertRaisesRegex(ValueError, "another account uses"):
            accounts.choose(str(homes["d"]), "c")

    def test_a_folder_with_a_login_and_empty_folders_shares(self):
        c = self.root / "c"
        (c / "projects").mkdir(parents=True)
        (c / "history.jsonl").touch()
        (c / ".claude.json").write_text('{"oauthAccount": {"accountUuid": "u"}}')
        self.assertTrue(accounts.choose(str(c), "c")["shared"])
        self.assertEqual(json.loads((c / ".claude.json").read_text()),
                         {"oauthAccount": {"accountUuid": "u"}, "remoteControlAtStartup": False})

    def test_an_account_that_already_worked_by_itself_moves_its_work_over(self):
        """C ran sessions in a folder of its own, with a copy of the first account's settings, before Simmer knew it."""
        sid = "33333333-3333-4333-8333-333333333333"
        (self.a / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 400, "model": "opus"}))
        memory = self.a / "projects" / "p" / "memory"
        memory.mkdir(parents=True)
        (memory / "MEMORY.md").write_text("- [Tea](tea.md)")
        (memory / "tea.md").write_text("green")
        (memory / "same.md").write_text("same")
        c = self.root / "c"
        own = c / "projects" / "p" / "memory"
        own.mkdir(parents=True)
        (own / "MEMORY.md").write_text("- [Tea](tea.md)\n- [Tea of C](tea.md) new\n- [Cake](cake.md)\n")
        (own / "tea.md").write_text("black")
        (own / "cake.md").write_text("cake")
        (own / "same.md").write_text("same")
        (c / "projects" / "p" / (sid + ".jsonl")).write_text("{}\n")
        (c / "history.jsonl").write_text(json.dumps({"sessionId": sid, "display": "hello"}) + "\n")
        (c / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 400, "model": "opus"}))
        for name in share_claude_work.DIRECTORIES:
            (self.a / name).mkdir(exist_ok=True)
        (self.a / "history.jsonl").touch()

        status = accounts.choose(str(c), "c", follow=True)
        self.assertEqual((status["shared"], status["own_settings"]), (False, False))
        self.assertEqual(claude_profiles.for_session(sid).id, "c")
        (c / "sessions").mkdir()
        (c / "sessions" / "1.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Stop"):
            share_claude_work.apply(self.a, c, self.state, (), "c")
        (c / "sessions" / "1.json").unlink()
        settings = json.loads((c / "settings.json").read_text())
        (c / "settings.json").write_text(json.dumps({**settings, "cleanupPeriodDays": 30}))
        with self.assertRaisesRegex(ValueError, "cleanupPeriodDays"):
            share_claude_work.apply(self.a, c, self.state, (), "c")
        (c / "settings.json").write_text(json.dumps(settings))

        share_claude_work.apply(self.a, c, self.state, (), "c")
        self.assertTrue(accounts.status("c")["shared"])
        self.assertTrue((self.a / "projects" / "p" / (sid + ".jsonl")).is_file())
        self.assertEqual((self.state / "claude-accounts-more" / sid).read_text(), "c")
        self.assertEqual(claude_profiles.for_session(sid).id, "c")
        self.assertIn(sid, (self.a / "history.jsonl").read_text())
        self.assertEqual((memory / "MEMORY.md").read_text(),
                         "- [Tea](tea.md)\n- [Tea](tea-claude-c.md)\n- [Tea of C](tea-claude-c.md) new\n- [Cake](cake.md)\n")
        self.assertEqual([(memory / n).read_text() for n in ("tea.md", "tea-claude-c.md", "cake.md")],
                         ["green", "black", "cake"])
        self.assertEqual((c / "pre-link-backup/projects/p/memory/tea.md").read_text(), "black")

    def answer(self, **login):
        """What `claude auth status` prints from now on."""
        actions.subprocess.run.return_value = Mock(returncode=0, stdout=json.dumps(
            {"loggedIn": True, "authMethod": "claude.ai", "planTier": "max_5x", "email": "b@example.invalid", **login}))

    def log_in(self, home, uuid):
        path = home / ".claude.json"
        config = json.loads(path.read_text()) if path.exists() else {}
        path.write_text(json.dumps({**config, "oauthAccount": {"accountUuid": uuid, "organizationUuid": "org"}}))

    def test_the_settings_page_shows_every_account(self):
        self.log_in(self.a, "one")
        accounts.choose(str(self.root / "work"))
        page = accounts.overview()
        self.assertEqual([(c["account"], c["logged_in"]) for c in page["accounts"]], [("a", False), ("b", False)])
        self.assertEqual(page["next"], {"account": "c", "folder": "~/.claude-c"})
        self.log_in(self.root / "work", "two")
        self.answer(loginExpiresAt="2020-01-01T00:00:00.000Z")
        first, second = accounts.overview()["accounts"]
        self.assertEqual((second["email"], second["plan"], second["price"], second["expired"], second["problem"]),
                         ("b@example.invalid", {"name": "Max", "price": 100}, None, True, None))
        self.assertIsNone(first["same_as"])

    def test_the_same_login_twice_is_said_and_not_used(self):
        b, c = self.root / "b", self.root / "c"
        accounts.choose(str(b))
        accounts.choose(str(c), "c")
        for home, uuid in ((self.a, "one"), (b, "two"), (c, "two")):
            self.log_in(home, uuid)
        self.answer()
        cards = {card["account"]: card for card in accounts.overview()["accounts"]}
        self.assertEqual([cards[k]["same_as"] for k in "abc"], [None, None, "b"])
        self.assertIn("same login as Claude B", cards["c"]["problem"])
        self.assertIsNone(cards["b"]["problem"])
        with self.assertRaisesRegex(ValueError, "same login as Claude B"):
            actions.new_session(str(self.root), account="c")

    def test_login_opens_the_terminal_with_the_accounts_own_folder(self):
        import server
        b = self.root / "my work"
        accounts.choose(str(b))
        with patch.object(server, "open_terminal") as terminal, patch.object(server.shutil, "which", return_value="/bin/claude"), \
                patch.dict(os.environ, {"ANTHROPIC_API_KEY": "secret", "CLAUDE_CONFIG_DIR": "/elsewhere"}):
            server.api_accounts({"action": "login", "account": "b"})
            command = terminal.call_args.args[0]
            server.api_accounts({"action": "login", "account": "a"})
        self.assertIn(f"'CLAUDE_CONFIG_DIR={b}' /bin/claude auth login", command)
        self.assertIn("-u ANTHROPIC_API_KEY", command)
        self.assertNotIn("secret", command)
        self.assertNotIn("ANTHROPIC", terminal.call_args.args[0])       # the first account keeps its own way in
        for account in ("c", None, "a b"):
            with self.assertRaises(ValueError):
                server.api_accounts({"action": "login", "account": account})

    def test_another_login_starts_its_plan_value_over_but_the_same_one_does_not(self):
        import server
        b = self.root / "work"
        accounts.choose(str(b))
        self.log_in(b, "two")
        self.answer()
        value = Mock()
        with patch.object(server, "open_terminal"), patch.object(server.shutil, "which", return_value="/bin/claude"), \
                patch.object(server, "plan_value_of", return_value=value):
            server.api_accounts({"action": "login", "account": "b"})
            for _ in range(2):              # the page asks while the login is still running
                server.api_accounts({"action": "status", "account": "b"})
            value.forget.assert_not_called()
            self.log_in(b, "three")
            for _ in range(2):
                server.api_accounts({"action": "status", "account": "b"})
            value.forget.assert_called_once_with()

    def test_usage_without_a_session(self):
        import server
        b = self.root / "work"
        accounts.choose(str(b))
        self.log_in(b, "two")
        soon = int(time.time()) + 3600
        # A real answer of 2.1.356, but for the times.
        events = [{"type": "system"}, {"type": "rate_limit_event", "rate_limit_info": {
            "status": "allowed", "resetsAt": soon, "rateLimitType": "five_hour", "overageStatus": "rejected",
            "isUsingOverage": False, "unifiedWindows": {
                "five_hour": {"utilization": 0.04, "resetsAt": soon, "status": "allowed"},
                "seven_day": {"utilization": 0.7, "resetsAt": soon + 2400, "status": "allowed"}},
            "usageScopes": {"others": {"264d05e766ec": {"utilization": 0, "resets_at": soon + 2400, "at_limit": False}}}}}]

        def claude(command, **options):
            if command[1] == "auth":
                return Mock(returncode=0, stdout='{"loggedIn": true}')
            self.assertEqual(options["env"]["CLAUDE_CONFIG_DIR"], str(b))
            return Mock(returncode=0, stdout="\n".join(map(json.dumps, events)))
        with patch.object(actions.subprocess, "run", side_effect=claude), \
                patch.object(server, "STATUS_DIR", str(self.state / "status")):
            accounts.read_usage(claude_profiles.get("b"))
            usage = server.claude_usage(server.status_snapshots(refresh=True), time.time(), "b")
            self.assertEqual((usage["five_hour"], usage["week"]), (4, 70))
            self.assertEqual((usage["five_resets"], usage["resets"]), (soon, soon + 2400))
            self.assertIsNone(server.claude_usage(server.status_snapshots(), time.time(), "a"))
            events[1]["rate_limit_info"]["unifiedWindows"]["seven_day"]["utilization"] = 1.0
            accounts.read_usage(claude_profiles.get("b"))
            usage = server.claude_usage(server.status_snapshots(refresh=True), time.time(), "b")
            self.assertEqual(usage["week"], 100)
            events[1:] = []
            with self.assertRaisesRegex(ValueError, "no usage"):
                accounts.read_usage(claude_profiles.get("b"))
            # The login is valid, but Claude refuses to answer (HTTP 403, seen when a payment had failed).
            answer = events[1:]
            events[1:] = [{"type": "result", "is_error": True, "result": "Claude Code can't use your Claude "
                           "subscription, usually because your plan has ended or a payment is past due"}]
            self.assertIn("payment is past due", accounts.recheck("b")["problem"])
            card = accounts.card(claude_profiles.get("b"))
            self.assertTrue(card["logged_in"])
            self.assertIn("payment is past due", card["problem"])       # also when the page is opened again
            events[1:] = [{"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
                "seven_day": {"utilization": 0.1, "resetsAt": soon}}}}, *answer]
            self.assertIsNone(accounts.recheck("b")["problem"])
            self.assertIsNone(accounts.card(claude_profiles.get("b"))["problem"])

    def test_remove_keeps_the_folder(self):
        b = self.root / "work"
        accounts.choose(str(b))
        self.assertEqual(accounts.choose(""), {"folder": None})
        self.assertIsNone(self.saved())
        self.assertTrue(b.is_dir())
        self.assertEqual(len(claude_profiles.configured()), 1)


if __name__ == "__main__":
    unittest.main()
