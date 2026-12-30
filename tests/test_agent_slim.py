import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import actions
import agent_slim
import server
import transcript

SID = "11111111-1111-4111-8111-111111111111"
FORK = "33333333-3333-4333-8333-333333333333"
OTHER = "44444444-4444-4444-8444-444444444444"


class Sandboxed(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(actions, "SESS", str(self.root)))


class QueueTest(Sandboxed):
    def test_one_open_request_per_session_keeps_its_id(self):
        first = agent_slim.request(SID, "strip", 10, "lead")
        again = agent_slim.request(SID, "offload", 5, "other", self_slim=True)
        self.assertEqual(first["id"], again["id"])
        self.assertEqual((again["mode"], again["keep"], again["by"], again["self"]), ("offload", 5, "other", True))
        self.assertEqual([e["id"] for e in agent_slim.waiting()], [first["id"]])

    def test_update_respects_the_expected_state_and_cancel(self):
        e = agent_slim.request(SID, "strip", 10, "lead")
        self.assertIsNotNone(agent_slim.update(e["id"], expect="waiting", state="running"))
        self.assertIsNone(agent_slim.update(e["id"], expect="waiting", state="failed"))
        with self.assertRaisesRegex(ValueError, "already running"):
            agent_slim.cancel(e["id"])
        agent_slim.update(e["id"], state="waiting")
        self.assertEqual(agent_slim.cancel(e["id"])["state"], "cancelled")
        self.assertEqual(agent_slim.waiting(), [])
        # a finished request no longer blocks a new one
        self.assertNotEqual(agent_slim.request(SID, "strip", 10, "lead")["id"], e["id"])

    def test_a_slim_running_when_sess_stopped_is_reported_not_retried(self):
        e = agent_slim.request(SID, "strip", 10, "lead")
        agent_slim.update(e["id"], state="running")
        agent_slim.reset_running()
        got = agent_slim.get(e["id"])
        self.assertEqual(got["state"], "failed")
        self.assertIn("Simmer restarted", got["error"])

    def test_finished_requests_are_pruned_after_a_day(self):
        e = agent_slim.request(SID, "strip", 10, "lead")
        agent_slim.update(e["id"], state="done", finished_at=time.time() - agent_slim.KEEP_FINISHED - 5)
        agent_slim.request(OTHER, "strip", 10, "lead")
        self.assertIsNone(agent_slim.get(e["id"]))

    def test_message_shows_as_a_quiet_divider(self):
        text = agent_slim.message("docs-lead", 512_345, 48_000, SID)
        self.assertEqual(transcript.slim_note(text), "slimmed by docs-lead · 512k → 48k")
        record = {"type": "user", "message": {"role": "user", "content": text}, "timestamp": "2026-12-22T20:00:00Z"}
        rows = transcript.rows_from_record(record, 0)
        self.assertEqual([(r["k"], r["text"]) for r in rows], [("step", "slimmed by docs-lead · 512k → 48k")])
        self.assertIsNone(transcript.slim_note("please [sess slim] You were slimmed by x (1k → 1k)"))


def row(sid=SID, **extra):
    return {"cli": "claude", "sid": sid, "key": sid, "agent": None, "title": "t", "name": None, "holders": 1, **extra}


