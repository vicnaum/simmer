import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import actions
import agent_slim
import server
import slim
import transcript

SID = "11111111-1111-4111-8111-111111111111"
LEAD = "22222222-2222-4222-8222-222222222222"
FORK = "33333333-3333-4333-8333-333333333333"
FORK2 = "44444444-4444-4444-8444-444444444444"


class Sandboxed(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(actions, "SESS", str(self.root)))


def write_chain(root, names):
    """names[0] is the original; each later one is a slim of the one before (a stripper sidecar)."""
    paths = [root / f"{n}.jsonl" for n in names]
    for i, p in enumerate(paths):
        p.write_text("{}\n")
        if i:
            (root / f"{names[i]}.jsonl.stripper.json").write_text(json.dumps({"source": str(paths[i - 1])}))
    return paths


class SlimsBeforeTest(Sandboxed):
    def test_counts_the_sidecar_chain(self):
        paths = write_chain(self.root, ["a", "b", "c", "d"])
        self.assertEqual([slim.slims_before(p) for p in paths], [0, 1, 2, 3])

    def test_a_loop_or_a_broken_sidecar_ends_the_walk(self):
        a, b = write_chain(self.root, ["a", "b"])
        (self.root / "a.jsonl.stripper.json").write_text(json.dumps({"source": str(b)}))
        self.assertEqual(slim.slims_before(b), 2)
        (self.root / "a.jsonl.stripper.json").write_text("not json")
        self.assertEqual(slim.slims_before(b), 1)


def row(sid, ctx, window=1_000_000, **extra):
    return {"cli": "claude", "sid": sid, "running": True, "ctx": ctx, "window": window,
            "model": "claude-opus-5-5", **extra}


