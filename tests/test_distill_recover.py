"""Smart distill: summaries kept on disk, Recover after 'Prompt is too long', Apply from saved summaries."""
import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import server
import transcript

SID = "11111111-1111-4111-8111-111111111111"
FORK = "22222222-2222-4222-8222-222222222222"
TURNS = 12      # the real case: 11 eras summarized by subagents, then the recent part kept


def conversation(folder, turns=TURNS, *, error=False):
    """A transcript of `turns` user/assistant turns, optionally ending in Claude's 'Prompt is too long'."""
    path = Path(folder) / f"{SID}.jsonl"
    records, parent = [], None
    for i in range(turns):
        for role, text in (("user", f"Turn {i} question: decide item {i}"), ("assistant", f"Answer {i}")):
            uid = f"u{len(records)}"
            records.append({"type": role, "uuid": uid, "parentUuid": parent, "sessionId": SID,
                            "timestamp": "2026-12-25T12:00:00Z",
                            "message": {"role": role, "content": [{"type": "text", "text": text}]}})
            parent = uid
    if error:
        records.append({"type": "user", "uuid": "kick", "parentUuid": parent, "sessionId": SID,
                        "message": {"role": "user", "content": "[sess distill abc] Read the request."}})
        records.append({"type": "assistant", "uuid": "err", "parentUuid": "kick", "sessionId": SID,
                        "isApiErrorMessage": True,
                        "message": {"model": "<synthetic>", "role": "assistant",
                                    "content": [{"type": "text", "text": "Prompt is too long"}]}})
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    return path


def make_work(folder, path, turns=TURNS):
    end = transcript.distill_snapshot(path, None)[0] if turns else 0
    size = server.slim.size_map(path, end)
    return {"id": "a" * 32, "sid": SID, "branch": SID, "size": size, "end": end, "ctx": 500_000,
            "cwd": str(folder), "directory": str(folder), "title": "scratch-distill-recover",
            "summaries": str(Path(folder) / ".scratch" / "sess-distill-aaaaaaaaaaaa"), "tag": "[sess distill abc]",
            "goal": "Keep every decision.", "mode": "session", "actor": SID, "job": "job1", "actor_start": 1.0,
            "path": str(path), "model": "claude-opus-5-5", "kickoff": "Read the request.", "error": ""}


def write_summaries(work, count, *, keep_tail=True):
    """One file per era, as the distill request now asks: header, topic, decision, blank line, summary."""
    rows = work["size"]["turns"]
    folder = Path(work["summaries"])
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        row = rows[i]
        (folder / f"{i + 1:02}.md").write_text(
            f"## {row['id']}..{row['last_id']}\ntopic: Era {i + 1}\ndecision: summarize\n\n"
            f"- 25 Dec - The user decided item {i}: \"decide item {i}\"\n")
    if keep_tail:
        last = rows[-1]
        (folder / f"{len(rows):02}.md").write_text(
            f"## {rows[count]['id']}..{last['last_id']}\ntopic: Recent work\ndecision: keep\n")
    return folder


class PreventionTest(unittest.TestCase):
    def test_request_keeps_summaries_on_disk_and_assembles_by_reference_in_every_mode(self):
        with tempfile.TemporaryDirectory() as folder:
            work = make_work(folder, conversation(folder))
            for mode in ("session", "fork", "fresh"):
                request = server.distill_request({**work, "mode": mode, "parts": [], "read_limit": 1}, None)
                self.assertEqual(request["summaries_dir"], work["summaries"])
                text = request["instructions"]
                self.assertIn("summaries_dir", text)
                self.assertIn("Never read these files back into your own context", text)
                self.assertIn("with a script", text)
                self.assertIn("Assemble the plan by file reference", text)
                self.assertIn("set the plan's inline_file to summaries_dir", text)

    def test_begin_gives_each_discussion_its_own_summaries_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "sess" / "distill"
            root.mkdir(parents=True)
            path = conversation(folder)
            end = transcript.distill_snapshot(path)[0]
            quote = {"choices": {"fresh": {"cost": 0.1}}, "window": 1_000_000, "free": 900_000, "space": "ok",
                     "ctx": 1000}
            with (patch.object(server.actions, "SESS", str(Path(folder) / "sess")),
                  patch.object(server, "distill_options", return_value=quote),
                  patch.object(server, "head_facts", return_value={"cwd": folder}),
                  patch.object(server.actions, "session_folder", side_effect=lambda sid, cwd: cwd),
                  patch.object(server, "resume_title", return_value="scratch-distill-recover"),
                  patch.object(server, "live_rec", return_value=None),
                  patch.object(server, "with_workspace_retry", lambda cwd, fn, owned: fn()),
                  patch.object(server.actions, "session_permission", return_value="default"),
                  patch.object(server.actions, "launch_distiller", return_value={"sid": FORK, "job": "j"}),
                  patch.object(server.actions.DIALOGS, "bump")):
                result = server.distill_begin(SID, str(path), None, {"model": "claude-opus-5-5"}, SID, root,
                                              {"mode": "fresh", "goal": "g", "cost": 1})
            work = json.loads((root / f"{SID}.work.json").read_text())
            request = json.loads((root / f"{result['work']}.request.json").read_text())
        self.assertEqual(work["summaries"], str(Path(folder) / ".scratch" / f"sess-distill-{result['work'][:12]}"))
        self.assertEqual(request["summaries_dir"], work["summaries"])

    def test_plan_by_file_reference_takes_each_summary_from_its_file_once(self):
        with tempfile.TemporaryDirectory() as folder:
            work = make_work(folder, conversation(folder))
            summaries = write_summaries(work, 11)
            rows = work["size"]["turns"]
            raw = {"work": work["id"], "finalized": "tok", "rules": [], "inline_file": str(summaries),
                   "epochs": [{"first_id": r["id"], "last_id": r["last_id"], "topic": f"Era {i}",
                               "decision": "summarize", "summary": ""} for i, r in enumerate(rows[:11])]
                   + [{"first_id": rows[11]["id"], "last_id": rows[11]["last_id"], "topic": "Recent",
                       "decision": "keep"}]}
            plan = server.slim.distill_plan(raw, work, final="tok")
            self.assertEqual(plan["epochs"][3]["summary"], '- 25 Dec - The user decided item 3: "decide item 3"')
            self.assertNotIn("topic:", plan["epochs"][3]["summary"])
            # sess stores this expanded plan and reads it back at Apply: the files are not added a second time
            again = server.slim.distill_plan({**plan, "work": work["id"]}, work, final="tok")
            self.assertEqual(again["epochs"][3]["summary"], plan["epochs"][3]["summary"])
            # an empty summary with no file is still refused at finalize
            (summaries / "04.md").unlink()
            with self.assertRaisesRegex(ValueError, "missing its final summary"):
                server.slim.distill_plan(raw, work, final="tok")


