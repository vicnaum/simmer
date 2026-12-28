"""Live tests for disposable Claude Code Haiku jobs.

Discovery clears inherited job selectors. For manual integration runs, create
jobs inside the sandbox and set these variables after importing unittest_sandbox
and before importing test_driver.

Set SESS_FIX7_TEST_JOB to a newly created job named sess-fix7-test-*, and
SESS_FIX7_BUSY_JOB to a second one named sess-fix7-busy-* that uses Bash to
run 'sleep 20' on its first prompt (BUSY TEST SEED). Set SESS_FIX7_TEST_IMAGE
to the path of a PNG file decoded from the PNG fixture below. Stop and
remove both jobs after testing.
"""
import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import base64
from concurrent.futures import Future, ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import warnings
from contextlib import nullcontext

import driver
import outbox
import server


FIXTURE = Path(__file__).parent / "fixtures/long-prompt.txt"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR4nGNgAAIAAAUAAen63NgAAAAASUVORK5CYII="


class DriverReadinessTests(unittest.TestCase):
    def test_wait_ready_survives_a_transient_composer_during_repaint(self):
        composer = driver.Composer(("",), (2, 0), False)
        states = iter(((composer, False), (None, False), (composer, False), (composer, False)))
        terminal = object.__new__(driver.Attached)
        terminal.closed = False
        terminal.current = (None, False)

        def pump(_secs, until=None):
            terminal.current = next(states)
            return bool(until and until())

        terminal.pump = pump
        terminal.view = lambda: terminal.current
        terminal.unfold = lambda: False

        self.assertTrue(terminal.wait_ready())

    @unittest.skipUnless(driver.pyte, "needs pyte")
    def test_a_scrolled_box_makes_the_window_taller_once(self):
        terminal = object.__new__(driver.Attached)
        terminal.closed, terminal.fd = False, 0
        terminal.process = SimpleNamespace(send_signal=lambda _sig: None)
        terminal.screen = driver.TerminalScreen(80, 24)
        stream = driver.pyte.Stream(terminal.screen)
        stream.feed("\u2500\u2500\u2500 \u2191 232 more " + "\u2500" * 40 + "\r\n  last line")
        self.assertIsNone(terminal.view()[0])
        with patch.object(driver.fcntl, "ioctl") as ioctl:
            self.assertTrue(terminal.unfold())
            ioctl.assert_called_once()
        self.assertGreaterEqual(terminal.screen.lines, 24 + 232)
        terminal.screen.reset()
        self.assertFalse(terminal.unfold())

    def test_a_message_claude_shortened_is_still_recognised(self):
        lines = [f"line {i} of a long message" for i in range(60)]
        text = "\n".join(lines)
        shown = [*lines[:10], "line[...Truncated text #2 +40 lines...]" + lines[49], *lines[50:]]
        box = driver.Composer(tuple(shown), (2, len(shown) - 1), False)
        self.assertTrue(driver._shortened(box, text))
        self.assertTrue(driver._is_ours(box, [text]))
        self.assertFalse(driver._shortened(box, text + " and more"))
        self.assertFalse(driver._shortened(driver.Composer(("short",), (7, 0), False), text))

    def test_paste_pieces_stay_small_and_separate(self):
        text = "\n".join(["a line", ""] * 100) + "\n" + "x" * 1300
        pieces = list(driver._paste_chunks(text))
        self.assertEqual("".join(pieces), text)
        self.assertTrue(all(len(p) <= 512 and p.count("\n") <= 1 for p in pieces))
        terminal, written = object.__new__(driver.Attached), []
        terminal.write = written.append
        terminal.paste("one\n", "two")
        self.assertEqual(written, [b"\x1b[200~one\n\x1b[201~\x1b[200~two\x1b[201~"])


class SendRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outbox_patch = patch.object(outbox, "OUTBOX", os.path.join(self.temp.name, "outbox.json"))
        self.outbox_patch.start()

    def tearDown(self):
        self.outbox_patch.stop()
        self.temp.cleanup()

    @staticmethod
    def unavailable():
        return driver.DriverError("the session terminal is not ready yet", retryable=True)

    def test_direct_send_becomes_queued_when_attach_is_unavailable(self):
        sid = "test-direct"
        body = {"sid": sid, "text": "keep this", "client_id": "a" * 32}
        rec = {"kind": "bg", "jobId": "test-job", "status": "idle", "_proc_start": 1}
        facts = {"fresh": True, "req_sent": time.time(), "ctx": 1, "model": "haiku"}
        api = SimpleNamespace(prices=lambda _model: (0, 0))
        with patch.object(server.skills_api, "require", return_value=api), \
                patch.object(server.driver, "registry_record", return_value=rec), \
                patch.object(server, "transcript_of", return_value=None), \
                patch.object(server, "scan", return_value=facts), \
                patch.object(server, "send_and_verify", side_effect=self.unavailable()):
            status, result = server.api_send(body)

        self.assertEqual(status, 200)
        self.assertTrue(result["queued"])
        self.assertEqual(outbox.find(sid, body["client_id"])["state"], "queued")

    def test_outbox_loop_requeues_when_attach_is_unavailable(self):
        sid = "test-loop"
        item = outbox.add(sid, "keep queued")
        rec = {"kind": "bg", "jobId": "test-job", "status": "idle"}
        with patch.object(server, "SKILLS", SimpleNamespace()), \
                patch.object(server.driver, "registry_record", return_value=rec), \
                patch.object(server, "at_prompt", return_value=True), \
                patch.object(server, "deliver", side_effect=self.unavailable()):
            server._deliver_queued(sid)

        self.assertEqual(outbox.find(sid, item["id"])["state"], "queued")

    def test_a_turn_that_starts_just_before_the_send_leaves_the_message_queued(self):
        sid = "test-race"
        item = outbox.add(sid, "wait for the next turn")
        rec = {"kind": "bg", "jobId": "test-job", "status": "busy"}       # agent mail came first
        box = SimpleNamespace(view=lambda: (SimpleNamespace(), None))

        def deliver(sid, items, *, allow_busy):
            driver._check_composer(box, sid, "test-job", allow_busy)

        with patch.object(server, "SKILLS", SimpleNamespace()), \
                patch.object(server.driver, "registry_record", return_value={**rec, "status": "idle"}), \
                patch.object(server.driver, "_check_not_waiting", return_value=rec), \
                patch.object(server.driver, "_leave_plan_sidebar"), \
                patch.object(server, "at_prompt", return_value=True), \
                patch.object(server, "deliver", side_effect=deliver):
            server._deliver_queued(sid)

        self.assertEqual(outbox.find(sid, item["id"])["state"], "queued")
        self.assertIsNone(outbox.find(sid, item["id"])["error"])

    def test_a_busy_session_with_text_left_in_the_box_is_not_retried(self):
        self.assertTrue(server.retryable_delivery(driver.DriverError("the session is busy", retryable=True)))
        self.assertFalse(server.retryable_delivery(driver.DriverError("the session is busy", typed=True, retryable=True)))

    def test_send_now_requeues_when_attach_is_unavailable(self):
        sid = "test-now"
        item = outbox.add(sid, "keep after send now")
        rec = {"kind": "bg", "jobId": "test-job", "status": "busy"}
        with patch.object(server, "session_dialog", return_value=False), \
                patch.object(server.driver, "registry_record", return_value=rec), \
                patch.object(server, "deliver", side_effect=self.unavailable()):
            result = server.api_outbox({"sid": sid, "id": item["id"]}, action="now")

        self.assertTrue(result["ok"])
        self.assertEqual(result["item"]["state"], "queued")


FAKE_CLAUDE = r'''#!@PYTHON@
import json, os, sys, tty
tty.setraw(0)
cwd, chosen = os.getcwd(), 0
def draw():
    rows = ["Accessing workspace:", " " + cwd, "Quick safety check: Is this a project you trust?",
            ("\u276f " if chosen == 0 else "  ") + "No, exit", ("\u276f " if chosen else "  ") + "Yes, I trust this folder",
            "enter to confirm \u00b7 esc to cancel"]
    os.write(1, ("\x1b[2J\x1b[H" + "\r\n".join(rows)).encode())
draw()
while True:
    key = os.read(0, 16)
    if key == b"\x1b[B":
        chosen = 1
        draw()
    elif key == b"\r":
        with open(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], ".claude.json"), "w") as f:
            json.dump({"projects": {cwd: {"hasTrustDialogAccepted": bool(chosen)}}}, f)
    elif b"\x03" in key:
        sys.exit()
'''


class TrustFolderTests(unittest.TestCase):
    def test_whole_trust_question_in_a_real_terminal(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for name in ("bin", "config", "project"):
            (root / name).mkdir()
        fake = root / "bin/claude"
        fake.write_text(FAKE_CLAUDE.replace("@PYTHON@", sys.executable))
        fake.chmod(0o755)
        seen = []
        real = driver._is_trust_footer

        def footer(row):
            seen.append(set(driver.HELPERS))
            return real(row)

        with (patch.dict(os.environ, {"PATH": f"{root}/bin:/usr/bin:/bin", "CLAUDE_CONFIG_DIR": str(root / "config")}),
              patch.object(driver, "_is_trust_footer", side_effect=footer)):
            self.assertTrue(driver.trust_workspace(str(root / "project")))
            self.assertFalse(driver.trust_workspace(str(root / "project")))     # already trusted
        self.assertTrue(all(len(pids) == 1 for pids in seen))       # hidden from the list while it runs
        self.assertEqual(driver.HELPERS, set())

    def test_a_trusted_parent_folder_needs_no_dialog(self):
        # Claude inherits trust from a trusted parent and shows no dialog for a new subfolder, so waiting for one
        # timed out (new session in ~/github/laws while ~/github was trusted).
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (root / "config").mkdir()
        (root / "repos/laws").mkdir(parents=True)
        (root / "config/.claude.json").write_text(json.dumps(
            {"projects": {str(root / "repos"): {"hasTrustDialogAccepted": True},
                          str(root / "repos/laws"): {"hasTrustDialogAccepted": False}}}))
        with (patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(root / "config")}),
              patch.object(driver, "_Terminal", side_effect=AssertionError("no trust dialog expected"))):
            self.assertFalse(driver.trust_workspace(str(root / "repos/laws")))
            self.assertFalse(driver._workspace_trusted(str(root / "elsewhere")))