class AutoSlimTest(Sandboxed):
    def setUp(self):
        super().setUp()
        self.live = {SID: {"kind": "bg", "jobId": "j1", "status": "busy"},
                     LEAD: {"kind": "bg", "jobId": "j2", "status": "idle"}}
        self.enterContext(patch.object(server, "live", side_effect=lambda: [
            {"sessionId": sid, **rec} for sid, rec in self.live.items()]))
        self.paths = dict(zip((SID, LEAD), write_chain(self.root, [SID, LEAD])))
        self.enterContext(patch.object(server, "transcript_of", side_effect=lambda sid: self.paths.get(sid)))
        self.enterContext(patch.object(server, "distill_work", return_value=None))
        self.estimate = self.enterContext(patch.object(server.slim, "estimate"))
        self.estimate.return_value = {"modes": {"strip": {"ctx": 400_000}, "offload": {"ctx": 300_000}}}
        self.enterContext(patch.object(server.skills_api, "require")).return_value.prices.return_value = (5, 0.5)

    def test_queues_agent_sessions_at_90_percent_once(self):
        rows = [row(SID, 905_000, role="worker"), row(LEAD, 950_000, role="session")]
        queued = server.queue_auto_slims(rows)
        self.assertEqual([(e["sid"], e["mode"], e["by"], e["auto"]) for e in queued],
                         [(SID, "strip", "Simmer at 90%", True)])
        self.assertEqual(server.queue_auto_slims(rows), [])
        entry = agent_slim.waiting()[0]
        agent_slim.update(entry["id"], state="failed", error="x")
        self.assertEqual(server.queue_auto_slims(rows), [], "a failed try is not repeated the same day")

    def test_below_90_percent_or_switched_off_or_not_background_nothing(self):
        self.assertEqual(server.queue_auto_slims([row(SID, 899_000, agent_only=True)]), [])
        server.api_auto_slim({"agents": False})
        self.assertFalse(server.auto_slim_enabled())
        self.assertEqual(server.queue_auto_slims([row(SID, 990_000, agent_only=True)]), [])
        server.api_auto_slim({"agents": True})
        self.live[SID] = {"kind": "interactive", "status": "idle"}
        self.assertEqual(server.queue_auto_slims([row(SID, 990_000, agent_only=True)]), [])
        with self.assertRaises(ValueError):
            server.api_auto_slim({"agents": "no"})

    def test_a_repeat_strip_that_frees_little_removes_the_emptied_calls_too(self):
        self.live = {LEAD: {"kind": "bg", "jobId": "j2", "status": "idle"}}
        self.estimate.return_value = {"modes": {"strip": {"ctx": 800_000}, "offload": {"ctx": 300_000}}, "groups": {"calls": {"tokens": 300_000}, "mail": {"tokens": 500_000}, "hooks": {"tokens": 100_000}}}
        (entry,) = server.queue_auto_slims([row(LEAD, 950_000, agent_only=True)])
        self.assertEqual(entry["mode"], server.slim.AGENT_STRIP)

    def test_a_repeat_strip_that_still_frees_a_quarter_strips(self):
        self.live = {LEAD: {"kind": "bg", "jobId": "j2", "status": "idle"}}
        self.estimate.return_value = {"modes": {"strip": {"ctx": 600_000}, "offload": {"ctx": 300_000}}}
        (entry,) = server.queue_auto_slims([row(LEAD, 950_000, role="worker")])
        self.assertEqual(entry["mode"], "strip")

    def test_no_slim_when_it_would_leave_the_copy_at_90_percent(self):
        # Each slim makes a new session: one that stays at 90% would be slimmed again and again.
        self.estimate.return_value = {"modes": {"strip": {"ctx": 920_000}, "offload": {"ctx": 920_000}}}
        self.assertEqual(server.queue_auto_slims([row(SID, 950_000, role="worker")]), [])
        self.assertEqual(agent_slim.waiting(), [])
        # freeing under 10% is not worth a cold write either
        self.estimate.return_value = {"modes": {"strip": {"ctx": 880_000}, "offload": {"ctx": 880_000}}}
        self.assertEqual(server.queue_auto_slims([row(SID, 905_000, role="worker")]), [])
        # never offload on its own: only the user starts that
        self.estimate.return_value = {"modes": {"strip": {"ctx": 930_000}, "offload": {"ctx": 300_000}}}
        self.assertEqual(server.queue_auto_slims([row(SID, 950_000, role="worker")]), [])
        # no estimate: nothing queued
        self.estimate.side_effect = RuntimeError("stripper failed")
        self.assertEqual(server.queue_auto_slims([row(SID, 950_000, role="worker")]), [])

    def test_strip_not_enough_on_a_first_slim_removes_the_emptied_calls_too(self):
        self.estimate.return_value = {"modes": {"strip": {"ctx": 930_000}, "offload": {"ctx": 300_000}}, "groups": {"calls": {"tokens": 300_000}, "mail": {"tokens": 500_000}, "hooks": {"tokens": 100_000}}}
        (entry,) = server.queue_auto_slims([row(SID, 950_000, role="worker")])
        self.assertEqual(entry["mode"], server.slim.AGENT_STRIP)

    def test_the_divider_reads_the_auto_slim_name(self):
        text = agent_slim.message(server.AUTO_SLIM_BY, 905_000, 400_000, SID)
        self.assertEqual(transcript.slim_note(text), "slimmed by Simmer at 90% · 905k → 400k")
        self.assertRegex(server.AUTO_SLIM_BY, server.SLIM_BY)