class ReplacedSessionTest(Sandboxed):
    """A window still shows a session that was slimmed meanwhile (the lead slimmed itself while the user had its Slim
    dialog open): acting on the old one started a second lead beside the first."""
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(server, "live_rec", return_value=None))
        self.enterContext(patch.object(server, "newer_copy", side_effect={SID: FORK}.get))
        self.enterContext(patch.object(server, "transcript_of", return_value=self.root / "t.jsonl"))
        self.enterContext(patch.object(server, "distill_guard"))
        self.enterContext(patch.object(server, "resolve_transfer"))
        self.enterContext(patch.object(server.skills_api, "require"))

    def test_nothing_is_started_beside_the_running_copy(self):
        with (patch.object(server, "restart_slim") as slimmed, patch.object(server, "slim_into_fork") as forked,
              patch.object(server, "resume_claude") as woken, patch.object(server, "continue_context") as moved):
            for call, body in ((server.api_slim_restart, {"slim": "strip"}), (server.api_resume, {}),
                               (server.api_resume, {"slim": "strip"}), (server.api_restart, {"job": "x", "account": "a"}),
                               (server.api_continue_account, {"account": "b", "mode": "strip"})):
                with self.subTest(call.__name__, **body), self.assertRaisesRegex(ValueError, "runs on as.*Nothing was changed"):
                    call({"sid": SID, **body})
        for mock in (slimmed, forked, woken, moved):
            mock.assert_not_called()

    def test_a_message_to_the_old_one_reaches_the_copy(self):
        with patch.object(server, "_api_send", return_value=(200, {"ok": True})) as send:
            server.api_send({"sid": SID, "text": "you fell asleep", "slim": "strip"})
        self.assertEqual(send.call_args.args[0]["sid"], FORK)


class RequestTest(Sandboxed):
    def setUp(self):
        super().setUp()
        self.rows = [row(SID, title="Paper"), row(OTHER, title="Other")]
        self.enterContext(patch.object(server, "listed_claude_rows", side_effect=lambda: self.rows))
        self.enterContext(patch.object(server, "agent_registry",
                                       return_value={"docs-writer": {"session_id": SID}}))
        self.enterContext(patch.object(server, "transcript_of", return_value="/x.jsonl"))
        self.enterContext(patch.object(server, "session_dialog", return_value=False))
        self.live = {}
        self.enterContext(patch.object(server, "live_rec", side_effect=lambda sid: self.live.get(sid)))
        self.enterContext(patch.object(server, "live", side_effect=lambda: [
            {"sessionId": sid, **rec} for sid, rec in self.live.items()] + self.extra))
        self.extra = []

    def test_resolves_names_titles_and_prefixes(self):
        self.assertEqual(server.slim_target("docs-writer")["agent"], "docs-writer")
        self.assertEqual(server.slim_target("docs-writer")["sid"], SID)
        self.assertEqual(server.slim_target("Other")["sid"], OTHER)
        self.assertEqual(server.slim_target(OTHER[:8])["sid"], OTHER)
        with self.assertRaisesRegex(ValueError, "no session"):
            server.slim_target("nobody")

    def test_a_closed_session_must_be_the_current_copy_of_its_branch(self):
        stale = "55555555-5555-4555-8555-555555555555"
        with self.assertRaisesRegex(ValueError, "does not list it"):
            server.slim_target(stale)
        self.live[stale] = {"kind": "bg", "jobId": "j", "status": "idle"}
        self.assertEqual(server.slim_target(stale)["sid"], stale)
        self.rows = []
        with self.assertRaisesRegex(ValueError, "not listed its sessions yet"):
            server.slim_target(OTHER)

    def test_stripmail_can_be_queued_and_auto_uses_strict_threshold(self):
        self.live[SID] = {"kind": "bg", "jobId": "j", "status": "busy"}
        request = server.api_agent_slim({"target": SID, "mode": "stripmail", "by": "writer"})
        self.assertEqual(request["mode"], "stripmail")
        modes = dict(strip=dict(ctx=500), stripmail=dict(ctx=300, mail=1/3))
        with patch.object(server.slim, "estimate", return_value={"modes": modes}):
            self.assertEqual(server.auto_slim_mode("test", 950, "opus", 1000), "strip")
            modes["stripmail"]["mail"] = .34
            self.assertEqual(server.auto_slim_mode("test", 950, "opus", 1000), "stripmail")

    def test_request_validates_and_marks_a_self_slim(self):
        self.live[SID] = {"kind": "bg", "jobId": "j", "status": "busy"}
        with self.assertRaisesRegex(ValueError, "choose a mode"):
            server.api_agent_slim({"target": SID, "mode": "nope", "by": "x"})
        with self.assertRaisesRegex(ValueError, "short name"):
            server.api_agent_slim({"target": SID, "by": "evil (99k → 1k)"})
        r = server.api_agent_slim({"target": SID, "by": "docs-writer", "caller": SID})
        self.assertTrue(r["self"])
        self.assertFalse(r["ready"])
        self.assertEqual((r["mode"], r["keep"]), ("strip", 10))

    def test_terminal_sessions_and_double_holders_are_refused(self):
        self.live[SID] = {"kind": "interactive", "status": "idle"}
        with self.assertRaisesRegex(ValueError, "terminal window"):
            server.api_agent_slim({"target": SID, "by": "x"})
        self.live[OTHER] = {"kind": "bg", "jobId": "j", "status": "idle"}
        self.extra = [{"sessionId": OTHER, "kind": "bg", "jobId": "k", "status": "idle"}]
        with self.assertRaisesRegex(ValueError, "more than one process"):
            server.api_agent_slim({"target": OTHER, "by": "x"})
        self.assertEqual(agent_slim.waiting(), [])