class PicturesOnlyTests(unittest.TestCase):
    def test_large_photos_that_claude_shrank_are_recognised_by_their_file_names(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        photos = [root / f"IMG_{n}.jpeg" for n in (1, 2)]
        for photo in photos:
            photo.write_bytes(b"original photo data " + photo.name.encode())
        log = root / "t.jsonl"
        records = [
            {"type": "user", "promptSource": "typed", "origin": {"kind": "human"}, "message": {"role": "user", "content": [
                {"type": "text", "text": "[Image #1] [Image #2]"},
                {"type": "image", "source": {"type": "base64", "data": "c2hydW5r"}},
                {"type": "image", "source": {"type": "base64", "data": "c2hydW5r"}}]}},
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": [
                {"type": "text", "text": f"[Image: source: {photos[0]}]"}, {"type": "text", "text": f"[Image: source: {photos[1]}]"}]}},
        ]
        log.write_text("".join(json.dumps(r) + "\n" for r in records))
        self.assertEqual(driver.delivered(str(log), None, "", [str(p) for p in photos], timeout=0.2), "delivered")
        self.assertEqual(driver.delivered(str(log), None, "", [str(p) for p in reversed(photos)], timeout=0.2), "")
        self.assertEqual(driver.delivered(str(log), None, "", [str(photos[0])], timeout=0.2), "")


class ScreenQuestionTests(unittest.TestCase):
    rule = "─" * 60

    def test_numbered_options_with_text_above(self):
        rows = ["  earlier output", self.rule, " Bash command", "   rm build/old", "", " Do you want to proceed?",
                " ❯ 1. Yes", "   2. Yes, allow reading from /a and /b", "      from this project", "   3. No", "",
                " tab to amend · ctrl+x r to report unwanted prompt · esc to cancel"]
        q = driver.screen_question(rows)
        self.assertEqual(q["question"], "Do you want to proceed?")
        self.assertEqual(q["options"], ["1. Yes", "2. Yes, allow reading from /a and /b from this project", "3. No"])
        self.assertEqual(q["selected"], 0)
        self.assertIn("rm build/old", q["text"])
        self.assertNotIn("earlier output", q["text"])

    def test_plain_options_and_selection_further_down(self):
        rows = [self.rule, " Tool use", "   slug: \"4ed5\"", " Do you want to proceed?", "   No", " ❯ Yes",
                " enter to confirm · esc to cancel"]
        q = driver.screen_question(rows)
        self.assertEqual((q["options"], q["selected"]), (["No", "Yes"], 1))
        moved = driver.screen_question(rows[:4] + [" ❯ No", "   Yes"] + rows[6:])
        self.assertEqual(moved["fingerprint"], q["fingerprint"])        # the selection isn't part of the question
        other = driver.screen_question(rows[:2] + ["   slug: \"9999\""] + rows[3:])
        self.assertNotEqual(other["fingerprint"], q["fingerprint"])

    def test_an_indented_question_is_not_an_option(self):
        rows = [self.rule, "  Delete this artifact?", "   ❯ No", "     Yes", "  enter to confirm · esc to cancel"]
        q = driver.screen_question(rows)
        self.assertEqual((q["question"], q["options"], q["selected"]), ("Delete this artifact?", ["No", "Yes"], 0))

    def test_the_last_option_can_wrap(self):
        rows = [self.rule, " Do you want to proceed?", " ❯ 1. Yes", "   2. No, and tell Claude what to do",
                "      differently next time", " esc to cancel"]
        q = driver.screen_question(rows)
        self.assertEqual(q["options"], ["1. Yes", "2. No, and tell Claude what to do differently next time"])

    def test_nothing_without_a_question(self):
        self.assertIsNone(driver.screen_question(["❯ ", "some text", "esc to interrupt"]))
        self.assertIsNone(driver.screen_question([" Pick one", "   a", "   b", " esc to cancel"]))  # nothing highlighted


class FooterAgentTests(unittest.TestCase):
    def test_agent_rows_with_their_running_time(self):
        rows = ["  ⏵⏵ auto mode on · ← 7 agents · ↓ to manage", "  ⏺ main",
                "❯ ◯ general-purpose  Waiting for drive listing to finish      10m 47s · ↓ 76.3k tokens",
                "  ◯ Explore  Reading the docs                                1h 2m 5s · ↓ 1.2k tokens"]
        self.assertEqual(driver.footer_agents(rows), [("general-purpose", 647, True), ("Explore", 3725, False)])
        self.assertEqual(driver.footer_agents(["❯ ⏺ main", "some text 5s"]), [])
        stopped = "  ◯ general-purpose  Waiting 10 minutes via sleep        stopped · 1m 34s · ↓ 36.7k tokens"
        self.assertEqual(driver.footer_agents([stopped]), [])