class SavedPlanTest(unittest.TestCase):
    def test_real_case_eleven_summaries_make_a_complete_plan(self):
        with tempfile.TemporaryDirectory() as folder:
            work = make_work(folder, conversation(folder, error=True))
            write_summaries(work, 11)
            Path(work["summaries"], "rules.md").write_text("Rules\n- Take decisions only from my own prompts\n")
            plan = server.slim.saved_plan(work["summaries"], work, "tok")
            self.assertEqual([e["decision"] for e in plan["epochs"]], ["summarize"] * 11 + ["keep"])
            self.assertEqual(plan["finalized"], "tok")
            self.assertEqual(plan["rules"], ["Take decisions only from my own prompts"])
            self.assertIn("decide item 10", plan["epochs"][10]["summary"])

    def test_missing_era_is_refused_with_the_turn_it_needs(self):
        with tempfile.TemporaryDirectory() as folder:
            work = make_work(folder, conversation(folder))
            summaries = write_summaries(work, 11)
            (summaries / "05.md").unlink()
            with self.assertRaisesRegex(ValueError, r"incomplete: The next epoch must start with " +
                                        work["size"]["turns"][4]["id"]):
                server.slim.saved_plan(summaries, work, "tok")

    def test_folder_without_summaries_and_plan_file_are_explained(self):
        with tempfile.TemporaryDirectory() as folder:
            work = make_work(folder, conversation(folder))
            with self.assertRaisesRegex(ValueError, "does not exist"):
                server.slim.saved_plan(work["summaries"], work, "tok")
            Path(work["summaries"]).mkdir(parents=True)
            Path(work["summaries"], "E1.md").write_text("**Decisions of the user.**\n- something\n")
            with self.assertRaisesRegex(ValueError, "expected plan.json"):
                server.slim.saved_plan(work["summaries"], work, "tok")
            Path(work["summaries"], "plan.json").write_text("{not json")
            with self.assertRaisesRegex(ValueError, "not valid JSON"):
                server.slim.saved_plan(work["summaries"], work, "tok")

    def test_plan_file_with_inline_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            work = make_work(folder, conversation(folder))
            summaries = write_summaries(work, 11)
            rows = work["size"]["turns"]
            (summaries / "plan.json").write_text(json.dumps({
                "work": "whatever", "rules": ["r"], "inline_file": str(summaries),
                "epochs": [{"first_id": rows[0]["id"], "last_id": rows[10]["last_id"], "topic": "Old",
                            "decision": "drop"},
                           {"first_id": rows[11]["id"], "last_id": rows[11]["last_id"], "topic": "New",
                            "decision": "keep"}]}))
            plan = server.slim.saved_plan(summaries, work, "tok")
            self.assertEqual([e["decision"] for e in plan["epochs"]], ["drop", "keep"])

    def test_status_reports_saved_summaries_and_caches_until_they_change(self):
        with tempfile.TemporaryDirectory() as folder:
            work = make_work(folder, conversation(folder))
            self.assertIsNone(server.distill_saved_status(work))
            summaries = write_summaries(work, 10, keep_tail=False)
            status = server.distill_saved_status(work)
            self.assertFalse(status["ready"])
            self.assertIn("must cover every turn", status["reason"])
            with patch.object(server.slim, "saved_plan") as build:
                server.distill_saved_status(work)
            build.assert_not_called()
            write_summaries(work, 11)
            self.assertTrue(server.distill_saved_status(work)["ready"])
            self.assertEqual(server.distill_saved_status(work)["folder"], str(summaries))


class ApplySavedTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        patcher = patch.object(server.actions, "SESS", str(self.root / "sess"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temp.cleanup)
        (self.root / "sess" / "distill").mkdir(parents=True)
        self.path = conversation(self.root, error=True)
        self.work = make_work(self.root, self.path)
        self.work.update(discussion_after=self.path.stat().st_size - 400, source_after=0)

    def test_apply_saved_publishes_the_disk_plan_without_the_distiller(self):
        work = self.work
        write_summaries(work, 11)
        server.distill_save(work)
        with (patch.object(server, "live_rec", return_value={"status": "idle", "jobId": "job1", "_proc_start": 1.0}),
              patch.object(server, "session_dialog", return_value=None),
              patch.object(server, "transcript_of", return_value=str(self.path)),
              patch.object(server, "distill_worker") as worker):
            self.assertEqual(server.distill_apply_saved(work), {"ok": True})
        worker.assert_called_once()
        saved = server.distill_work(SID)
        self.assertEqual((saved["phase"], saved["saved"]), ("finalizing", True))
        stored = json.loads(server.distill_file(SID, "plan.json").read_text())
        self.assertEqual(stored["finalized"], saved["finalize"])
        # The worker publishes it even though the distiller's last turn is 'Prompt is too long'.
        with (patch.object(server, "transcript_of", return_value=str(self.path)),
              patch.object(server.time, "sleep"),
              patch.object(server, "distill_actor", side_effect=AssertionError("distiller not needed")),
              patch.object(server, "distill_publish") as publish):
            server.distill_finish(SID, work["id"], saved["finalize"])
        plan = publish.call_args.args[1]
        self.assertEqual(len(plan["epochs"]), 12)
        self.assertIn("decide item 0", plan["epochs"][0]["summary"])
        self.assertEqual(plan["epochs"][0]["summary"].count("decide item 0"), 1)

    def test_apply_saved_refuses_incomplete_summaries_and_a_busy_distiller(self):
        work = self.work
        write_summaries(work, 9, keep_tail=False)
        server.distill_save(work)
        with (patch.object(server, "live_rec", return_value={"status": "idle"}),
              patch.object(server, "session_dialog", return_value=None),
              patch.object(server, "distill_worker") as worker):
            with self.assertRaisesRegex(ValueError, "incomplete"):
                server.distill_apply_saved(work)
        worker.assert_not_called()
        self.assertFalse(server.distill_work(SID).get("phase"))
        with patch.object(server, "live_rec", return_value={"status": "busy"}):
            with self.assertRaisesRegex(ValueError, "Wait until the distiller is idle"):
                server.distill_apply_saved(work)


class RecoverBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        patcher = patch.object(server.actions, "SESS", str(self.root / "sess"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temp.cleanup)
        (self.root / "sess" / "distill").mkdir(parents=True)
        self.path = conversation(self.root, error=True)
        self.work = make_work(self.root, self.path)
        self.work.update(discussion_after=self.path.stat().st_size - 400, source_after=100)
        self.stripped = self.root / f"{FORK}.jsonl"
        self.stripped.write_text(self.path.read_text())
        server.distill_save(self.work)
        self.live = {SID: {"status": "idle", "jobId": "job1", "_proc_start": 1.0}}

    def launcher(self, **kw):
        """A launch that starts the copy, as Claude does."""
        def launch(*args, **kwargs):
            self.live[FORK] = {"status": "idle", "jobId": "job2", "_proc_start": 2.0}
            return {"sid": FORK, "job": "job2"}
        return Mock(side_effect=launch, **kw)

    def patches(self, launch):
        return (patch.object(server, "live_rec", side_effect=lambda sid: self.live.get(sid)),
                patch.object(server, "session_dialog", return_value=None),
                patch.object(server, "transcript_of", side_effect=lambda sid: str(self.path) if sid == SID
                             else str(self.stripped)),
                patch.object(server, "scan", return_value={"ctx": 100, "model": "claude-opus-5-5"}),
                patch.object(server.skills_api, "require", return_value=SimpleNamespace(
                    strip_all=Mock(return_value={"fork": FORK, "path": str(self.stripped)}))),
                patch.object(server.actions, "launch_distiller", launch),
                patch.object(server.actions, "remember_distiller"),
                patch.object(server, "with_workspace_retry", lambda cwd, fn, owned: fn()),
                patch.object(server, "head_facts", return_value={"cwd": str(self.root)}),
                patch.object(server.actions, "session_permission", return_value="acceptEdits"),
                patch.object(server, "stop_claude"),
                patch.object(server, "send_and_verify", side_effect=AssertionError("nothing is typed")),
                patch.object(server.driver, "rewind_last"),
                patch.object(server.driver, "transcript_end", return_value=(1, 2, 9999)))

    def run_patched(self, launch, fn):
        ps = self.patches(launch)
        for p in ps:
            p.start()
        try:
            return fn()
        finally:
            for p in reversed(ps):
                p.stop()



class RecoverTest(RecoverBase):
    def test_status_offers_recover_after_prompt_too_long(self):
        self.assertTrue(server.distill_has_context_error(str(self.path), start=self.work["discussion_after"]))
        rec = self.live[SID]
        self.assertTrue(server.distill_recoverable(self.work, rec, str(self.path), True))
        self.assertFalse(server.distill_recoverable(self.work, {"status": "busy"}, str(self.path), True))
        self.assertFalse(server.distill_recoverable({**self.work, "phase": "finalizing"}, rec, str(self.path), True))
        with patch.object(server, "scan", return_value={"ctx": 960_000, "model": "claude-opus-5-5"}):
            self.assertTrue(server.distill_recoverable(self.work, rec, str(self.path), False))
        with patch.object(server, "scan", return_value={"ctx": 900_000, "model": "claude-opus-5-5"}):
            self.assertFalse(server.distill_recoverable(self.work, rec, str(self.path), False))

    def test_in_session_recover_moves_the_discussion_to_a_slimmed_copy_once(self):
        launch = self.launcher()
        self.work["rewind_original"] = False
        server.distill_save(self.work)
        self.run_patched(launch, lambda: server.distill_recover(self.work))
        args, kwargs = launch.call_args
        self.assertEqual(kwargs["resume"], FORK)
        self.assertEqual(args[0], SID)
        message = args[5]
        self.assertTrue(message.startswith(self.work["tag"] + " " + server.DISTILL_RECOVER))
        self.assertIn(self.work["summaries"], message)
        self.assertIn("by file reference", message)
        work = server.distill_work(SID)
        self.assertEqual((work["mode"], work["actor"], work["job"]), ("fork", FORK, "job2"))
        self.assertEqual((work["discussion_after"], work["source_after"]), (0, 9999))
        self.assertNotIn("cleaned", work)
        self.assertNotIn("recovering", work)
        self.assertEqual(work["goal"], "Keep every decision.")
        history = server.distill_history(SID)
        self.assertEqual([h["outcome"] for h in history], ["recovered"])
        # A second click finds nothing to recover: the new copy has no context error and room to spare.
        with self.assertRaisesRegex(ValueError, "Recover is for"):
            self.run_patched(launch, lambda: server.distill_recover(server.distill_work(SID)))
        self.assertEqual(launch.call_count, 1)

    def test_in_session_recover_rewinds_the_main_session_when_chosen(self):
        text = self.path.read_text()
        kickoff = len(text[:text.index('"uuid": "kick"')].rsplit("\n", 1)[0]) + 1
        self.work.update(rewind_original=True, source_after=kickoff)
        server.distill_save(self.work)
        launch = self.launcher()
        ps = self.patches(launch)
        for p in ps:
            p.start()
        try:
            server.distill_recover(self.work)
            rewind = server.driver.rewind_last.call_args
        finally:
            for p in reversed(ps):
                p.stop()
        self.assertEqual(rewind.args[:3], (SID, "job1", "[sess distill abc] Read the request."))
        self.assertEqual(rewind.kwargs["steps"], 1)
        self.assertTrue(server.distill_file(SID, "rewound.json").is_file())
        self.assertEqual(server.distill_work(SID)["mode"], "fork")

    def test_in_session_recover_never_stops_the_main_session(self):
        launch = self.launcher()
        stops = []
        ps = self.patches(launch)
        for p in ps:
            p.start()
        try:
            server.stop_claude.side_effect = lambda sid, job: stops.append(sid)
            server.distill_recover({**self.work, "rewind_original": False})
        finally:
            for p in reversed(ps):
                p.stop()
        self.assertEqual(stops, [])

    def test_separate_distiller_is_stopped_after_its_copy_starts(self):
        other = "33333333-3333-4333-8333-333333333333"
        self.live[other] = {"status": "idle", "jobId": "job0", "_proc_start": 0.5}
        self.work.update(mode="fresh", actor=other, job="job0", actor_start=0.5, discussion_after=0)
        server.distill_save(self.work)
        launch = self.launcher()
        stops = []
        ps = self.patches(launch)
        for p in ps:
            p.start()
        try:
            server.transcript_of.side_effect = lambda sid: str(self.path)
            server.stop_claude.side_effect = lambda sid, job: stops.append((sid, job))
            server.distill_recover(self.work)
        finally:
            for p in reversed(ps):
                p.stop()
        self.assertEqual(stops, [(other, "job0")])
        self.assertEqual(launch.call_args.args[4], server.slim.DISTILL_SONNET)
        work = server.distill_work(SID)
        self.assertEqual((work["mode"], work["actor"]), ("fresh", FORK))

    def test_failed_launch_can_be_retried_without_a_second_strip_or_cancelled(self):
        launch = Mock(side_effect=ValueError("claude exited 1"))
        self.work["rewind_original"] = False
        with self.assertRaisesRegex(ValueError, "exited"):
            self.run_patched(launch, lambda: server.distill_recover(self.work))
        work = server.distill_work(SID)
        self.assertEqual(work["recovering"]["fork"], FORK)
        self.assertTrue(work["cleaned"])
        self.assertTrue(server.distill_recoverable(work, None, str(self.path), False))
        strips = []
        launch = self.launcher()
        ps = self.patches(launch)
        for p in ps:
            p.start()
        try:
            server.skills_api.require.return_value.strip_all.side_effect = lambda path: strips.append(path)
            server.distill_recover(work)
        finally:
            for p in reversed(ps):
                p.stop()
        self.assertEqual(strips, [])
        self.assertEqual(server.distill_work(SID)["actor"], FORK)

    def test_cancel_of_a_half_done_recover_removes_the_unstarted_copy(self):
        note = Path(str(self.stripped) + ".stripper.json")
        note.write_text("{}")
        work = {**self.work, "recovering": {"fork": FORK, "path": str(self.stripped)}}
        with patch.object(server.actions.DIALOGS, "bump"):
            server.distill_remove_work(work)
        self.assertFalse(self.stripped.exists())
        self.assertFalse(note.exists())
        self.assertTrue(self.path.exists())


class ReviveTest(unittest.TestCase):
    """A real case: the panel showed 'Prompt is too long', the user rewound and resent the request by hand, sess
    recorded the distill as cancelled, and the session then wrote a valid plan in the main conversation."""
    WORK = "ae903896d609450fb69b07d9a52b487c"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        patcher = patch.object(server.actions, "SESS", str(self.root / "sess"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temp.cleanup)
        (self.root / "sess" / "distill").mkdir(parents=True)
        self.path = conversation(self.root)
        self.start = self.path.stat().st_size
        self.rows = server.slim.size_map(self.path, self.start)["turns"]
        tag = f"[sess distill {self.WORK[:12]}]"
        self.append([
            {"type": "user", "uuid": "k1", "parentUuid": f"u{2 * TURNS - 1}",
             "message": {"role": "user", "content": f"{tag} Read the request. Summarize only."}},
            {"type": "assistant", "uuid": "k2", "parentUuid": "k1", "isApiErrorMessage": True,
             "message": {"model": "<synthetic>", "role": "assistant",
                         "content": [{"type": "text", "text": "Prompt is too long"}]}},
            # rewound in the terminal and resent by hand: a new branch from the same parent
            {"type": "user", "uuid": "k3", "parentUuid": f"u{2 * TURNS - 1}",
             "message": {"role": "user", "content": f"{tag} Read the request. Summarize only."}}])
        summaries = Path(self.root, "site", ".scratch", "distill-paper")
        summaries.mkdir(parents=True)
        (summaries / "inline.md").write_text("".join(
            f"## {r['id']}..{r['last_id']}\n- The user decided item {i}: \"decide item {i}\"\n\n"
            for i, r in enumerate(self.rows[:11])))
        self.plan = {"work": self.WORK, "finalized": None, "rules": ["Only my own prompts"],
                     "inline_file": str(summaries / "inline.md"),
                     "epochs": [{"first_id": r["id"], "last_id": r["last_id"], "topic": f"Era {i + 1}",
                                 "decision": "summarize", "summary": ""} for i, r in enumerate(self.rows[:11])]
                     + [{"first_id": self.rows[11]["id"], "last_id": self.rows[11]["last_id"],
                         "topic": "Recent", "decision": "keep"}]}
        self.append([{"type": "assistant", "uuid": "k4", "parentUuid": "k3", "message": {
            "role": "assistant", "content": [{"type": "text", "text":
                "Here is the plan.\n```sess-distill-plan\n" + json.dumps(self.plan) + "\n```\nDone."}]}}])
        st = self.path.stat()
        server.distill_file(SID, "history.json").write_text(json.dumps([{
            "id": self.WORK, "start": self.start, "end": st.st_size, "file": [st.st_dev, st.st_ino],
            "goal": "Keep every decision.", "outcome": "cancelled", "at": 1.0, "context": None, "rewound": False}]))
        server.distill_file(SID, f"discussion-{self.WORK}.json").write_text(json.dumps({
            "rows": [], "start": self.start, "end": st.st_size, "file": [st.st_dev, st.st_ino], "plan": None}))
        rec = {"status": "idle", "jobId": "job1", "_proc_start": 1.0, "pid": 5, "kind": "bg", "cwd": str(self.root)}
        for p in (patch.object(server, "transcript_of", return_value=str(self.path)),
                  patch.object(server, "live_rec", return_value=rec),
                  patch.object(server, "session_dialog", return_value=None),
                  patch.object(server, "distill_branch", return_value=SID),
                  patch.object(server, "scan", return_value={"ctx": 900_000, "model": "claude-opus-5-5",
                                                             "pending": False}),
                  patch.object(server.outbox, "for_session", return_value=[]),
                  patch.object(server, "resume_title", return_value="scratch-distill-revive"),
                  patch.object(server.actions, "session_folder", side_effect=lambda sid, cwd: cwd)):
            p.start()
            self.addCleanup(p.stop)

    def append(self, records):
        with self.path.open("a") as f:
            for r in records:
                f.write(json.dumps({"sessionId": SID, **r}) + "\n")

    def test_plan_written_after_cancel_is_offered_and_applied_through_the_normal_worker(self):
        status = server.distill_revive_status(SID, self.WORK)
        self.assertTrue(status["ready"], status["reason"])
        self.assertEqual(status["epochs"], 12)
        with patch.object(server, "distill_worker") as worker:
            self.assertEqual(server.api_distill({"sid": SID, "work": self.WORK, "action": "revive"}), {"ok": True})
        worker.assert_called_once()
        work = server.distill_work(SID)
        self.assertEqual((work["phase"], work["mode"], work["actor"]), ("finalizing", "session", SID))
        self.assertEqual((work["end"], work["leaf"]), (self.start, f"u{2 * TURNS - 1}"))
        self.assertTrue(work["cleaned"] and work["revived"])
        with (patch.object(server.time, "sleep"), patch.object(server, "distill_publish") as publish):
            server.distill_finish(SID, self.WORK, work["finalize"])
        plan = publish.call_args.args[1]
        self.assertEqual([e["decision"] for e in plan["epochs"]], ["summarize"] * 11 + ["keep"])
        self.assertEqual(plan["epochs"][2]["summary"], '- The user decided item 2: "decide item 2"')
        self.assertEqual(plan["rules"], ["Only my own prompts"])

    def test_publish_of_a_revived_plan_builds_the_fork_from_the_snapshot_and_records_applied(self):
        with patch.object(server, "distill_worker"):
            server.distill_revive(SID, self.WORK)
        work = server.distill_work(SID)
        received, _ = server.distill_read_plan(work)
        plan = server.slim.distill_plan({**received, "work": work["id"]}, work, final=work["finalize"])
        with (patch.object(server, "stop_claude") as stop,
              patch.object(server, "resume_fork", return_value={"sid": "forked"}),
              patch.object(server.claude_profiles, "inherit"),
              patch.object(server.actions, "remember_permission"),
              patch.object(server.skills_api, "require", return_value=SimpleNamespace(
                  STORE=SimpleNamespace(link_continuation=Mock()), _stripper=server.skills_api.require()._stripper)),
              patch.object(server, "move_keepalive"),
              patch.object(server.actions.DIALOGS, "bump")):
            server.live_rec.side_effect = [server.live_rec.return_value] * 3 + [None] * 10
            done = server.distill_publish(work, plan)
        stop.assert_called_once_with(SID, "job1")
        self.assertEqual(done["fork"], "forked")
        history = server.distill_history(SID)
        self.assertEqual([h["outcome"] for h in history], ["applied"])
        self.assertIsNone(server.distill_work(SID))
        staged = [f for f in self.path.parent.glob("*.jsonl") if f != self.path]
        self.assertEqual(len(staged), 1)
        text = staged[0].read_text()
        self.assertIn('decide item 5', text)
        self.assertIn("Turn 11 question", text)
        self.assertNotIn("Prompt is too long", text)
        self.assertNotIn("Here is the plan", text)

    def test_refused_when_the_session_moved_on_or_the_plan_is_for_another_distill(self):
        self.append([{"type": "user", "uuid": "k5", "parentUuid": "k4",
                      "message": {"role": "user", "content": "Now edit the abstract"}}])
        status = server.distill_revive_status(SID, self.WORK)
        self.assertFalse(status["ready"])
        self.assertIn("received a message after its plan", status["reason"])
        other = "b" * 32
        history = json.loads(server.distill_file(SID, "history.json").read_text())
        history[0]["id"] = other
        server.distill_file(SID, "history.json").write_text(json.dumps(history))
        server.distill_file(SID, f"discussion-{other}.json").write_text("{}")
        self.assertIn("could not be found", server.distill_revive_status(SID, other)["reason"])
        self.assertIn("No cancelled", server.distill_revive_status(SID, self.WORK)["reason"])

    def test_refused_when_real_work_happened_between_cancel_and_resend(self):
        # cancel, do real work on the main conversation, then resend the request and get a plan
        tag = f"[sess distill {self.WORK[:12]}]"
        self.append([
            {"type": "user", "uuid": "w1", "parentUuid": f"u{2 * TURNS - 1}",
             "message": {"role": "user", "content": "Fix the figure caption"}},
            {"type": "assistant", "uuid": "w2", "parentUuid": "w1",
             "message": {"role": "assistant", "content": [{"type": "text", "text": "Fixed."}]}},
            {"type": "user", "uuid": "w3", "parentUuid": "w2",
             "message": {"role": "user", "content": f"{tag} Read the request. Summarize only."}},
            {"type": "assistant", "uuid": "w4", "parentUuid": "w3", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "```sess-distill-plan\n" + json.dumps(self.plan) + "\n```"}]}}])
        status = server.distill_revive_status(SID, self.WORK)
        self.assertFalse(status["ready"])
        self.assertIn("did other work before writing the plan ('Fix the figure caption')", status["reason"])

    def test_revive_refuses_when_the_branch_has_another_discussion(self):
        other = server.distill_file("55555555-5555-4555-8555-555555555555", "work.json")
        other.write_text(json.dumps({"branch": SID, "id": "c" * 32}))
        with self.assertRaisesRegex(ValueError, "already has a Smart distill"):
            server.distill_revive(SID, self.WORK)
        self.assertFalse(server.distill_file(SID, "plan.json").exists())

    def test_refused_when_a_summary_is_missing(self):
        inline = Path(self.plan["inline_file"])
        inline.write_text(inline.read_text().split("## " + self.rows[10]["id"])[0])
        status = server.distill_revive_status(SID, self.WORK)
        self.assertFalse(status["ready"])
        self.assertIn(f"{self.rows[10]['id']} is missing its final summary", status["reason"])

    def test_retried_apply_republishes_and_never_messages_the_main_session(self):
        with patch.object(server, "distill_worker"):
            server.distill_revive(SID, self.WORK)
        work = server.distill_work(SID)
        work.update(phase=None, error="The original has not stopped yet.")
        server.distill_save(work)
        with (patch.object(server, "distill_worker") as worker,
              patch.object(server, "distill_send", side_effect=AssertionError("no message to the main session"))):
            server.api_distill({"sid": SID, "work": self.WORK, "action": "apply"})
        worker.assert_called_once()
        self.assertEqual(server.distill_work(SID)["phase"], "finalizing")