class RunnerTest(Sandboxed):
    def setUp(self):
        super().setUp()
        self.rec = {"kind": "bg", "jobId": "job", "status": "idle", "_proc_start": 1, "pid": 5}
        self.enterContext(patch.object(server, "live_rec", side_effect=lambda sid: self.rec))
        self.enterContext(patch.object(server, "session_dialog", return_value=False))
        self.enterContext(patch.object(server, "transcript_of", return_value="/x.jsonl"))
        self.enterContext(patch.object(server, "main_turn_ended", return_value=True))
        self.enterContext(patch.object(server, "resolve_transfer"))
        self.enterContext(patch.object(server, "distill_guard"))
        self.enterContext(patch.object(server, "acknowledge_resume"))
        self.enterContext(patch.object(server, "scan", return_value={"ctx": 600_000, "model": "claude-opus-5-5"}))
        self.enterContext(patch.object(server.slim, "estimate",
                                       return_value={"modes": {"strip": {"ctx": 90_000}}}))
        self.enterContext(patch.object(server.skills_api, "require")).return_value.prices.return_value = (5, 0.5)
        self.queued = []
        self.enterContext(patch.object(server.outbox, "for_session", side_effect=lambda sid: list(self.queued)))
        self.sent = self.enterContext(patch.object(server.outbox, "add"))
        self.restart = self.enterContext(patch.object(server, "restart_slim",
                                                      return_value={"ok": True, "sid": FORK, "job": "j2"}))
        self.entry = agent_slim.request(SID, "strip", 10, "docs-lead")

    def test_a_busy_session_waits_and_runs_when_its_turn_ends(self):
        self.rec["status"] = "busy"
        server.run_agent_slims()
        self.restart.assert_not_called()
        self.assertEqual(agent_slim.get(self.entry["id"])["reason"], "its turn is still running")
        self.rec["status"] = "idle"
        server.run_agent_slims()
        self.restart.assert_called_once_with(SID, "strip", 10, untouched=False)
        done = agent_slim.get(self.entry["id"])
        self.assertEqual((done["state"], done["fork"], done["before"], done["after"]), ("done", FORK, 600_000, 90_000))
        fork, text = self.sent.call_args.args
        self.assertEqual(fork, FORK)
        self.assertEqual(transcript.slim_note(text), "slimmed by docs-lead · 600k → 90k")

    def test_a_request_overtaken_by_another_slim_never_makes_a_second_copy(self):
        agent_slim.supersede(SID, SID)          # it goes on under its own id: still waiting
        self.assertEqual(agent_slim.get(self.entry["id"])["state"], "waiting")
        agent_slim.supersede(SID, FORK)
        server.run_agent_slims()
        self.restart.assert_not_called()
        got = agent_slim.get(self.entry["id"])
        self.assertEqual((got["state"], got["fork"]), ("failed", FORK))
        self.assertIn("already slimmed", got["error"])

    def test_a_session_closed_and_replaced_while_it_waited_is_left_alone(self):
        self.rec = None
        with patch.object(server, "listed_claude_rows", return_value=[{"sid": FORK}]):
            server.run_agent_slims()
        self.restart.assert_not_called()
        self.assertIn("no longer the current copy", agent_slim.get(self.entry["id"])["error"])

    def test_a_closed_session_that_is_still_current_is_slimmed(self):
        self.rec = None
        with patch.object(server, "listed_claude_rows", return_value=[{"sid": SID}]):
            server.run_agent_slims()
        self.restart.assert_called_once()

    def test_a_self_slim_waits_for_the_turn_to_end_in_the_transcript(self):
        agent_slim.request(SID, "strip", 10, "docs-writer", self_slim=True)
        with patch.object(server, "main_turn_ended", return_value=False):
            server.run_agent_slims()
        self.restart.assert_not_called()
        server.run_agent_slims()
        self.restart.assert_called_once()

    def test_dialogs_and_queued_messages_go_first(self):
        with patch.object(server, "session_dialog", return_value=True):
            server.run_agent_slims()
        self.queued = [{"state": "queued"}]
        server.run_agent_slims()
        self.restart.assert_not_called()
        self.assertIn("messages are queued", agent_slim.get(self.entry["id"])["reason"])
        self.queued[:] = [{"id": "m", "state": "editing"}]
        server.run_agent_slims()
        self.assertEqual(agent_slim.get(self.entry["id"])["reason"], "the user is editing a message to it")

    def test_waits_on_refusals_that_clear_and_fails_on_the_rest(self):
        self.restart.side_effect = server.SlimWait("Wait until the session is idle and its background work finishes.")
        server.run_agent_slims()
        got = agent_slim.get(self.entry["id"])
        self.assertEqual(got["state"], "waiting")
        self.assertIn("background work", got["reason"])
        self.restart.side_effect = ValueError("its folder '/gone' doesn't exist")
        server.run_agent_slims()
        got = agent_slim.get(self.entry["id"])
        self.assertEqual(got["state"], "failed")
        self.assertIn("doesn't exist", got["error"])
        self.sent.assert_not_called()

    def test_background_work_is_named_and_never_ended_also_in_a_full_session(self):
        self.rec["status"] = "shell"
        server.scan.return_value["pending"] = ["Bash: two weeks of calculating"]
        self.enterContext(patch.object(server.transcript, "stopped_by_error", return_value=("context", "Prompt is too long")))
        clock = self.enterContext(patch.object(server.time, "time", return_value=time.time()))
        for _ in range(3):
            clock.return_value += 3600
            server.run_agent_slims()
            got = agent_slim.get(self.entry["id"])
            self.assertEqual((got["state"], got["reason"]),
                             ("waiting", "background work is still running: Bash: two weeks of calculating"))
        self.restart.assert_not_called()

    def test_a_fork_that_could_not_restart_is_reported(self):
        self.restart.side_effect = server.SlimRestartFailed(FORK, ValueError("boom"))
        server.run_agent_slims()
        got = agent_slim.get(self.entry["id"])
        self.assertEqual((got["state"], got["fork"]), ("failed", FORK))
        self.sent.assert_not_called()

    def test_a_cancelled_request_never_runs_and_old_ones_expire(self):
        agent_slim.cancel(self.entry["id"])
        server.run_agent_slims()
        self.restart.assert_not_called()
        old = agent_slim.request(SID, "strip", 10, "x")
        agent_slim.update(old["id"], created=time.time() - agent_slim.EXPIRE - 1)
        server.run_agent_slims()
        self.assertIn("gave up", agent_slim.get(old["id"])["error"])
        self.restart.assert_not_called()

    def test_another_holder_of_the_session_lock_defers_it(self):
        with actions.session_lock(SID):
            done = threading.Event()
            threading.Thread(target=lambda: (server.run_agent_slims(), done.set())).start()
            self.assertTrue(done.wait(5))
        self.restart.assert_not_called()
        self.assertEqual(agent_slim.get(self.entry["id"])["state"], "waiting")