class DialogTextTests(unittest.TestCase):
    def test_long_message_is_recognised_by_its_shortened_line(self):
        message = "Please look at this first.\n\nThen the second part."
        self.assertTrue(driver._shows(" Please look at this first.…", message))
        self.assertTrue(driver._shows("[Image #1] Please look at this first.…", message, 1))
        self.assertTrue(driver._shows("Please look at this first. Then the second part.", message))
        for other in ("Please look at that first.…", "Please look at this first.", "…", ""):
            self.assertFalse(driver._shows(other, message), other)
        rows = ["  Rewind", "    Please look at this first.…", "  ❯ (current)"]
        self.assertFalse(driver._picker_has_expected(rows, message))       # shown, but not selected
        self.assertTrue(driver._picker_has_expected(["  ❯ Please look at this first.…", "    (current)"], message))

    def test_open_question_is_seen_in_any_letter_case(self):
        for row in ("Enter to confirm · Esc to cancel", " enter to confirm · esc to cancel", "ENTER TO SELECT", "esc to go back"):
            self.assertTrue(driver.DIALOG_FOOTER.search(row), row)
        self.assertFalse(driver.DIALOG_FOOTER.search("esc to interrupt"))

    def test_trust_question_of_old_and_new_claude(self):
        for footer in ("Enter to confirm · Esc to cancel", "enter to confirm · esc to cancel"):
            rows = ["Accessing workspace:", "/demo", "Quick safety check: Is this yours?", "❯ No, exit",
                    "  Yes, I trust this folder", footer]
            with patch.object(driver, "_visible_rows", return_value=rows):
                self.assertEqual(driver._workspace_trust_selection(None, "/demo"), "exit")
                with self.assertRaises(driver.DriverError):
                    driver._workspace_trust_selection(None, "/other")

    def test_trust_dialog_2_1_353(self):
        for kind in ("folder", "repository"):
            yes = f"Yes, I trust this {kind}"
            rows = [f"Trust this {kind}?", "/demo",
                    "Files here can run code without asking. Learn more: https://code.claude.com/docs/en/permissions",
                    "❯ No, exit", "  " + yes, "enter to confirm · esc to cancel"]
            with patch.object(driver, "_visible_rows", return_value=rows):
                self.assertEqual(driver._workspace_trust_selection(None, "/demo"), "exit")
                rows[3:5] = ["  No, exit", "❯ " + yes]
                self.assertEqual(driver._workspace_trust_selection(None, "/demo"), "trust")
                with self.assertRaises(driver.DriverError):
                    driver._workspace_trust_selection(None, "/demo/child")
                other = "repository" if kind == "folder" else "folder"
                for index, wrong in ((4, f"❯ Yes, I trust this {other}"), (2, "Quick safety check:"),
                                     (2, f"Trust this {other}?"), (5, "enter to select")):
                    with self.subTest(kind=kind, wrong=wrong), patch.object(
                            driver, "_visible_rows", return_value=rows[:index] + [wrong] + rows[index + 1:]):
                        with self.assertRaises(driver.DriverError):
                            driver._workspace_trust_selection(None, "/demo")


class InputBoxTextTests(unittest.TestCase):
    def test_accent_from_a_mac_file_name_matches_what_claude_records(self):
        sent = "Here:\n'/Users/demo/Mu\u0308ller, Martin.pdf'\n\nmove it"
        self.assertTrue(driver.same_text("Here:\n'/Users/demo/M\u00fcller, Martin.pdf'\n\nmove it", sent))
        self.assertFalse(driver.same_text("Here:\n'/Users/demo/Muller, Martin.pdf'\n\nmove it", sent))

    """Text already in Claude's input box: ours is cleared, a stranger's is kept or shown."""

    @staticmethod
    def box(*lines):
        return driver.Composer(lines, (2 + len(lines[-1]), len(lines) - 1), False)

    def take(self, composer, *, known=(), replace=False, others=False):
        kept = []
        attached = SimpleNamespace(write=lambda _data: None, pump=lambda *_args: None)
        with patch.object(driver, "_other_viewers", return_value=others), \
                patch.object(driver, "_erase_typed", return_value=True):
            driver._take_over_box(attached, "sid", "job", composer, known, replace, kept.append)
        return kept

    def test_our_leftovers_are_cleared_silently(self):
        message = "why your session closed? it was held warm"
        for composer in (self.box("[Image #1]"), self.box("[Image #1] why your session"),
                         self.box("why your session clo", "sed? it was")):
            self.assertEqual(self.take(composer, known=[message], others=True), [])

    def test_blank_space_is_nobodys_draft(self):
        for composer in (self.box(""), self.box("  "), self.box("", "")):
            self.assertEqual(self.take(composer, known=["hello"], others=True), [])

    def test_unknown_text_is_kept_when_nobody_is_attached(self):
        self.assertEqual(self.take(self.box("buy milk", "call Igor"), known=["hello"]), ["buy milk\ncall Igor"])

    def test_unknown_text_is_shown_when_someone_is_attached(self):
        with self.assertRaisesRegex(driver.DriverError, "has text: .my draft"):
            self.take(self.box("my draft"), others=True)
        self.assertEqual(self.take(self.box("my draft"), others=True, replace=True), ["my draft"])

    def test_collapsed_paste_is_never_cleared_without_asking(self):
        with self.assertRaises(driver.DriverError):
            self.take(self.box("[Pasted text #1 +40 lines]"))