class NewerCopyTest(Sandboxed):
    """A closed session that already runs on as a copy is not slimmed again (on 30 Dec 2026 this left two of the same session)."""

    def setUp(self):
        super().setUp()
        self.running = [{"sessionId": FORK}]
        self.enterContext(patch.object(server, "live", side_effect=lambda: self.running))
        self.enterContext(patch.object(server, "extra_transcripts", return_value={}))
        self.view = MagicMock(ids={FORK: SID, SID: SID, FORK2: FORK2}, abandoned=set())
        self.enterContext(patch.object(server, "STORE")).view.return_value = self.view
        self.enterContext(patch.object(server, "distill_guard"))
        self.enterContext(patch.object(server, "resolve_transfer"))

    def test_both_ways_of_the_page_refuse_and_change_nothing(self):
        with patch.object(server, "restart_slim") as restart, patch.object(server, "slim_into_fork") as fork, \
                patch.object(server, "transcript_of", return_value="/x.jsonl"), patch.object(server.skills_api, "require"):
            for call in (server.api_slim_restart, server.api_resume):
                with self.assertRaisesRegex(ValueError, FORK[:8]):
                    call({"sid": SID, "slim": "strip", "keep": 10})
            restart.assert_not_called()
            fork.assert_not_called()

    def test_running_sessions_and_sessions_of_their_own_are_no_newer_copy(self):
        self.assertEqual(server.newer_copy(SID), FORK)
        self.running = [{"sessionId": FORK2}]           # a fork the user made: its own branch
        self.assertIsNone(server.newer_copy(SID))
        self.running = [{"sessionId": SID}, {"sessionId": FORK}]
        self.assertIsNone(server.newer_copy(SID))       # still running itself: slimming it is right
        self.running = [{"sessionId": FORK}]
        self.view.abandoned = {FORK}
        self.assertIsNone(server.newer_copy(SID))


class DuplicateForkTest(Sandboxed):
    def setUp(self):
        super().setUp()
        self.paths = {FORK: self.root / f"{FORK}.jsonl", FORK2: self.root / f"{FORK2}.jsonl"}
        for p in self.paths.values():
            p.write_text('{"type":"user"}\n')
        self.enterContext(patch.object(server, "transcript_of", side_effect=lambda sid: self.paths.get(sid)))
        self.enterContext(patch.object(server.outbox, "for_session", return_value=[]))
        self.enterContext(patch.object(server, "session_dialog", return_value=False))
        self.live = {}
        self.enterContext(patch.object(server, "live_rec", side_effect=lambda sid: self.live.get(sid)))
        self.stop = self.enterContext(patch.object(server, "stop_claude"))
        self.store = MagicMock()
        self.enterContext(patch.object(server.skills_api, "require")).return_value.STORE = self.store
        server._recent_slims.clear()

    def test_an_unused_first_fork_is_stopped_and_archived(self):
        self.assertEqual(server.remember_slim_fork(SID, FORK, self.paths[FORK]), [])
        self.live[FORK] = {"kind": "bg", "jobId": "j", "status": "idle"}
        self.assertEqual(server.remember_slim_fork(SID, FORK2, self.paths[FORK2]), [FORK])
        self.stop.assert_called_once_with(FORK, "j")
        self.store.stage_account_copy.assert_called_once_with(FORK)
        self.store.set_state.assert_called_once_with("done", key=FORK)

    def test_a_used_or_busy_or_old_fork_stays(self):
        server.remember_slim_fork(SID, FORK, self.paths[FORK])
        with self.paths[FORK].open("a") as f:
            f.write('{"type":"user","message":{"content":"hi"}}\n')
        self.assertEqual(server.remember_slim_fork(SID, FORK2, self.paths[FORK2]), [])
        server._recent_slims.clear()
        server.remember_slim_fork(SID, FORK2, self.paths[FORK2])
        self.live[FORK2] = {"kind": "bg", "jobId": "j", "status": "busy"}
        self.assertEqual(server.remember_slim_fork(SID, FORK, self.paths[FORK]), [])
        server._recent_slims.clear()
        self.live.clear()
        with patch.object(server.time, "time", return_value=time.time() - server.DUPLICATE_SLIM_S - 5):
            server.remember_slim_fork(SID, FORK2, self.paths[FORK2])
        self.assertEqual(server.remember_slim_fork(SID, FORK, self.paths[FORK]), [])
        self.store.set_state.assert_not_called()

    def test_metadata_written_on_resume_does_not_count_as_a_message(self):
        server.remember_slim_fork(SID, FORK, self.paths[FORK])
        with self.paths[FORK].open("a") as f:
            f.write('{"type":"custom-title","customTitle":"x"}\n')
        self.assertEqual(server.remember_slim_fork(SID, FORK2, self.paths[FORK2]), [FORK])


if __name__ == "__main__":
    unittest.main()