class ReviewFixesTest(RecoverBase):
    def test_copy_is_no_continuation_of_the_main_session(self):
        """Real stripper and real branch rules: the copy never becomes the main session's current transcript."""
        import sess_branches
        stripped = server.skills_api.require().strip_all(str(self.path))
        copy, note = Path(stripped["path"]), Path(stripped["path"] + ".stripper.json")

        def heads(live=(SID,)):
            # as sess builds its rows: abandoned copies are left out, then the branch's head is chosen
            facts = sess_branches.transcript_facts((), (str(self.path), str(copy)), claude_home=self.root)
            ids, _, _, abandoned = sess_branches.branch_ids(facts, live=live)
            members = [sid for sid in facts if ids.get(sid) == ids[SID] and sid not in abandoned]
            return sess_branches.branch_heads(members, facts, live=live)

        self.assertTrue(note.is_file())
        self.assertEqual(heads(), copy.stem)      # what the stripper's note alone would do
        calls = []
        launch = Mock(side_effect=lambda *a, **k: (calls.append(("launch",)), {"sid": copy.stem, "job": "job2"})[1])
        ps = self.patches(launch)
        for p in ps:
            p.start()
        try:
            server.skills_api.require.return_value.strip_all.return_value = stripped
            server.actions.remember_distiller.side_effect = lambda *a: calls.append(("hidden", note.exists()))
            server.distill_recover({**self.work, "rewind_original": False})
        finally:
            for p in reversed(ps):
                p.stop()
        self.assertEqual(calls, [("hidden", False), ("launch",)])
        self.assertFalse(note.exists())
        self.assertEqual(heads(), SID)                       # before it runs, or after a failed launch
        self.assertEqual(heads(live=(SID, copy.stem)), SID)   # while it runs as the distiller

    def test_no_distill_text_is_typed_into_a_session_whose_discussion_closed(self):
        for state in ({"recovering": {"fork": FORK, "path": "x"}}, {"revived": True}, {"cleaned": True}):
            with patch.object(server, "send_and_verify") as send:
                with self.assertRaisesRegex(ValueError, "no distiller to message"):
                    server.distill_send({**self.work, **state}, "hello")
            send.assert_not_called()
        work = {**self.work, "recovering": {"fork": FORK, "path": "x", "source_cleaned": True}}
        server.distill_save(work)
        with self.assertRaisesRegex(ValueError, "half way"):
            server.api_distill({"sid": SID, "work": work["id"], "action": "apply"})
        with self.assertRaisesRegex(ValueError, "half way"):
            server.distill_restart_fresh(work, {})

    def test_old_distiller_that_will_not_stop_never_causes_a_second_launch(self):
        other = "33333333-3333-4333-8333-333333333333"
        self.live[other] = {"status": "idle", "jobId": "job0", "_proc_start": 0.5}
        self.work.update(mode="fork", actor=other, job="job0", actor_start=0.5, discussion_after=0)
        server.distill_save(self.work)
        launch = self.launcher()
        ps = self.patches(launch)
        for p in ps:
            p.start()
        try:
            server.transcript_of.side_effect = lambda sid: str(self.path) if sid != FORK else str(self.stripped)
            server.stop_claude.side_effect = ValueError("claude stop timed out")
            server.distill_recover(self.work)
            work = server.distill_work(SID)
            self.assertEqual((work["actor"], work["job"]), (FORK, "job2"))
            self.assertIn("could not be stopped", work["error"])
            self.assertNotIn("recovering", work)
            # a half-done state whose copy already runs is adopted, not launched again
            half = {**self.work, "recovering": {"fork": FORK, "path": str(self.stripped), "after": 7}}
            server.distill_recover(half)
            # and Cancel stops a running copy but never deletes it
            server.stop_claude.side_effect = None
            server.stop_claude.reset_mock()
            server.distill_remove_work({**self.work, "recovering": {"fork": FORK, "path": str(self.stripped)}})
            server.stop_claude.assert_called_once_with(FORK, "job2")
        finally:
            for p in reversed(ps):
                p.stop()
        self.assertEqual(launch.call_count, 1)
        self.assertTrue(self.stripped.exists())

    def test_rewind_choice_reaches_recover_and_apply_saved(self):
        for chosen in (True, False):
            self.work["rewind_original"] = not chosen
            server.distill_save(self.work)
            seen = []
            with (patch.object(server, "distill_recover", side_effect=lambda w: seen.append(w["rewind_original"])),
                  patch.object(server, "distill_apply_saved", side_effect=lambda w: seen.append(w["rewind_original"]))):
                for action in ("recover", "apply-saved"):
                    server.api_distill({"sid": SID, "work": self.work["id"], "action": action,
                                        "rewind_original": chosen})
            self.assertEqual(seen, [chosen, chosen])

    def test_normal_apply_after_a_failed_saved_apply_waits_for_the_distiller_again(self):
        self.work.update(saved=True, error="Resolve the session's outbox before Smart distill.")
        server.distill_save(self.work)
        with (patch.object(server, "distill_read_plan", return_value=({"epochs": [], "rules": []}, "")),
              patch.object(server.slim, "distill_decisions", return_value={}),
              patch.object(server, "distill_send"), patch.object(server, "distill_worker"),
              patch.object(server.actions.DIALOGS, "bump")):
            server.api_distill({"sid": SID, "work": self.work["id"], "action": "apply"})
        self.assertNotIn("saved", server.distill_work(SID))