class RewindDriverTests(unittest.TestCase):
    TEXT = "Latest message to edit"

    class Screen:
        def __init__(self, terminal):
            self.terminal = terminal
            self.lines = 55

        def row(self, i):
            rows = self.terminal.rows()
            return rows[i] if i < len(rows) else ""

    class Terminal:
        def __init__(self, _job, rows=55):
            self.stage = "empty"
            self.empty_escapes = 0
            self.writes = []
            self.closed = False
            self.screen = RewindDriverTests.Screen(self)

        def rows(self):
            text = RewindDriverTests.TEXT
            if self.stage == "picker":
                return ["Rewind", "Restore the code and/or conversation to the point before…",
                        "  " + text, "    No code changes", "  ❯ (current)",
                        "Enter to continue · Esc to cancel"]
            if self.stage == "selected":
                return ["Rewind", "Restore the code and/or conversation to the point before…",
                        "  ❯ " + text, "    No code changes", "    (current)",
                        "Enter to continue · Esc to cancel"]
            if self.stage == "confirmation":
                return ["Rewind", "Restore to the point before you sent this message:", "│ " + text,
                        "The conversation goes back to before this message.", "The code will be unchanged.",
                        "  ❯ 1. Restore conversation", "    2. Summarize from here",
                        "    3. Summarize up to here", "    4. Never mind"]
            return []

        def view(self):
            if self.stage == "restored":
                return driver.Composer((RewindDriverTests.TEXT,),
                                       (2 + len(RewindDriverTests.TEXT), 0), False), False
            if self.stage == "clear-hint":
                return driver.Composer((RewindDriverTests.TEXT,),
                                       (2 + len(RewindDriverTests.TEXT), 0), True), False
            if self.stage == "empty":
                return driver.Composer(("",), (2, 0), False), False
            return None, True

        def write(self, data):
            self.writes.append(data)
            if data == b"\x05":
                return
            if data == driver.UP and self.stage == "picker":
                self.stage = "selected"
            elif data == b"\r" and self.stage == "selected":
                self.stage = "confirmation"
            elif data == b"\r" and self.stage == "confirmation":
                self.stage = "restored"
            elif data == b"\x1b" and self.stage == "empty":
                self.empty_escapes += 1
                if self.empty_escapes == 2:
                    self.stage = "picker"
            elif data == b"\x1b" and self.stage in ("picker", "selected"):
                self.stage = "empty"
            elif data == b"\x1b" and self.stage == "confirmation":
                self.stage = "selected"
            elif data == b"\x1b" and self.stage == "restored":
                self.stage = "clear-hint"
            elif data == b"\x1b" and self.stage == "clear-hint":
                self.stage = "empty"

        def pump(self, _secs, until=None):
            return bool(until and until())

        def wait_ready(self, secs=15):
            return True

        def close(self):
            self.closed = True

    def test_rewind_verifies_both_menus_restores_and_clears(self):
        terminal = self.Terminal("job")
        with patch.object(driver, "Attached", return_value=terminal), \
                patch.object(driver, "_check_not_waiting"):
            result = driver.rewind_last("sid", "job", self.TEXT)
        self.assertEqual(result, {"restored": True, "text": self.TEXT})
        self.assertEqual(terminal.writes.count(b"\r"), 2)
        self.assertEqual(terminal.stage, "empty")
        self.assertTrue(terminal.closed)

    def test_interrupted_turn_that_already_restored_prompt_is_only_cleared(self):
        terminal = self.Terminal("job")
        terminal.stage = "restored"
        with patch.object(driver, "Attached", return_value=terminal), \
                patch.object(driver, "_check_not_waiting"):
            result = driver.rewind_last("sid", "job", self.TEXT)
        self.assertEqual(result, {"restored": True, "text": self.TEXT})
        self.assertNotIn(b"\r", terminal.writes)
        self.assertEqual(terminal.stage, "empty")

    def test_selects_conversation_only_when_code_restore_is_the_default(self):
        class WithChanges(self.Terminal):
            def rows(terminal):
                if terminal.stage == "confirmation":
                    return ["Rewind", "│ " + self.TEXT, "The code will be restored.",
                            "  ❯ 1. Restore code and conversation", "    2. Restore conversation"]
                if terminal.stage == "conversation-only":
                    return ["Rewind", "│ " + self.TEXT, "The code will be unchanged.",
                            "    1. Restore code and conversation", "  ❯ 2. Restore conversation"]
                return super().rows()

            def write(terminal, data):
                if terminal.stage == "confirmation":
                    self.assertEqual(data, driver.DOWN)
                    terminal.writes.append(data)
                    terminal.stage = "conversation-only"
                elif terminal.stage == "conversation-only":
                    self.assertEqual(data, b"\r")
                    terminal.writes.append(data)
                    terminal.stage = "restored"
                else:
                    super().write(data)

        terminal = WithChanges("job")
        with patch.object(driver, "Attached", return_value=terminal), patch.object(driver, "_check_not_waiting"):
            self.assertTrue(driver.rewind_last("sid", "job", self.TEXT)["restored"])
        self.assertIn(driver.DOWN, terminal.writes)

    def test_rewind_refuses_unexpected_picker_without_enter_and_cancels(self):
        terminal = self.Terminal("job")
        terminal.rows = lambda: (["Rewind", "Restore the code and/or conversation to the point before…",
                                  "  Another message", "  ❯ (current)"]
                                 if terminal.stage == "picker" else [])
        with patch.object(driver, "Attached", return_value=terminal), \
                patch.object(driver, "_check_not_waiting"), \
                self.assertRaisesRegex(driver.DriverError, "doesn't show the expected"):
            driver.rewind_last("sid", "job", self.TEXT)
        self.assertNotIn(b"\r", terminal.writes)
        self.assertEqual(terminal.stage, "empty")