def register_record(sid, name, when):
    return json.dumps({"type": "assistant", "sessionId": sid, "timestamp": when, "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": f"agent-chat register {name}"}}]}}) + "\n"


class ChangingOverTest(Sandboxed):
    def free(self):
        with open(self.root / "changing-over.lock", "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return True

    def test_the_file_tells_whether_a_restart_would_cut_something_off(self):
        seen = []

        @actions.changing_over
        def inner():
            seen.append(self.free())

        @actions.changing_over
        def outer(fail):
            inner()                 # steps call each other
            seen.append(self.free())
            if fail:
                raise ValueError("refused")
            return "done"
        self.assertEqual(outer(False), "done")
        self.assertTrue(self.free())
        with self.assertRaises(ValueError):
            outer(True)
        self.assertTrue(self.free())
        self.assertEqual(seen, [False] * 4)


class SendDuringSlimTest(Sandboxed):
    def slim(self, **fields):
        entry = agent_slim.request(SID, "strip", 10, "lead", self_slim=True)
        agent_slim.update(entry["id"], state="running")
        return agent_slim.update(entry["id"], fork=FORK, **fields)

    def send(self, live=None):
        with (patch.object(server, "live_rec", side_effect=lambda sid: {"pid": 1} if sid == live else None),
              patch.object(server, "resolve_transfer"), patch.object(server, "distill_guard"),
              patch.object(server, "_api_send", side_effect=lambda body, **_: (200, body["sid"])) as sent):
            return server.api_send({"sid": SID, "text": "hi", "wake": True, "slim": None})[1], sent.call_count

    def test_a_message_that_waited_for_the_slim_goes_to_the_copy(self):
        self.slim(state="done")
        self.assertEqual(self.send(), (FORK, 1))

    def test_the_copy_is_known_before_the_request_is_marked_done(self):
        self.slim()
        self.assertEqual(self.send(), (FORK, 1))

    def test_an_opened_or_long_replaced_original_keeps_its_messages(self):
        self.slim(state="done")
        self.assertEqual(self.send(live=SID), (SID, 1))
        entry = agent_slim.request(SID, "strip", 10, "lead")
        agent_slim.cancel(entry["id"])
        self.assertEqual(self.send(), (FORK, 1))
        with patch.object(agent_slim.time, "time", return_value=time.time() + agent_slim.REDIRECT + 5):
            self.assertEqual(self.send(), (SID, 1))


class TwinTest(Sandboxed):
    """Started 2026-12-22 20:00 UTC (source) and 20:30 UTC (the copy)."""
    SOURCE_START, COPY_START = 1797969600_000, 1797971400_000

    def twins(self, copy_lines):
        files = {SID: register_record(SID, "docs-writer", "2026-12-22T19:50:00Z"),
                 FORK: register_record(FORK, "docs-writer", "2026-12-22T19:50:00Z") + copy_lines}
        paths = {}
        for sid, text in files.items():
            paths[sid] = self.root / f"{sid}.jsonl"
            paths[sid].write_text(text)
        live = {SID: [{"startedAt": self.SOURCE_START - 900_000}], FORK: [{"startedAt": self.COPY_START}],
                OTHER: [{"startedAt": self.COPY_START}]}
        roots = {SID: "root", FORK: "root", OTHER: "elsewhere"}
        with patch.object(server, "transcript_of", side_effect=lambda sid: str(paths.get(sid, "/none"))):
            return server.lineage_twins(live, roots, {SID: "docs-writer"})

    def test_a_fork_for_another_task_carries_the_copied_registration_but_holds_nothing(self):
        self.assertEqual(self.twins(""), {})

    def test_a_copy_that_registered_the_name_again_after_it_started_is_a_twin(self):
        twins = self.twins(register_record(FORK, "docs-writer", "2026-12-22T20:31:00Z"))
        self.assertEqual(twins, {"root": {"name": "docs-writer", "keep": FORK, "older": [SID]}})

    def test_a_copy_registering_another_name_is_not_a_twin(self):
        self.assertEqual(self.twins(register_record(FORK, "someone-else", "2026-12-22T20:31:00Z")), {})


class CliTest(Sandboxed):
    """sess slim (the skills CLI) through the HTTP endpoint, with the page's token and no browser origin."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(server, "TOKEN", "fixture-token"))
        self.old_port = server.Handler.port
        self.addCleanup(setattr, server.Handler, "port", self.old_port)
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        server.Handler.port = self.httpd.server_port
        self.addCleanup(self.httpd.server_close)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)
        (self.root / "web.json").write_text(json.dumps(
            {"port": self.httpd.server_port, "token": "fixture-token", "pid": os.getpid()}))
        self.calls = []

        def fake(body):
            self.calls.append(body)
            return {"id": "abc", "sid": SID, "mode": body["mode"], "self": body["caller"] == SID, "ready": False,
                    "agent": "docs-writer", "state": "waiting"}
        self.enterContext(patch.object(server, "api_agent_slim", side_effect=fake))

    def cli(self, *args, sess_dir=None, caller=None):
        env = {**os.environ, "SESS_DIR": str(sess_dir or self.root)}
        env.pop("CLAUDE_CODE_SESSION_ID", None)
        if caller:
            env["CLAUDE_CODE_SESSION_ID"] = caller
        return subprocess.run([sys.executable, str(unittest_sandbox.SKILLS / "sess.py"), "slim", *args],
                              capture_output=True, text=True, env=env, timeout=30)

    def test_queues_a_busy_target_and_names_the_caller(self):
        r = self.cli("docs-writer", "--by", "docs-lead", "--mode", "offload")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("queued a offload slim of docs-writer", r.stdout)
        self.assertEqual(self.calls[0]["target"], "docs-writer")
        self.assertEqual(self.calls[0]["by"], "docs-lead")

    def test_me_is_the_calling_session_and_never_waits(self):
        r = self.cli("me", "--wait", caller=SID)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls[0]["target"], SID)
        self.assertIn("as soon as this turn ends", r.stdout)

    def test_fails_fast_with_exit_3_when_sess_is_not_running(self):
        started = time.monotonic()
        r = self.cli("docs-writer", sess_dir=self.root / "absent")
        self.assertEqual(r.returncode, 3)
        self.assertIn("sess is not running", r.stderr)
        self.assertLess(time.monotonic() - started, 10)

    def test_a_closed_port_also_means_not_running(self):
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        gone = self.root / "gone"
        gone.mkdir()
        (gone / "web.json").write_text(json.dumps({"port": port, "token": "t", "pid": os.getpid()}))
        r = self.cli("docs-writer", sess_dir=gone)
        self.assertEqual(r.returncode, 3, r.stderr)

    def test_a_browser_origin_cannot_use_the_agent_endpoint(self):
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        port = self.httpd.server_port
        request = Request(f"http://127.0.0.1:{port}/agent/slim", data=b"{}", method="POST", headers={
            "Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}", "X-Sess-Token": "fixture-token"})
        with self.assertRaises(HTTPError) as error:
            urlopen(request, timeout=5)
        self.assertEqual(error.exception.code, 403)
        error.exception.close()
        request = Request(f"http://127.0.0.1:{port}/agent/slim", data=b"{}", method="POST", headers={
            "Content-Type": "application/json", "X-Sess-Token": "wrong"})
        with self.assertRaises(HTTPError) as error:
            urlopen(request, timeout=5)
        self.assertEqual(error.exception.code, 403)
        error.exception.close()
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
