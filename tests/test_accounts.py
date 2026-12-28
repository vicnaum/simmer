import unittest_sandbox  # noqa: F401 - isolate homes before importing Simmer's modules

import json
import os
from pathlib import Path
import tempfile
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
        accounts.choose(str(self.root / "fresh"))
        self.assertEqual(json.loads((self.root / "fresh" / "settings.json").read_text())["permissions"],
                         {"allow": ["Bash(*)"]})

    def days(self, home):
        return share_claude_work.kept_days(json.loads((home / "settings.json").read_text()))

    def linked_with(self, b):
        """Set b up, and return how long it kept conversations at the moment of each link."""
        seen, link = [], Path.symlink_to

        def watched(path, target, **options):
            if path.parent == b:
                seen.append(self.days(b))
            return link(path, target, **options)
        with patch.object(Path, "symlink_to", watched):
            accounts.choose(str(b))
        self.assertGreaterEqual(len(seen), len(share_claude_work.DIRECTORIES) + 1)
        return seen

    def test_nothing_is_linked_before_the_folder_keeps_the_first_accounts_conversations(self):
        """Seen in a real folder: logged in, no work yet, and a settings.json that Claude had made by itself. It was
        taken for the user's own and linked without cleanupPeriodDays: Claude would have deleted the first account's
        conversations after 30 days."""
        (self.a / "settings.json").write_text(json.dumps({"cleanupPeriodDays": 100500, "model": "opus"}))
        login = {"oauthAccount": {"accountUuid": "u"}, "remoteControlAtStartup": False}
        for name, settings in (("new", None), ("made-by-claude", {"remoteControlAtStartup": False}),
                               ("own", {"model": "haiku"}), ("own-short", {"model": "haiku", "cleanupPeriodDays": 7})):
            with self.subTest(name):
                b = self.root / name
                if settings is not None:
                    (b / "sessions").mkdir(parents=True)
                    (b / "settings.json").write_text(json.dumps(settings))
                    (b / ".claude.json").write_text(json.dumps(login))
                self.assertEqual(set(self.linked_with(b)), {100500})
                kept = json.loads((b / "settings.json").read_text())
                self.assertEqual(kept["cleanupPeriodDays"], 100500)
                self.assertEqual(kept["model"], "haiku" if name.startswith("own") else "opus")
                if settings is not None:
                    self.assertEqual(json.loads((b / ".claude.json").read_text()), login)
                accounts.choose("")

    def test_without_a_setting_of_the_first_account_claudes_30_days_count(self):
        b = self.root / "own"
        b.mkdir()
        (b / "settings.json").write_text(json.dumps({"model": "haiku", "cleanupPeriodDays": 7}))
        self.assertEqual(set(self.linked_with(b)), {30})
        accounts.choose("")
        longer = self.root / "longer"
        longer.mkdir()
        (longer / "settings.json").write_text(json.dumps({"model": "haiku", "cleanupPeriodDays": 365}))
        self.assertEqual(set(self.linked_with(longer)), {365})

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

    def test_a_new_folder_forgets_the_old_plan_value(self):
        accounts.choose(str(self.root / "work"))
        value = self.state / "plan-value-b.json"
        value.write_text('{"ratio": 40, "week": 23, "resets": 1, "ledger_version": 2}')
        accounts.choose(str(self.root / "work"))
        self.assertTrue(value.exists())
        accounts.choose(str(self.root / "other"))
        self.assertFalse(value.exists())
        value.write_text("{}")
        accounts.choose("")
        self.assertFalse(value.exists())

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

    def test_remove_keeps_the_folder(self):
        b = self.root / "work"
        accounts.choose(str(b))
        self.assertEqual(accounts.choose(""), {"folder": None})
        self.assertIsNone(self.saved())
        self.assertTrue(b.is_dir())
        self.assertEqual(len(claude_profiles.configured()), 1)


if __name__ == "__main__":
    unittest.main()