class StopEditEndpointTests(unittest.TestCase):
    def test_busy_session_is_interrupted_and_images_become_draft_uploads(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "session.jsonl")
            record = {
                "type": "user", "uuid": "prompt-uuid", "sessionId": "sid", "promptSource": "typed",
                "origin": {"kind": "human"}, "message": {"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                   "data": PNG}},
                    {"type": "text", "text": "[Image #1] Edit this message"},
                ]},
            }
            with open(path, "w") as f:
                f.write(json.dumps(record) + "\n")
            rec = {"kind": "bg", "jobId": "job", "status": "busy"}
            idle = {**rec, "status": "idle"}

            def edit_lock(_sid):
                interrupt.assert_called_once()
                return nullcontext()

            with patch.object(server.actions, "session_lock", side_effect=edit_lock), \
                    patch.object(server, "transcript_of", return_value=path), \
                    patch.object(server.driver, "registry_record", side_effect=[rec, idle]), \
                    patch.object(server, "session_dialog", return_value=False), \
                    patch.object(server.driver, "interrupt", create=True,
                                 return_value={"stopped": True, "sent": "esc"}) as interrupt, \
                    patch.object(server.driver, "rewind_last",
                                 return_value={"restored": True, "text": "Edit this message"}) as rewind, \
                    patch.object(server.transcript, "image", return_value=("image/png", b"png")), \
                    patch.object(server.actions, "save_upload", return_value="/tmp/restored.png"), \
                    patch.object(server.actions.DIALOGS, "bump"):
                result = server.api_stop_edit({"sid": "sid"})
        interrupt.assert_called_once()
        self.assertEqual(interrupt.call_args.args[:3], ("sid", "job", path))
        rewind.assert_called_once_with("sid", "job", "Edit this message", image_count=1)
        self.assertEqual(result["images"],
                         [{"path": "/tmp/restored.png", "kind": "image", "name": "Image 1"}])
        self.assertEqual(result["missing_images"], 0)
        self.assertTrue(result["stopped"])

    def test_stop_turn_bypasses_the_session_action_lock(self):
        rec = {"kind": "bg", "jobId": "job", "status": "busy"}
        with patch.object(server.actions, "session_lock", side_effect=AssertionError("action lock used")), \
                patch.object(driver, "registry_record", return_value=rec), \
                patch.object(server, "transcript_of", return_value="turn.jsonl"), \
                patch.object(driver, "interrupt", create=True,
                             return_value={"stopped": True, "sent": "esc"}) as interrupt:
            result = server.api_key({"sid": "sid", "key": "esc"})
        interrupt.assert_called_once()
        self.assertEqual(interrupt.call_args.args[:3], ("sid", "job", "turn.jsonl"))
        self.assertTrue(result["stopped"])