class InlineFieldsTest(unittest.TestCase):
    def test_content_lines_that_look_like_fields_stay_in_the_text(self):
        with tempfile.TemporaryDirectory() as folder:
            work = make_work(folder, conversation(folder))
            r = work["size"]["turns"][0]
            inline = Path(folder, "inline.md")
            inline.write_text(f"## {r['id']}..{r['last_id']}\nFacts: the user rejected plan B\n"
                              "Decision: rejected plan B\n- 25 Dec: \"no plan B\"\n")
            sections = server.slim._inline_sections(str(inline), work)
            text = sections[(r["id"], r["last_id"])]
            self.assertIn("Facts: the user rejected plan B", text)
            self.assertIn("Decision: rejected plan B", text)
            inline.write_text(f"## {r['id']}..{r['last_id']}\ntopic: Era\ndecision: summarize\n"
                              "facts: blue was chosen\n\nThe body.\n")
            text = server.slim._inline_sections(str(inline), work)[(r["id"], r["last_id"])]
            self.assertEqual(text, "Facts: blue was chosen\nThe body.")

    def test_own_summaries_folder_is_accepted_outside_the_home_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            work = make_work(folder, conversation(folder))
            summaries = write_summaries(work, 11)
            with patch.object(server.slim.Path, "home", return_value=Path("/nonexistent-home")):
                self.assertEqual(len(server.slim._inline_sections(str(summaries), work)), 11)
                with self.assertRaisesRegex(ValueError, "under your home folder"):
                    server.slim._inline_sections(str(Path(folder) / "elsewhere.md"), work)