class InterruptDriverTests(unittest.TestCase):
    def test_idle_stop_never_attaches_or_sends_escape(self):
        holder = {"kind": "bg", "jobId": "job", "status": "idle", "pid": 42}
        with patch.object(driver, "registry_record", return_value=holder), \
                patch.object(driver, "Attached", side_effect=AssertionError("idle attach")):
            self.assertEqual(driver.interrupt("sid", "job", None), {"stopped": True, "sent": None})

    def test_stop_coalesces_during_a_terminal_action_and_checks_that_it_stopped(self):
        holder = {"kind": "bg", "jobId": "job", "status": "busy", "pid": 42}
        attached, release, joined = threading.Event(), threading.Event(), threading.Event()
        writes = []

        class InterruptFuture(Future):
            def result(self, timeout=None):
                joined.set()
                return super().result(timeout)

        class Terminal:
            closed = False

            def __init__(self, _job):
                pass

            def pump(self, _secs, until):
                attached.set()
                if not release.wait(3):
                    raise AssertionError("interrupt attach did not resume")
                return until()

            def interruptible(self):
                return holder["status"] == "busy"

            def write(self, data):
                writes.append(data)
                holder["status"] = "idle"

            def close(self):
                pass

        with patch.object(driver, "registry_record", side_effect=lambda _: dict(holder)), \
                patch.object(driver, "Attached", Terminal), \
                patch.object(driver, "Future", InterruptFuture), \
                ThreadPoolExecutor(max_workers=2) as pool, driver._terminal_action("job") as action:
            first = pool.submit(driver.interrupt, "sid", "job", None)
            self.assertTrue(attached.wait(2))
            second = pool.submit(driver.interrupt, "sid", "job", None)
            self.assertTrue(joined.wait(2))
            release.set()
            outcome = {"stopped": True, "sent": "esc"}
            self.assertEqual(first.result(timeout=3), outcome)
            self.assertEqual(second.result(timeout=3), outcome)
            with self.assertRaisesRegex(driver.DriverError, "Stop turn"):
                action.check()
        self.assertEqual(writes, [b"\x1b"])

    def test_sent_escape_without_a_status_change_or_transcript_marker_is_unconfirmed(self):
        holder = {"kind": "bg", "jobId": "job", "status": "busy", "pid": 42}
        with patch.object(driver, "registry_record", return_value=holder), \
                patch.object(driver, "Attached") as attach:
            terminal = attach.return_value
            terminal.closed = False
            terminal.interruptible.return_value = True
            terminal.pump.side_effect = lambda _secs, until: bool(until())
            self.assertEqual(driver.interrupt("sid", "job", None), {"stopped": False, "sent": "esc"})
            terminal.write.assert_called_once_with(b"\x1b")

    def test_confirmation_requires_a_new_interrupt_record_from_claude(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "scratch.jsonl"
            interrupted = {"type": "user", "message": {"content": [
                {"type": "text", "text": "[Request interrupted by user]"},
            ]}}
            path.write_text(json.dumps(interrupted) + "\n")
            offset = driver.transcript_end(path)
            with path.open("a") as stream:
                stream.write(json.dumps({**interrupted, "promptSource": "typed"}) + "\n")
            self.assertFalse(driver._interrupted_since(path, offset))
            with path.open("a") as stream:
                stream.write(json.dumps(interrupted) + "\n")
            self.assertTrue(driver._interrupted_since(path, offset))


class LiveJob:
    def __init__(self, job, name_prefix):
        self.job = job
        root = Path.home() / ".claude"
        state = json.loads((root / "jobs" / job / "state.json").read_text())
        if not state["name"].startswith(name_prefix):
            raise ValueError(f"{job} is not a disposable {name_prefix} session")
        self.sid = state["sessionId"]
        project = state["cwd"].replace("/", "-").replace(".", "-")
        self.path = root / "projects" / project / f"{self.sid}.jsonl"

    def status(self):
        record = driver.registry_record(self.sid)
        if record and record.get("jobId") == self.job:
            return record.get("status")

    def wait_for(self, condition, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if result := condition():
                return result
            time.sleep(0.1)
        raise AssertionError(f"condition timed out on {self.job} (status {self.status()})")

    def send(self, text, images=(), *, allow_busy=False, transcript_path=None):
        return driver.send(self.sid, self.job, text, images, transcript_path or (lambda: self.path),
                           allow_busy=allow_busy)

    def records(self, offset):
        if not self.path.exists():
            return []
        end = offset[2] if offset else 0
        data = self.path.read_bytes()[end:].split(b"\n")
        return [json.loads(line) for line in data[:-1] if line]

    def human_message(self, offset):
        for record in self.records(offset):
            if (record.get("origin") or {}).get("kind") == "human":
                return record["message"]["content"]

    def seed_draft(self, text):
        terminal = driver.Attached(self.job)
        try:
            if not terminal.wait_ready():
                raise AssertionError("test composer didn't open")
            terminal.write(b"\x1b[200~" + text.encode() + b"\x1b[201~")
            terminal.pump(0.5)
        finally:
            terminal.close()

    def clear_seeded_draft(self):
        terminal = driver.Attached(self.job)
        try:
            if not terminal.wait_ready():
                raise AssertionError("test composer didn't open")
            terminal.write(b"\x1b")
            terminal.pump(0.2)
            terminal.write(b"\x1b")
            terminal.pump(0.4)
        finally:
            terminal.close()


@unittest.skipUnless(os.environ.get("SESS_FIX11_TEST_JOB"), "requires a disposable fix11 Haiku job")
class Fix11DriverLiveTests(unittest.TestCase):
    def test_parallel_attach_clients_do_not_fork_from_worker_threads(self):
        job = os.environ["SESS_FIX11_TEST_JOB"]
        start = threading.Barrier(2)

        def attach(_):
            start.wait()
            terminal = driver.Attached(job)
            try:
                return terminal.wait_ready()
            finally:
                terminal.close()

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(list(pool.map(attach, range(2))), [True, True])
        self.assertEqual([str(w.message) for w in caught if issubclass(w.category, DeprecationWarning)], [])

    def test_two_racing_sends_are_both_preserved(self):
        live = LiveJob(os.environ["SESS_FIX11_TEST_JOB"], "sess-fix11-driver-test-")
        texts = ("RACING MESSAGE ALPHA", "RACING MESSAGE BETA")
        start = threading.Barrier(2)

        def send(text):
            start.wait()
            return live.send(text, allow_busy=True)

        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(send, texts))

        for (_, offset, submitted), text in zip(results, texts):
            self.assertEqual(submitted, text)
            self.assertIn(driver.delivered(live.path, offset, submitted, [], timeout=15),
                          ("delivered", "queued"))


@unittest.skipUnless(os.environ.get("SESS_FIX7_TEST_JOB"), "requires a disposable Haiku job")
class DriverLiveTests(unittest.TestCase):
    def setUp(self):
        self.live = LiveJob(os.environ["SESS_FIX7_TEST_JOB"], "sess-fix7-test-")
        self.live.wait_for(lambda: self.live.status() == "idle")

    def assertExactText(self, offset, expected):
        message = self.live.wait_for(lambda: self.live.human_message(offset))
        self.assertEqual(message, expected)

    def test_existing_first_paragraph_is_left_alone(self):
        text = FIXTURE.read_text().strip("\n")
        self.live.seed_draft(text.split("\n\n")[0] + "\n\n")
        offset = driver.transcript_end(self.live.path)
        with self.assertRaisesRegex(driver.DriverError, "input box already has text") as error:
            self.live.send(text)
        self.assertFalse(error.exception.typed)
        self.assertIsNone(self.live.human_message(offset))
        self.live.clear_seeded_draft()
        _, offset, _ = self.live.send(text)
        self.assertExactText(offset, text)

    def test_fifteen_cyrillic_lines_are_all_recorded(self):
        text = "\n".join(f"Строка {n}. Съешь ещё этих мягких французских булок." for n in range(1, 16))
        _, offset, _ = self.live.send(text)
        self.assertExactText(offset, text)

    def test_image_and_text_are_both_recorded(self):
        image = Path(os.environ["SESS_FIX7_TEST_IMAGE"]).resolve()
        self.assertEqual(base64.b64encode(image.read_bytes()).decode(), PNG)
        text = "Первая строка с картинкой.\n\nВторая строка."
        _, offset, _ = self.live.send(text, [str(image)])
        blocks = self.live.wait_for(lambda: self.live.human_message(offset))
        texts = [block["text"] for block in blocks if block["type"] == "text"]
        self.assertEqual(len(texts), 1)
        marker = re.match(r"^\[Image #\d+\] ", texts[0])
        self.assertIsNotNone(marker)
        self.assertEqual(texts[0][marker.end():], text)
        images = [block["source"] for block in blocks if block["type"] == "image"]
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]["data"], PNG)

    def test_dialog_abort_after_typing_clears_the_draft(self):
        text = "Черновик, строка один.\n\nDraft, line three."
        real_registry = driver.registry_record
        inject_dialog = False

        def registry(sid):
            nonlocal inject_dialog
            record = real_registry(sid)
            if inject_dialog:
                inject_dialog = False
                return dict(record, status="waiting", waitingFor="dialog open")
            return record

        def before_enter():
            nonlocal inject_dialog
            inject_dialog = True
            return self.live.path

        offset = driver.transcript_end(self.live.path)
        with patch.object(driver, "registry_record", registry):
            with self.assertRaisesRegex(driver.DriverError, "dialog") as error:
                self.live.send(text, transcript_path=before_enter)
        self.assertTrue(error.exception.typed)
        self.assertNotIn("may still hold text", str(error.exception))
        self.assertIsNone(self.live.human_message(offset))
        _, offset, _ = self.live.send("Only this following message should appear.")
        self.assertExactText(offset, "Only this following message should appear.")

    def test_duplicate_in_the_composer_aborts_before_enter(self):
        original_paste = driver.Attached.paste
        text = "Первый абзац.\n\nLast paragraph stays the same."

        def duplicate(terminal, chunk):
            original_paste(terminal, chunk + chunk if chunk.startswith("Первый") else chunk)

        offset = driver.transcript_end(self.live.path)
        with patch.object(driver.Attached, "paste", duplicate):
            with self.assertRaisesRegex(driver.DriverError, "verify the full text") as error:
                self.live.send(text)
        self.assertTrue(error.exception.typed)
        self.assertIsNone(self.live.human_message(offset))
        _, offset, _ = self.live.send(text)
        self.assertExactText(offset, text)

    def test_long_wrapped_line_stays_inline(self):
        text = "Разговор о погоде. " * 75 + "Final word."
        _, offset, _ = self.live.send(text)
        self.assertExactText(offset, text)

    def test_joined_emoji_and_variation_selectors_are_recorded(self):
        text = "Проверка: 🎯, ⛔️, 🧑‍💻.\n\nLast line."
        _, offset, _ = self.live.send(text)
        self.assertExactText(offset, text)

    def test_picker_blocks_typing_and_escape_still_closes_it(self):
        result, offset, _ = self.live.send("/help")
        try:
            self.live.wait_for(lambda: self.live.status() == "waiting")
            self.assertTrue(result["dialog_open"])
            with self.assertRaisesRegex(driver.DriverError, "dialog") as error:
                self.live.send("Please leave the picker open.")
            self.assertFalse(error.exception.typed)
            self.assertIsNone(self.live.human_message(offset))
        finally:
            driver.key(self.live.sid, self.live.job, "esc")
        self.live.wait_for(lambda: self.live.status() == "idle")