class LaunchTest(unittest.TestCase):
    def test_resume_continues_the_slimmed_copy_as_the_same_session(self):
        actions = server.actions
        with (patch.object(actions.os.path, "isfile", return_value=True),
              patch.object(actions.subprocess, "run", return_value=SimpleNamespace(
                  stdout="backgrounded · newjob · scratch", stderr="", returncode=0)) as run,
              patch.object(actions, "_verified_launch", return_value=FORK),
              patch.object(actions, "_remember_launch") as remember):
            actions.launch_distiller(SID, "/here", "acceptEdits", "scratch", "claude-haiku-5-5", "go",
                                     resume=FORK)
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("--resume") + 1], FORK)
        self.assertNotIn("--fork-session", args)
        remember.assert_called_once_with(FORK, "newjob", "/here", distiller=True,
                                         profile=server.claude_profiles.get())
        with (patch.object(actions.os.path, "isfile", return_value=True),
              patch.object(actions.subprocess, "run", return_value=SimpleNamespace(
                  stdout="backgrounded · newjob · scratch", stderr="", returncode=0)),
              patch.object(actions, "_verified_launch", return_value="44444444-4444-4444-8444-444444444444"),
              patch.object(actions, "_remember_launch"),
              patch.object(actions.driver, "registry_record", return_value=None),
              patch.object(actions, "stop") as stop):
            with self.assertRaisesRegex(ValueError, "same session"):
                actions.launch_distiller(SID, "/here", "acceptEdits", "scratch", "m", "go", resume=FORK)
        stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