@unittest.skipUnless(os.environ.get("SESS_FIX7_BUSY_JOB"), "requires a disposable busy Haiku job")
class BusyDriverLiveTest(unittest.TestCase):
    def test_busy_message_is_queued_then_recorded_verbatim(self):
        live = LiveJob(os.environ["SESS_FIX7_BUSY_JOB"], "sess-fix7-busy-")
        live.wait_for(lambda: live.status() == "idle")
        live.send("BUSY TEST SEED")
        live.wait_for(lambda: live.status() == "busy")
        text = "Следующее сообщение, отправленное во время работы.\n\nSecond paragraph."
        _, offset, submitted = live.send(text, allow_busy=True)
        self.assertEqual(driver.delivered(live.path, offset, submitted, []), "queued")
        live.wait_for(lambda: any(
            record.get("type") == "queue-operation" and record.get("operation") == "enqueue"
            and record.get("content") == text for record in live.records(offset)
        ))
        # A queued prompt can join the pending turn alongside the next tool result.
        # Claude 2.1.334 logs that as an API request block instead of another human turn.
        prefix = "The user sent a new message while you were working:\n"
        def consumed_message():
            if recorded := live.human_message(offset):
                return recorded
            for record in live.records(offset):
                message = record.get("message") or {}
                if record["type"] != "api-request-blob" or message.get("role") != "user":
                    continue
                for block in message.get("content", []):
                    if block.get("type") == "text" and block.get("text", "").startswith(prefix):
                        return block["text"][len(prefix):].rsplit("\n\nThis is how Claude Code", 1)[0]
            return None

        self.assertEqual(live.wait_for(consumed_message), text)


if __name__ == "__main__":
    unittest.main()


class PlanSidebarTests(unittest.TestCase):
    def test_focus_hint_is_recognised(self):
        self.assertTrue(driver.PLAN_SIDEBAR_FOCUS.search("│   [ Start ]  type to reply · ↑/↓ to move · esc to go back"))
        self.assertTrue(driver.PLAN_SIDEBAR_FOCUS.search("│   [ Start ]  type to comment · ↑/↓ to move · esc to go back"))
        self.assertFalse(driver.PLAN_SIDEBAR_FOCUS.search("│   [ Start ]  enter to start · → to comment · esc to close"))


class HolderRetryTests(unittest.TestCase):
    def test_a_record_missing_for_a_moment_does_not_fail_the_send(self):
        rec = {"kind": "bg", "jobId": "job"}
        answers = iter([None, None, rec])
        with patch.object(driver, "registry_record", side_effect=lambda _sid: next(answers)), \
                patch.object(driver.time, "sleep"):
            self.assertIs(driver._check_holder("sid", "job"), rec)

    def test_another_job_fails_at_once(self):
        calls = []
        with patch.object(driver, "registry_record", side_effect=lambda _sid: calls.append(1) or {"kind": "bg", "jobId": "other"}):
            with self.assertRaises(driver.DriverError):
                driver._check_holder("sid", "job")
        self.assertEqual(len(calls), 1)

    def test_a_session_that_stays_gone_still_fails(self):
        with patch.object(driver, "registry_record", return_value=None), patch.object(driver.time, "sleep"):
            with self.assertRaises(driver.DriverError):
                driver._check_holder("sid", "job")
