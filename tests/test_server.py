"""Focused HTTP fixtures for sess endpoints; never touches the shared server."""
import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import server
import codex_bridge
import transcript
import sess_branches
import usage_ledger


class SmartDistillTest(unittest.TestCase):
    def test_map_and_verified_fork_preserve_kept_turn_and_offload_tail(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "11111111-1111-4111-8111-111111111111.jsonl"
            records = []
            for i, body in enumerate(("Keep this exact question", "An exact response",
                                      "Summarize this discussion", "The decision was blue",
                                      "Drop this old tangent", "The tangent can go")):
                kind = "user" if i % 2 == 0 else "assistant"
                records.append({"type": kind, "uuid": f"m{i}", "sessionId": path.stem,
                                "parentUuid": f"m{i-1}" if i else None,
                                "message": {"role": kind, "content": [{"type": "text", "text": body}]}})
            original = "".join(json.dumps(r) + "\n" for r in records)
            path.write_text(original)
            size = server.slim.size_map(path, path.stat().st_size)
            self.assertEqual([(r["first_uuid"], r["last_uuid"]) for r in size["turns"]],
                             [("m0", "m1"), ("m2", "m3"), ("m4", "m5")])
            self.assertGreater(size["turns"][0]["tokens"]["user"], 0)
            self.assertGreater(size["turns"][0]["tokens"]["assistant_final"], 0)
            self.assertEqual(size["turns"][0]["id"], "#m0")
            self.assertEqual(size["turns"][0]["reply_preview"], "An exact response")
            work = {"size": size, "end": path.stat().st_size, "title": "scratch-fix35-build"}
            plan = {"epochs": [
                {"first_uuid": "m0", "last_uuid": "m1", "decision": "keep"},
                {"first_uuid": "m2", "last_uuid": "m3", "decision": "summarize", "summary": "Blue was chosen."},
                {"first_uuid": "m4", "last_uuid": "m5", "decision": "drop"},
            ]}
            stage, fork = server.slim.build_distilled(path, work, plan)
            self.assertFalse(fork.exists())
            self.assertEqual(path.read_text(), original)
            self.assertIn("Keep this exact question", stage.read_text())
            self.assertIn("Blue was chosen.", stage.read_text())
            self.assertNotIn("The tangent can go", stage.read_text())
            self.assertIn("The tangent can go", (path.parent / fork.stem / "persisted/message/m5.json").read_text())

    def test_route_prices_and_free_token_boundaries(self):
        now = datetime(2026, 12, 10, 0, 5).timestamp()
        yesterday = datetime(2026, 12, 9, 23, 55).timestamp()
        active = {"kind": "bg", "jobId": "job", "_proc_start": yesterday}
        quote = server.slim.distill_quote(170_000, 200_000, active, True, 4, 0.4, now)
        self.assertEqual((quote["recommend"], quote["space"]), ("fresh", "warn"))
        self.assertEqual((quote["choices"]["fork"]["cost"], quote["choices"]["session"]["cost"]), (1.36, 0.068))
        quote = server.slim.distill_quote(140_000, 200_000, {**active, "_proc_start": now}, True, 4, 0.4, now)
        self.assertEqual((quote["recommend"], quote["space"], quote["used_percent"]), ("session", "ok", 70))
        quote = server.slim.distill_quote(170_001, 200_000, None, False, 4, 0.4, now)
        self.assertEqual((quote["recommend"], quote["space"]), ("fresh", "low"))
        self.assertNotIn("session", quote["choices"])
        quote = server.slim.distill_quote(25_000, 200_000, None, False, 4, 0.4, now,
                                         fresh_cost=0.1, context_error=True)
        self.assertEqual((quote["recommend"], quote["space"]), ("fresh", "ok"))
        self.assertIn("hit the context limit", quote["choices"]["fork"]["reason"])
        self.assertEqual(quote["choices"]["fresh"]["cost"], 0.1)

    def test_fresh_parts_price_direct_reads_and_sonnet_delegation(self):
        price = server.slim.distill_fresh_cost
        self.assertEqual(price([50_000, 30_000], 200_000, 4, 2), 0.32)
        self.assertEqual(price([50_000] * 5 + [10_000], 1_000_000, 4, 2), 0.56)
        self.assertEqual(price([50_000] * 3, 200_000, 0.1, 2), 0.305)

    def test_fresh_parts_render_whole_turns_and_skip_noise_and_rewound_records(self):
        messages = [
            ("m0", None, "user", "I chose blue."),
            ("m1", "m0", "assistant", [{"type": "text", "text": "I will look."},
                                      {"type": "tool_use", "name": "Read", "id": "tool",
                                       "input": {"file_path": "/example"}}]),
            ("m2", "m1", "user", [{"type": "tool_result", "tool_use_id": "tool", "content": "Tool output"}]),
            ("m3", "m2", "assistant", "Blue is confirmed."),
            ("m4", "m3", "user", "[agent-chat keepalive] Cache check"),
            ("m5", "m4", "assistant", "Background reply"),
            ("m6", "m5", "user", "A later abandoned attempt"),
            ("m7", "m6", "assistant", "Abandoned answer"),
            ("m8", "m5", "user", "Use the notebook."),
            ("m9", "m8", "assistant", "I used it."),
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "scratch-sess-distill-parts.jsonl"
            path.write_text("".join(json.dumps({
                "uuid": uid, "parentUuid": parent, "type": role, "timestamp": "2026-12-13T19:00:00Z",
                "message": {"content": message},
            }) + "\n" for uid, parent, role, message in messages))
            end, leaf = transcript.distill_snapshot(path)
            sizes = server.slim.size_map(path, end, leaf)
            with patch.object(server.slim, "DISTILL_PART_TOKENS", 30):
                parts = list(server.slim.distill_parts(path, end, sizes["turns"]))
        self.assertEqual([(first, last) for first, last, _, _ in parts], [("#m0", "#m0"), ("#m8", "#m8")])
        first = parts[0][3]
        self.assertIn("User 2026-12-13T19:00:00Z\nI chose blue.", first)
        self.assertIn("Tool: Read /example", first)
        self.assertIn("Blue is confirmed.", first)
        all_text = first + parts[1][3]
        for excluded in ("Tool output", "Cache check", "Background reply", "abandoned", "Abandoned answer"):
            self.assertNotIn(excluded, all_text)

    def test_fresh_distill_is_a_separate_job_without_resume(self):
        actions = server.actions
        with (patch.object(actions.os.path, "isfile", return_value=True),
              patch.object(actions.subprocess, "run", return_value=SimpleNamespace(
                  stdout="backgrounded · newjob · scratch-sess-distill", stderr="", returncode=0)) as run,
              patch.object(actions, "_verified_launch", return_value="new"),
              patch.object(actions, "_remember_launch") as remember):
            actions.launch_distiller("source", "/here", "acceptEdits", "scratch-sess-distill",
                                     "claude-haiku-5-5", "read the request", fresh=True)
        args = run.call_args.args[0]
        self.assertEqual(args[:2], ["claude", "--bg"])
        self.assertNotIn("--resume", args)
        self.assertNotIn("--fork-session", args)
        self.assertEqual(args[args.index("--permission-mode") + 1], "acceptEdits")
        self.assertEqual(args[args.index("--model") + 1], "claude-haiku-5-5")
        remember.assert_called_once_with("new", "newjob", "/here", distiller=True,
                                         profile=server.claude_profiles.get())

    def test_fresh_distill_cleanup_stops_only_the_distiller(self):
        work = {"actor": "separate", "job": "job", "mode": "fresh", "rewind_original": True}
        with (patch.object(server, "live_rec", return_value={"jobId": "job"}),
              patch.object(server, "distill_actor") as actor,
              patch.object(server.actions, "stop") as stop,
              patch.object(server, "distill_save"),
              patch.object(server.driver, "rewind_last") as rewind):
            server.distill_clean(work)
        actor.assert_called_once_with(work, idle=False)
        stop.assert_called_once_with("job")
        rewind.assert_not_called()
        self.assertTrue(work["cleaned"])

    def test_in_session_cleanup_leaves_discussion_by_default(self):
        work = {"actor": "source", "job": "job", "mode": "session", "rewind_original": False}
        with patch.object(server, "distill_save"), patch.object(server.driver, "rewind_last") as rewind:
            server.distill_clean(work)
        rewind.assert_not_called()
        self.assertTrue(work["cleaned"])

    def test_map_splits_assistant_text_and_collapses_background_runs(self):
        messages = [
            ("user", "A real question about our project " * 8, None),
            ("assistant", "I will look up the answer.", "tool-turn"),
            ("assistant", "The final answer is ready.", "final-turn"),
            ("user", "[agent-chat keepalive] Cache check", None),
            ("assistant", "ok", "keepalive"),
            ("user", "<task-notification>finished</task-notification>", None),
            ("user", "<command-name>/cd</command-name>", None),
            ("user", "What should we do next? " * 8, None),
            ("assistant", "Write the report.", "answer"),
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "scratch-fix35-map.jsonl"
            records = [
                {"uuid": f"m{i}", "parentUuid": f"m{i-1}" if i else None, "type": role,
                 "message": {"id": message_id, "content": [{"type": "text", "text": text}]}}
                for i, (role, text, message_id) in enumerate(messages)
            ]
            path.write_text("".join(json.dumps(r) + "\n" for r in records))
            result = server.slim.size_map(path, free=500)
            tight = server.slim.size_map(path, free=100)
            work = {"id": "noise-test", "size": result, "end": path.stat().st_size,
                    "ctx": result["context"], "title": "scratch-fix35-map"}
            plan = server.slim.distill_plan({"work": work["id"], "epochs": [
                {"first_id": "#m0", "last_id": "#m0", "topic": "Question", "decision": "keep"},
                {"first_id": "#m3", "last_id": "#m6", "topic": "Background noise", "decision": "drop"},
                {"first_id": "#m7", "last_id": "#m7", "topic": "Next step", "decision": "keep"},
            ]}, work)
            staged, published = server.slim.build_distilled(path, work, plan)
            self.assertNotIn("Cache check", staged.read_text())
            self.assertIn("Cache check", (path.parent / published.stem / "persisted/message/m3.json").read_text())
        first, background, last = result["turns"]
        self.assertEqual(first["reply_preview"], "The final answer is ready.")
        self.assertGreater(first["tokens"]["assistant_mid"], 0)
        self.assertGreater(first["tokens"]["assistant_final"], 0)
        self.assertEqual((background["id"], background["last_id"], background["noise_count"]), ("#m3", "#m6", 3))
        self.assertEqual(last["reply_preview"], "Write the report.")
        self.assertEqual(result["map"]["snippet_chars"], 60)
        self.assertEqual(result["map"]["budget_tokens"], 75)
        self.assertEqual(tight["map"]["snippet_chars"], 40)
        self.assertTrue(tight["map"]["over_budget"])
        self.assertRegex(result["map"]["lines"][1], r"^#m3-#m6 \(3 background notices, \d+ tok\)$")

    def test_what_came_after_the_snapshot_is_kept_word_for_word(self):
        def rows(*items):
            return "".join(json.dumps({"uuid": uid, "parentUuid": parent, "type": role, "sessionId": "s",
                                       "message": {"id": uid, "content": [{"type": "text", "text": text}]}}) + "\n"
                           for uid, parent, role, text in items)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "scratch-tail.jsonl"
            path.write_text(rows(("a1", None, "user", "Old question"), ("a2", "a1", "assistant", "OLD DETAILS"),
                                 ("b1", "a2", "user", "Second"), ("b2", "b1", "assistant", "SECOND DETAILS")))
            size, end = server.slim.size_map(path), path.stat().st_size
            work = {"id": "w", "size": size, "end": end, "ctx": size["context"], "title": "t", "mode": "fresh",
                    "sid": "s", "path": str(path)}
            plan = server.slim.distill_plan({"work": "w", "epochs": [{"first_id": "#a1", "last_id": "#b1", "topic": "All",
                                             "decision": "summarize", "summary": "It is settled."}]}, work)
            with patch.object(server, "distill_rewound_end", return_value=None):
                self.assertIsNone(server.distill_tail(work))
                self.assertFalse(server.transcript.went_on(path, end))
                with path.open("a") as f:
                    f.write(rows(("c1", "b2", "user", "[agent-chat] a worker reports"), ("c2", "c1", "assistant", "NEW RESULT")))
                    f.write(json.dumps({"type": "custom-title", "customTitle": "t"}) + "\n")
                tail = server.distill_tail(work)
            self.assertTrue(server.transcript.went_on(path, end))
            staged, _ = server.slim.build_distilled(path, work, plan, tail)
            text = staged.read_text()
            self.assertNotIn("OLD DETAILS", text)
            self.assertIn("It is settled.", text)
            self.assertLess(text.index("It is settled."), text.index("a worker reports"))
            self.assertIn("NEW RESULT", text)
            # gone back to an earlier point meanwhile: the plan no longer fits
            with path.open("a") as f:
                f.write(rows(("d1", "a2", "user", "Something else"), ("d2", "d1", "assistant", "Other way")))
            with self.assertRaisesRegex(Exception, "earlier point"):
                server.slim.build_distilled(path, work, plan, {"end": path.stat().st_size, "leaf": "d2"})

    def test_final_plan_keeps_the_approved_rules_but_not_changed_epochs(self):
        size = {"digest": "d", "turns": [dict(first_uuid=f"u{i}", last_uuid=f"v{i}", index=i, id=f"#u{i}", last_id=f"#u{i}",
                                              tokens={"user": 5}) for i in (1, 2)]}
        epochs = [dict(first_id=f"#u{i}", last_id=f"#u{i}", topic="t", decision="keep") for i in (1, 2)]
        work = {"id": "w", "size": size, "ctx": 10}
        draft = server.slim.distill_plan({"work": "w", "epochs": epochs, "rules": ["say «yes»"]}, work)
        work["approved"] = server.slim.distill_decisions(draft)
        final = {"work": "w", "finalized": "x", "epochs": epochs, "rules": ["say 'yes'"]}
        self.assertEqual(server.slim.distill_plan(final, work, final="x")["rules"], ["say «yes»"])
        with self.assertRaisesRegex(ValueError, "changed an approved epoch"):
            server.slim.distill_plan({**final, "epochs": [epochs[0], {**epochs[1], "decision": "drop"}]}, work, final="x")

    def test_continue_reuses_existing_ids_and_sends_only_new_map_lines(self):
        source = "11111111-1111-4111-8111-111111111111"
        previous = {"retained": ["earlier"], "plan": {"rules": ["Keep decisions verbatim."]},
                    "mapped_epochs": [{"first_turn": 1, "last_turn": 1, "topic": "Old epoch",
                                       "decision": "keep", "decision_applied": "summarize"}]}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / f"{source}.jsonl"
            receipt = Path(temp) / "previous.json"
            receipt.write_text(json.dumps(previous))
            messages = [
                {"uuid": uid, "parentUuid": parent, "type": role, "message": {"content": text}}
                for uid, parent, role, text in [
                    ("earlier", None, "user", "Old question"), ("reply-one", "earlier", "assistant", "Old answer"),
                    ("new", "reply-one", "user", "New question"), ("reply-two", "new", "assistant", "New answer"),
                ]
            ]
            path.write_text("".join(json.dumps(r) + "\n" for r in messages))
            sizes = server.slim.size_map(path, previous_path=receipt)
        work = {"id": "discussion", "branch": source, "goal": "", "size": sizes}
        request = server.distill_request(work, previous)
        self.assertEqual(len(request["turns"]), 1)
        self.assertTrue(request["turns"][0].endswith("New question → New answer"))
        self.assertEqual(request["previous"]["epochs"][0]["first_id"], "#earlier")
        self.assertEqual(request["previous"]["rules"], previous["plan"]["rules"])

    def test_discussion_reply_is_validated_and_written_by_sess(self):
        sid = "11111111-1111-4111-8111-111111111111"
        with tempfile.TemporaryDirectory() as temp, patch.object(server.actions, "SESS", temp):
            path = Path(temp) / f"{sid}.jsonl"
            work = {"id": "discussion", "sid": sid, "branch": sid, "actor": sid, "mode": "session", "ctx": 120,
                    "discussion_after": 0, "size": {"turns": [
                        {"index": 1, "id": "#a", "first_uuid": "a", "last_uuid": "b", "tokens": {"user": 100}},
                    ]}}
            section = {"first_id": "#a", "last_id": "#a", "topic": "Trial", "decision": "keep"}
            raw = {"work": work["id"], "epochs": [section], "rules": ["Keep names verbatim."]}

            def append(kind, data):
                text = "```sess-distill-plan\n" + json.dumps(data) + "\n```"
                with path.open("a") as out:
                    out.write(json.dumps({"type": kind, "message": {"content": [{"type": "text", "text": text}]}}) + "\n")

            server.distill_file(sid, "plan.json").parent.mkdir()
            append("user", raw)
            self.assertEqual(server.distill_read_plan(work, path), (None, ""))
            append("assistant", raw)
            plan, error = server.distill_read_plan(work, path)
            self.assertFalse(error)
            self.assertEqual(plan["epochs"][0]["first_uuid"], "a")
            self.assertEqual(plan["epochs"][0]["last_id"], "#a")
            with self.assertRaisesRegex(ValueError, "start with"):
                server.slim.distill_plan({**raw, "epochs": [{**section, "first_id": "#other"}]}, work)
            self.assertEqual(server.distill_file(sid, "plan.json").stat().st_mode & 0o777, 0o600)
            work["approved"] = server.slim.distill_decisions(plan)
            with self.assertRaisesRegex(ValueError, "changed an approved"):
                server.slim.distill_plan({**raw, "finalized": "token",
                                          "epochs": [{**section, "decision": "drop"}]}, work, final="token")


class SessionCostTest(unittest.TestCase):
    def test_project_includes_hidden_and_worker_costs_once(self):
        cost_type = getattr(usage_ledger, "SessionCost", None)
        self.assertIsNotNone(cost_type)
        costs = {sid: (cwd, cost_type(usd, 1, 0, 10, 20, usage_ledger.TokenCounts(input=100),
                                      {"claude-b" if sid in ("head", "worker") else "claude": usd}))
                 for sid, cwd, usd in [("source", "/old", 2), ("head", "/project", 3),
                                       ("worker", "/project", 5), ("archived", "/project/subfolder", 7),
                                       ("source/agent-hidden", "/old", 11), ("other", "/elsewhere", 13)]}
        head = {"key": "branch", "sid": "head", "cwd": "/project"}
        worker = {"key": "worker", "sid": "worker", "cwd": "/project", "parent": "branch", "role": "worker"}
        view = SimpleNamespace(ids={"source": "branch", "head": "branch"}, abandoned=set(),
                               data={"branches": {}, "links": {}})
        topology = {"archived": {"path": "/fixtures/projects/-project/archived.jsonl"}}
        groups = {"branch": ["head", "source"], "archived": ["archived"]}
        projects = server.apply_session_costs(costs, [head, worker], groups, topology, view, {}, {})
        self.assertEqual(projects["/project"].usd_by_provider, {"claude": 20, "claude-b": 8})
        self.assertEqual(head["api_cost"]["usd_by_provider"], {"claude": 2, "claude-b": 3})
        self.assertEqual(head["api_cost"]["usd"], 5)
        self.assertEqual({m["sid"]: m["cost"]["usd"] for m in head["api_cost"]["members"]}, {"head": 3, "source": 2})
        self.assertEqual(worker["api_cost"]["usd"], 5)
        self.assertEqual({cwd: cost.usd for cwd, cost in projects.items()}, {"/project": 28, "/elsewhere": 13})

    def test_cold_refresh_and_rebuild_keep_serving_the_previous_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp, "ledger.sqlite3")
            db.write_text("first")
            entered, release = threading.Event(), threading.Event()

            def read(reader, *, on_cached=None):
                result = reader.path.read_text()
                entered.set()
                if not release.wait(5):
                    raise OSError("test did not release reader")
                return result

            def wait_for_result(expected):
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline and cache.get() != expected:
                    time.sleep(0.01)
                self.assertEqual(cache.get(), expected)

            with patch.object(server.SessionCostReader, "read_in_child", read):
                cache = server.SessionCostCache(db)
                try:
                    self.assertIsNone(cache.get())
                    self.assertTrue(entered.wait(2))
                    self.assertIsNone(cache.get())
                    release.set()
                    wait_for_result("first")
                    entered.clear()
                    release.clear()
                    db.write_text("second")
                    self.assertEqual(cache.get(), "first")
                    self.assertTrue(entered.wait(2))
                    self.assertEqual(cache.get(), "first")
                    release.set()
                    wait_for_result("second")
                finally:
                    release.set()

    def test_restart_publishes_saved_costs_before_refresh_finishes(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp, "ledger.sqlite3")
            db.touch()
            restored, release = threading.Event(), threading.Event()

            def read(reader, *, on_cached=None):
                on_cached("saved costs")
                restored.set()
                if not release.wait(5):
                    raise OSError("test did not release reader")
                return "updated costs"

            with patch.object(server.SessionCostReader, "read_in_child", read):
                cache = server.SessionCostCache(db)
                try:
                    self.assertIsNone(cache.get())
                    self.assertTrue(restored.wait(2))
                    self.assertEqual(cache.get(), "saved costs")
                finally:
                    release.set()


class UsagePeriodTest(unittest.TestCase):
    def test_usage_read_does_not_block_requests_and_refreshes_when_ledger_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp, "ledger.sqlite3")
            db.write_text("first")
            entered, release = threading.Event(), threading.Event()

            def read(provider):
                result = db.read_text()
                entered.set()
                if not release.wait(5):
                    raise OSError("test did not release reader")
                return {"provider": provider, "revision": result}

            ledger = SimpleNamespace(db=db, read_period=Mock(side_effect=read))
            cache = server.UsagePeriodCache(ledger, "claude")

            class Handler(server.Handler):
                def log_message(self, *_):
                    pass

            with server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
                Handler.port = httpd.server_port
                thread = threading.Thread(target=httpd.serve_forever, daemon=True)
                thread.start()

                def get(path="/api/usage-period?provider=claude"):
                    with urlopen(f"http://127.0.0.1:{Handler.port}{path}", timeout=2) as response:
                        return json.load(response)

                def expect(revision):
                    deadline = time.monotonic() + 2
                    while time.monotonic() < deadline:
                        response = get()
                        if not response["pending"]:
                            self.assertIsNone(response["error"])
                            self.assertEqual(response["report"], {"provider": "claude", "revision": revision})
                            return
                        time.sleep(.01)
                    self.fail("usage report failed to finish")

                try:
                    with (patch.dict(server.USAGE_PERIODS, {"claude": cache}),
                          patch.object(server, "session_snapshot", return_value={"projects": []}),
                          patch.object(server.outbox, "load", return_value={})):
                        self.assertTrue(get("/api/sessions")["usage_period"])
                        self.assertEqual(get(), {"report": None, "pending": True, "error": None})
                        self.assertTrue(entered.wait(2))
                        self.assertIn("rev", get("/api/state"))
                        self.assertTrue(get()["pending"])
                        self.assertEqual(ledger.read_period.call_count, 1)
                        release.set()
                        expect("first")
                        expect("first")
                        self.assertEqual(ledger.read_period.call_count, 1)

                        entered.clear()
                        release.clear()
                        db.write_text("second")
                        self.assertEqual(get()["report"]["revision"], "first")
                        self.assertTrue(entered.wait(2))
                        release.set()
                        expect("second")
                        self.assertEqual(ledger.read_period.call_count, 2)
                finally:
                    release.set()
                    httpd.shutdown()


class WakeForkBranchTest(unittest.TestCase):
    ancestor = "1" * 8 + "-1111-1111-1111-111111111111"
    source = "2" * 8 + "-2222-2222-2222-222222222222"
    fork = "3" * 8 + "-3333-3333-3333-333333333333"

    def facts(self, records, sidecar=None):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, f"{self.fork}.jsonl")
            path.write_text("".join(json.dumps(record) + "\n" for record in records))
            meta = path.with_suffix(".jsonl.stripper.json")
            if sidecar:
                meta.write_text(json.dumps({"source": sidecar + ".jsonl"}))
            return sess_branches.transcript_facts((), (path,), claude_home=Path(temp))[self.fork]

    def test_latest_copied_envelope_takes_precedence_after_large_prefix(self):
        fact = self.facts([
            {"type": "custom-title", "sessionId": self.fork},
            {"type": "assistant", "sessionId": self.ancestor, "message": "x" * 310_000},
            {"type": "user", "sessionId": self.source},
            {"type": "user", "sessionId": self.fork, "timestamp": "2026-12-06T08:42:00Z",
             "forkedFrom": {"sessionId": self.ancestor}},
            {"type": "assistant", "sessionId": self.ancestor},
        ], sidecar=self.ancestor)
        self.assertEqual(fact["parent"], self.source)
        facts = {self.fork: fact, self.source: {"mtime": 1}}
        ids, _, _, _ = sess_branches.branch_ids(facts, splits=[self.fork])
        self.assertEqual(ids[self.fork], ids[self.source])
        ids, _, _, _ = sess_branches.branch_ids(facts, live=[self.source], splits=[self.fork])
        self.assertNotEqual(ids[self.fork], ids[self.source])

    def test_distill_with_old_eras_joins_its_source_when_link_and_marker_agree(self):
        # A Smart distill keeps old eras, so its first copied rows belong to an ancestor, not to the source.
        fact = self.facts([
            {"type": "derived-from", "sessionId": self.fork,
             "sessions": [{"type": "claude_code_session", "id": self.ancestor, "via": "fork"}]},
            {"type": "user", "sessionId": self.ancestor, "timestamp": "2026-12-02T10:00:00Z", "uuid": "a"},
            {"type": "user", "sessionId": self.fork, "timestamp": "2026-12-21T18:11:00Z",
             "forkedFrom": {"sessionId": self.source}},
        ])
        self.assertEqual(fact["parent"], self.ancestor)
        self.assertEqual(fact["marked"], self.source)
        facts = {self.fork: fact, self.source: {"mtime": 1}, self.ancestor: {"mtime": 1}}
        ids, _, _, _ = sess_branches.branch_ids(facts, tracked=[self.fork], splits=[self.fork])
        self.assertNotEqual(ids[self.fork], ids[self.source])  # without sess's link: unchanged
        ids, _, _, _ = sess_branches.branch_ids(facts, tracked=[self.fork], splits=[self.fork],
                                                links={self.fork: self.source})
        self.assertEqual(ids[self.fork], ids[self.source])
        # A link that names neither the ancestry nor the marker is still ignored.
        other = "4" * 8 + "-4444-4444-4444-444444444444"
        ids, _, _, _ = sess_branches.branch_ids({**facts, other: {"mtime": 1}}, tracked=[self.fork],
                                                splits=[self.fork], links={self.fork: other})
        self.assertNotEqual(ids[self.fork], ids[other])

    def test_strip_with_inherited_marker_joins_its_source_through_the_link(self):
        # A strip renames the source's own fork marker (pointing at the source's parent) to the copy, so the
        # copy's evidence names the grandparent. sess's link to the source still wins, because that
        # grandparent is in the source's own chain.
        facts = {self.fork: {"parent": self.ancestor, "marked": self.ancestor, "birth": 10, "mtime": 99},
                 self.source: {"parent": self.ancestor, "continuation": True, "birth": 5, "mtime": 8},
                 self.ancestor: {"mtime": 4}}
        ids, _, _, _ = sess_branches.branch_ids(facts, tracked=[self.fork], splits=[self.fork])
        self.assertNotEqual(ids[self.fork], ids[self.source])  # without sess's link: unchanged
        ids, _, _, _ = sess_branches.branch_ids(facts, tracked=[self.fork], splits=[self.fork],
                                                links={self.fork: self.source})
        self.assertEqual(ids[self.fork], ids[self.source])
        # A link to a session outside that chain is still ignored.
        other = "4" * 8 + "-4444-4444-4444-444444444444"
        ids, _, _, _ = sess_branches.branch_ids({**facts, other: {"mtime": 1}}, tracked=[self.fork],
                                                splits=[self.fork], links={self.fork: other})
        self.assertNotEqual(ids[self.fork], ids[other])
        # When another copy already continues the source, the two diverged lines stay two rows.
        sibling = "5" * 8 + "-5555-5555-5555-555555555555"
        ids, _, _, _ = sess_branches.branch_ids(
            {**facts, sibling: {"parent": self.source, "continuation": True, "birth": 9, "mtime": 50}},
            tracked=[self.fork, sibling], splits=[self.fork], links={self.fork: self.source})
        self.assertNotEqual(ids[self.fork], ids[self.source])
        self.assertEqual(ids[sibling], ids[self.source])

    def test_ordered_derived_from_precedes_inherited_fork_marker(self):
        fact = self.facts([
            {"type": "user", "sessionId": self.fork, "forkedFrom": {"sessionId": self.ancestor}},
            {"type": "derived-from", "sessionId": self.fork, "sessions": [
                {"type": "claude_code_session", "id": sid, "via": "fork"}
                for sid in (self.ancestor, self.source)
            ]},
        ])
        self.assertEqual(fact["parent"], self.source)
        self.assertFalse(fact["continuation"])


class WakeEditTest(unittest.TestCase):
    sid = "81818181-8181-8181-8181-818181818181"

    def setUp(self):
        self.prompt = {"pos": 314, "uuid": "latest", "text": "My last prompt", "images": [1]}
        self.holder = {"kind": "bg", "jobId": "scratch-job", "status": "idle"}
        self.enterContext(patch.object(server, "transcript_of", return_value="scratch.jsonl"))
        self.latest = self.enterContext(patch.object(server, "latest_editable_prompt", return_value=self.prompt))
        self.enterContext(patch.object(server, "scan", return_value={}))
        self.enterContext(patch.object(server, "session_dialog", return_value=None))
        self.registry = self.enterContext(patch.object(server.driver, "registry_record", side_effect=[None, self.holder]))
        self.resume = self.enterContext(patch.object(server, "resume_claude", return_value={"sid": self.sid, "job": "scratch-job"}))
        self.rewind = self.enterContext(patch.object(server.driver, "rewind_last", return_value={"restored": True, "text": self.prompt["text"]}))
        self.enterContext(patch.object(server.driver, "key"))
        self.enterContext(patch.object(server.mod_bridge, "flags", return_value=[]))
        self.enterContext(patch.object(transcript, "image", return_value=("image/png", b"image")))
        self.enterContext(patch.object(server.actions, "save_upload", return_value="scratch.png"))
        self.enterContext(patch.object(server.actions.DIALOGS, "bump"))
        self.body = {"sid": self.sid, "wake": True, "pos": self.prompt["pos"]}

    def test_closed_prompt_is_resumed_and_rewound_on_same_sid(self):
        result = server.api_stop_edit(self.body)
        self.resume.assert_called_once_with(self.sid, "scratch.jsonl", {}, same_session=True)
        self.assertEqual(self.rewind.call_args.args, (self.sid, "scratch-job", self.prompt["text"]))
        self.assertEqual(result["sid"], self.sid)
        self.assertEqual(result["images"][0]["path"], "scratch.png")
        self.assertEqual(result["text"], self.prompt["text"])

    def test_never_wakes_for_a_stale_prompt_selection(self):
        with self.assertRaisesRegex(ValueError, "latest message changed"):
            server.api_stop_edit({**self.body, "pos": 313})
        self.resume.assert_not_called()
        self.rewind.assert_not_called()

    def through_mod(self, rewound):
        self.enterContext(patch.object(server.mod_bridge, "connected", return_value=True))
        return self.enterContext(patch.object(server.mod_bridge, "call", return_value={"rewound": rewound}))

    def test_the_mod_rewinds_without_the_screen(self):
        call = self.through_mod(True)
        result = server.api_stop_edit(self.body)
        self.assertEqual((call.call_args.args, call.call_args.kwargs["uuid"]), ((self.sid, "rewind"), "latest"))
        self.rewind.assert_not_called()
        self.assertEqual(result["text"], self.prompt["text"])

    def test_an_earlier_message_only_goes_back_through_the_mod(self):
        earlier = {"uuid": "earlier", "text": "An earlier prompt", "images": []}
        body = {**self.body, "pos": 100, "earlier": True}
        with patch("rewind.read_prompt", return_value=earlier):
            call = self.through_mod(True)
            self.assertEqual(server.api_stop_edit(body)["text"], earlier["text"])
            self.assertEqual(call.call_args.kwargs["uuid"], "earlier")
            self.registry.side_effect = [None, self.holder]
            call.return_value = {"rewound": False}
            with self.assertRaisesRegex(ValueError, "new branch"):
                server.api_stop_edit(body)
        self.rewind.assert_not_called()

    def test_never_rewinds_a_different_session(self):
        self.resume.return_value["sid"] = "different-sid"
        with self.assertRaisesRegex(ValueError, "same session"):
            server.api_stop_edit(self.body)
        self.rewind.assert_not_called()


class ClaudeApiErrorTest(unittest.TestCase):
    def test_only_synthetic_api_errors_are_marked_for_continue(self):
        row = {"type": "assistant", "isApiErrorMessage": True,
               "message": {"model": "<synthetic>", "content": [{"type": "text", "text": "Overloaded"}]}}
        self.assertTrue(transcript.rows_from_record(row, 0)[0]["api_error"])
        system = {"type": "system", "level": "error", "content": "Local error"}
        self.assertNotIn("api_error", transcript.rows_from_record(system, 0)[0])


class CacheWarmthTest(unittest.TestCase):
    def test_pot_sticks_during_a_turn_before_a_cache_response(self):
        sid = "1a2b3c4d-1234-1234-1234-123456789abc"
        facts = dict(req_sent=None, fresh=False, stripped=True, in_flight=True)
        with (patch.object(server, "transcript_of", return_value="scratch.jsonl"),
              patch.object(server, "live_rec", return_value={"_proc_start": 1, "status": "shell"}),
              patch.object(server, "scan", return_value=facts),
              patch.object(server.SKILLS, "load_holds", return_value={}),
              patch.object(server, "keepalive_command") as command,
              patch.object(server, "save_stuck") as saved):
            self.assertEqual(server.api_keepalive({"sid": sid, "stick": True}), {"ok": True})
            command.assert_called_once_with("hold", sid, str(server.STICK_HOURS))
            self.assertEqual(saved.call_args.args[0], sid)

    def test_pot_checks_warmth_and_distinguishes_a_running_turn_from_background_work(self):
        sid = "1a2b3c4d-1234-1234-1234-123456789abc"
        facts = dict(req_sent=None, fresh=False, stripped=False, in_flight=False)
        with (patch.object(server, "transcript_of", return_value="scratch.jsonl"),
              patch.object(server, "live_rec", return_value={"_proc_start": 1, "status": "busy"}),
              patch.object(server, "scan", return_value=facts),
              patch.object(server.SKILLS, "turn_ended", return_value=True) as ended,
              patch.object(server.SKILLS, "load_holds", return_value={}),
              patch.object(server, "keepalive_command") as command,
              patch.object(server, "save_stuck")):
            self.assertEqual(server.api_keepalive({"sid": sid, "stick": True}), {"needs_wake": True})
            command.assert_not_called()
            ended.return_value = False
            self.assertEqual(server.api_keepalive({"sid": sid, "stick": True}), {"ok": True})
            ended.return_value = True
            facts.update(req_sent=server.time.time() - 15, fresh=True)
            self.assertEqual(server.api_keepalive({"sid": sid, "stick": True}), {"ok": True})

    def test_sidebar_uses_an_active_hold_across_a_process_restart(self):
        facts = dict(ctx=916649, model="claude-sonnet-4-6", stripped=False, req_sent=1000,
                     fresh=False, in_flight=False, pending=[], last_real=None)
        with patch.object(server, "scan", return_value=facts):
            def row(hold=None, live=True, now=2200):
                return server.make_row("branch", "source", "source", ["source"], {}, "active",
                                       {"source": {"cwd": "/tmp", "mtime": 1000, "perm": None}},
                                       {"source": None}, {},
                                       {"source": [{"_proc_start": 1010}]} if live else {}, {}, {},
                                       {"source": hold}, now, {}, {}, [])

            self.assertEqual(row(5000)["warm_until"], 4600)
            self.assertIsNone(row()["warm_until"])
            self.assertIsNone(row(2200)["warm_until"])
            self.assertIsNone(row(5000, now=4600)["warm_until"])
            self.assertIsNone(row(5000, live=False)["warm_until"])
            facts["stripped"] = True
            facts["fresh"] = True
            self.assertIsNone(row(5000)["warm_until"])

    def test_unanswered_request_is_not_running_once_claude_is_idle(self):
        facts = {"in_flight": True}
        self.assertTrue(server.request_running({"status": "busy"}, facts))
        self.assertTrue(server.request_running({}, facts) is False)
        self.assertFalse(server.request_running({"status": "idle"}, facts))
        self.assertFalse(server.request_running(None, facts))
        self.assertFalse(server.request_running({"status": "busy"}, {"in_flight": False}))

    def test_slim_moves_hold_and_stick_to_the_continuation(self):
        now = server.time.time()
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"AGENT_CHAT_HOME": temp}):
            hold_path = os.path.join(temp, "keepalive-holds.json")
            state_path = os.path.join(temp, "state.json")
            server.actions.atomic_json(hold_path, {"source": now + 100, "fork": now + 200, "other": now + 300})
            entry = {"since": now - 60}
            server.actions.atomic_json(state_path, {"stuck_warm": {"source": entry}})
            with patch.object(server, "STORE", SimpleNamespace(path=Path(state_path))):
                server.move_keepalive("source", "fork")
            with open(hold_path) as f:
                self.assertEqual(json.load(f), {"fork": now + 200, "other": now + 300})
            with open(state_path) as f:
                self.assertEqual(json.load(f)["stuck_warm"], {"fork": entry})


class ColdSlimSendTest(unittest.TestCase):
    source, fork, message = "source", "fork", "2" * 32

    def setUp(self):
        self.dir = self.enterContext(tempfile.TemporaryDirectory())
        self.facts = dict(ctx=768000, model="claude-haiku-5-5", stripped=False, req_sent=1,
                          fresh=False, pending=[], in_flight=False)
        self.source_job = dict(jobId="original", kind="bg", pid=42, _proc_start=1, status="idle", cwd=self.dir)
        self.fork_job = {**self.source_job, "jobId": "resumed", "pid": 43}
        self.jobs = {self.source: self.source_job}
        self.enterContext(patch.object(server, "transcript_of", side_effect=lambda sid: f"{self.dir}/{sid}.jsonl"))
        self.enterContext(patch.object(server, "head_facts", return_value={"cwd": self.dir}))
        self.enterContext(patch.object(server, "scan", return_value=self.facts))
        self.enterContext(patch.object(server, "COLD_CONFIRM_USD", 0.01))
        self.enterContext(patch.object(server, "resume_title", return_value="scratch-fix22-fixture"))
        self.enterContext(patch.object(server.driver, "registry_record", side_effect=self.jobs.get))
        self.enterContext(patch.object(server, "session_dialog", return_value=False))
        self.enterContext(patch.object(server.actions, "SESS", self.dir))
        self.enterContext(patch.object(server.outbox, "OUTBOX", f"{self.dir}/outbox.json"))
        self.enterContext(patch.object(server.SKILLS, "load_holds", return_value={}))
        self.stop = self.enterContext(patch.object(server.actions, "stop", side_effect=self.stop_source))
        self.deliver = self.enterContext(patch.object(server, "send_and_verify"))
        self.move_hold = self.enterContext(patch.object(server, "move_keepalive"))

    def stop_source(self, job):
        self.assertEqual(job, "original")
        self.assertEqual(server._send_progress[(self.source, self.message)], "slimming")
        del self.jobs[self.source]

    def test_idle_running_cold_send_confirms_then_delivers_to_the_resumed_fork(self):
        def resume(sid, _path, _facts, **_):
            self.assertEqual(sid, self.fork)
            self.assertNotIn(self.source, self.jobs)
            self.assertEqual(server._send_progress[(self.source, self.message)], "waking")
            self.jobs[self.fork] = self.fork_job
            return {"sid": self.fork, "job": "resumed"}

        def deliver(sid, job, text, _, **kwargs):
            self.assertEqual((sid, job, text), (self.fork, "resumed", "test message"))
            self.assertFalse(kwargs["allow_busy"])
            self.assertEqual(server._send_progress[(self.source, self.message)], "sending")
            return {"after": 15}, "delivered"

        self.deliver.side_effect = deliver
        body = {"sid": self.source, "text": "test message", "client_id": self.message, "slim": "strip", "keep": 3}
        with (patch.object(server.slim, "slim", return_value=(self.fork, {})) as make_fork,
              patch.object(server, "resume_claude", side_effect=resume)):
            code, quote = server.api_send(body)
            self.assertEqual(code, 409)
            self.assertTrue(quote["needs_confirm"] and quote["can_slim"])
            self.stop.assert_not_called()
            code, result = server.api_send({**body, "confirm_cold": {"sid": self.source, "cost": quote["cost"]}})
            self.assertEqual(code, 200)
            self.assertEqual((result["sid"], result["fork"], result["woke"]), (self.fork, self.fork, "resumed"))
            make_fork.assert_called_once_with(f"{self.dir}/source.jsonl", "strip", 3, untouched=True)
            self.move_hold.assert_called_once_with(self.source, self.fork)
            self.assertEqual(server.outbox.find_request(self.source, self.message)[1]["receipt"]["sid"], self.fork)
            self.assertNotIn((self.source, self.message), server._send_progress)
            self.assertEqual(server.api_send(body)[1]["item"]["state"], "delivered")
            self.deliver.assert_called_once()

    def test_message_to_a_fork_that_slim_is_opening_does_not_open_it_again(self):
        self.jobs.clear()
        opening, go_on = threading.Event(), threading.Event()

        def resume(sid, *_args, **_kwargs):
            opening.set()
            go_on.wait(5)
            self.jobs[sid] = self.fork_job
            return {"sid": sid, "job": "resumed"}

        self.deliver.return_value = ({"after": 15}, "delivered")
        answers = []
        body = {"sid": self.fork, "text": "test message", "client_id": self.message, "wake": True,
                "confirm_cold": {"sid": self.fork, "cost": 100}}
        with (patch.object(server, "resume_claude", side_effect=resume) as resumed,
              patch.object(server, "at_prompt", return_value=True)):
            slim = threading.Thread(target=server.resume_fork, args=(self.fork, "", self.facts))
            slim.start()
            self.assertTrue(opening.wait(5))
            send = threading.Thread(target=lambda: answers.append(server.api_send(body)))
            send.start()
            time.sleep(0.1)
            self.assertEqual(answers, [])
            go_on.set()
            slim.join(5)
            send.join(5)
        self.assertEqual(answers[0][0], 200, answers)
        resumed.assert_called_once()
        self.deliver.assert_called_once()

    def test_a_send_without_the_wake_flag_wakes_a_closed_session_after_asking(self):
        # The page can think a session still runs when it has just closed. The send wakes it anyway,
        # asking about the cold wake first, instead of failing with "resume it first".
        self.jobs.clear()
        self.deliver.return_value = ({"after": 15}, "delivered")

        def resume(sid, *_args, **_kwargs):
            self.jobs[sid] = self.fork_job
            return {"sid": sid, "job": "resumed"}

        body = {"sid": self.fork, "text": "test message", "client_id": self.message}
        with (patch.object(server, "resume_claude", side_effect=resume) as resumed,
              patch.object(server, "at_prompt", return_value=True)):
            code, quote = server.api_send(body)
            self.assertEqual(code, 409, quote)
            self.assertTrue(quote["needs_confirm"])
            self.assertIn("waking it re-reads", quote["error"])
            resumed.assert_not_called()
            code, result = server.api_send({**body, "confirm_cold": {"sid": self.fork, "cost": quote["cost"]}})
        self.assertEqual(code, 200, result)
        resumed.assert_called_once()
        self.deliver.assert_called_once()

    def test_leftover_background_work_is_stopped_only_when_asked(self):
        self.source_job["status"] = "shell"
        self.facts["pending"] = ["Bash: search"]
        server._send_progress[(self.source, self.message)] = "slimming"
        self.addCleanup(server._send_progress.clear)

        def resume(sid, *_args, **_kwargs):
            self.jobs[sid] = self.fork_job
            return {"sid": sid, "job": "resumed"}

        with (patch.object(server.slim, "slim", return_value=(self.fork, {})),
              patch.object(server, "resume_claude", side_effect=resume),
              patch.object(server, "at_prompt", return_value=True) as prompt):
            with self.assertRaises(server.SlimWait):
                server.restart_slim(self.source, "strip", 3)
            self.stop.assert_not_called()
            prompt.return_value = False         # a turn is running: never stop that
            with self.assertRaises(server.SlimWait):
                server.restart_slim(self.source, "strip", 3, stop_work=True)
            self.stop.assert_not_called()
            prompt.return_value = True
            self.assertEqual(server.restart_slim(self.source, "strip", 3, stop_work=True)["sid"], self.fork)
        self.stop.assert_called_once_with("original")

    def test_a_slim_that_fails_after_the_stop_starts_the_same_session_again(self):
        server._send_progress[(self.source, self.message)] = "slimming"
        self.addCleanup(server._send_progress.clear)
        timeout = subprocess.TimeoutExpired("stripper", 300)
        with (patch.object(server, "slim_into_fork", side_effect=RuntimeError(f"stripper failed: {timeout}")),
              patch.object(server, "resume_claude", return_value={"sid": self.source, "job": "original"}) as resumed):
            with self.assertRaisesRegex(ValueError, "runs again as before, but slimming failed"):
                server.restart_slim(self.source, "strip", 3)
            self.stop.assert_called_once_with("original")
            resumed.assert_called_once()
            self.assertEqual(resumed.call_args.args[0], self.source)
            self.assertTrue(resumed.call_args.kwargs["same_session"])

    def test_a_failed_slim_says_so_when_the_session_cannot_start_again(self):
        server._send_progress[(self.source, self.message)] = "slimming"
        self.addCleanup(server._send_progress.clear)
        with (patch.object(server, "slim_into_fork", side_effect=RuntimeError("boom")),
              patch.object(server, "resume_claude", side_effect=ValueError("no room"))):
            with self.assertRaisesRegex(ValueError, "Stopped the source.*boom.*no room.*Resume the original"):
                server.restart_slim(self.source, "strip", 3)

    def test_busy_slim_request_neither_stops_nor_queues(self):
        self.source_job["status"] = "busy"
        with patch.object(server, "queue_message") as queue:
            code, answer = server.api_send({"sid": self.source, "text": "test message", "client_id": self.message,
                                            "slim": "strip", "now": True})
        self.assertEqual(code, 409)
        self.assertTrue(answer["wait_idle"])
        queue.assert_not_called()
        self.stop.assert_not_called()
        self.deliver.assert_not_called()


class DurableSendTest(unittest.TestCase):
    sid = "scratch-fix30-unit"
    client_id = "3" * 32

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "session.jsonl"
        self.path.write_text("")
        self.body = {"sid": self.sid, "client_id": self.client_id, "text": "a single delivery"}
        self.holder = {"kind": "bg", "status": "idle", "jobId": "scratch-job", "_proc_start": 1}
        self.enterContext(patch.object(server.actions, "SESS", str(root)))
        self.enterContext(patch.object(server.outbox, "OUTBOX", str(root / "outbox.json")))
        self.enterContext(patch.object(server.driver, "registry_record", return_value=self.holder))
        self.enterContext(patch.object(server, "transcript_of", return_value=str(self.path)))
        self.enterContext(patch.object(server, "session_dialog", return_value=False))
        self.enterContext(patch.object(server, "scan", return_value=dict(ctx=0, fresh=True, model="haiku", req_sent=1)))

    def test_interruption_after_enter_reconciles_then_replay_does_not_type(self):
        def interrupted(_sid, _job, text, _images, transcript_path, **_):
            transcript_path()
            with self.path.open("a") as stream:
                stream.write(json.dumps({"type": "user", "promptSource": "typed",
                                         "message": {"role": "user", "content": text}}) + "\n")
            raise SystemExit

        with patch.object(server.driver, "send", side_effect=interrupted) as send:
            with self.assertRaises(SystemExit):
                server.api_send(self.body)
            server.outbox.reset_sending()
            observed = server.api_send_status(self.body)
            self.assertEqual(observed["item"]["state"], "delivered")
            code, replay = server.api_send(self.body)
            self.assertEqual((code, replay["item"]["state"], send.call_count), (200, "delivered", 1))

    def test_http_failure_survives_reload_and_cancel_blocks_late_replay(self):
        with patch.object(server.driver, "registry_record", return_value=None):
            status, failed = server.api_send(self.body)
        self.assertEqual((status, failed["item"]["state"]), (400, "failed"))
        with patch.object(server.driver, "send") as send:
            self.assertEqual(server.api_send(self.body)[0], 400)
            server.api_outbox({"sid": self.sid, "id": self.client_id}, action="cancel")
            self.assertEqual(server.outbox.visible_items(self.sid), [])
            status, replay = server.api_send(self.body)
            self.assertEqual((status, replay["item"]["state"]), (200, "cancelled"))
            send.assert_not_called()

    def test_unknown_request_waits_then_fails_without_typing(self):
        with patch.object(server.driver, "send") as send:
            item = server.api_send_status(self.body)["item"]
            self.assertEqual(item["state"], "unconfirmed")
            with patch.object(server.time, "time", return_value=item["check_until"] + 1):
                self.assertEqual(server.api_send_status(self.body)["item"]["state"], "failed")
            self.assertEqual(server.outbox.visible_items(self.sid)[0]["id"], self.client_id)
            send.assert_not_called()

    def test_check_does_not_replace_an_in_flight_request(self):
        with server.actions.session_lock(self.sid):
            self.assertEqual(server.api_send_status(self.body), {"checking": True})
            self.assertIsNone(server.outbox.find(self.sid, self.client_id))

    def test_retry_queued_while_busy_checks_for_a_late_transcript_before_typing(self):
        item = server.outbox.add(self.sid, self.body["text"], client_id=self.client_id, state="sending")
        offset = server.driver.transcript_end(str(self.path))
        server.outbox.checkpoint(self.sid, [item["id"]], {"after": offset[2], "file": list(offset[:2]),
                                                         "sent_at": server.time.time()})
        server.outbox.finish(self.sid, [item["id"]], server.outbox.UNCONFIRMED)
        with patch.object(server.driver, "registry_record", return_value={**self.holder, "status": "busy"}):
            result = server.api_outbox({"sid": self.sid, "id": item["id"]}, action="retry")
        self.assertEqual(result["item"]["state"], "queued")
        self.path.write_text(json.dumps({"type": "user", "promptSource": "typed",
                                        "message": {"role": "user", "content": item["text"]}}) + "\n")
        with patch.object(server.driver, "send") as send:
            server.deliver_queued(self.sid)
        self.assertEqual(server.outbox.find(self.sid, item["id"])["state"], "delivered")
        send.assert_not_called()

    def test_codex_recovers_only_a_new_matching_user_item(self):
        sid = "codex:" + self.sid
        body = {**self.body, "sid": sid}
        message = {"id": "older", "type": "userMessage", "content": [{"type": "text", "text": body["text"]}]}
        history = {"turns": [{"items": [message]}]}
        with (patch.object(server.BRIDGE, "status", return_value={"type": "idle"}),
              patch.object(server.BRIDGE, "thread_with_turns", return_value=history),
              patch.object(server.BRIDGE, "send", side_effect=SystemExit) as send):
            with self.assertRaises(SystemExit):
                server.api_send(body)
            server.outbox.reset_sending()
            self.assertEqual(server.api_send_status(body)["item"]["state"], "unconfirmed")
            history["turns"].append({"items": [{**message, "id": "new"}]})
            self.assertEqual(server.api_send_status(body)["item"]["state"], "delivered")
            self.assertEqual(server.api_send(body)[1]["item"]["state"], "delivered")
            send.assert_called_once()


class ResumeColdQuoteTest(unittest.TestCase):
    sid, fork = "source", "slim-fork"

    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(server.actions, "SESS", temp))
        self.facts = {"ctx": 500_000, "model": "claude-haiku-5-5", "req_sent": 10,
                      "fresh": False, "stripped": False}
        self.holder = {"kind": "bg", "jobId": "resumed", "status": "idle", "pid": 42, "_proc_start": 50}
        self.target, self.clock, self.pin = self.sid, 1000, 1
        self.enterContext(patch.object(server.time, "time", side_effect=lambda: self.clock))
        self.enterContext(patch.object(server.driver, "registry_record",
                                       side_effect=lambda sid: self.holder if sid == self.target else None))
        self.enterContext(patch.object(server, "transcript_of", return_value=f"{temp}/session.jsonl"))
        self.enterContext(patch.object(server, "scan", return_value=self.facts))
        self.enterContext(patch.object(server, "session_dialog", return_value=False))
        self.enterContext(patch.object(server.SKILLS, "load_holds", return_value={}))
        self.enterContext(patch.object(server.SKILLS, "prices", side_effect=lambda _: (self.pin, 0)))
        self.enterContext(patch.object(server.outbox, "find", return_value=None))
        self.enterContext(patch.object(server.outbox, "for_session", return_value=[]))
        self.enterContext(patch.object(server.actions.DIALOGS, "bump"))
        self.resume = self.enterContext(patch.object(server, "resume_claude", side_effect=lambda *_a, **_kw: {
            "sid": self.target, "job": self.holder["jobId"],
        }))
        self.deliver = self.enterContext(patch.object(server, "send_and_verify", return_value=({}, "delivered")))
        self.enterContext(patch.object(server, "slim_into_fork", return_value=self.fork))

    def send(self, sid=None):
        return server.api_send({"sid": sid or self.sid, "text": "Message"})[0]

    def test_explicit_as_is_skips_only_the_first_send(self):
        server.api_resume({"sid": self.sid, "slim": "asis", "cold_quote": {"ctx": 500_000, "cost": 1}})
        self.assertEqual(self.send(), 200)
        self.assertEqual(self.send(), 409)
        self.deliver.assert_called_once()

    def test_explicit_slim_choice_follows_the_resulting_sid(self):
        self.target = self.fork
        result = server.api_resume({"sid": self.sid, "slim": "strip", "cold_quote": {"ctx": 500_000, "cost": 1}})
        self.assertEqual(result["fork"], self.fork)
        self.assertEqual(self.send(self.fork), 200)
        self.assertEqual(self.send(self.fork), 409)

    def test_expired_price_increased_or_changed_process_requires_confirmation(self):
        for field in ("clock", "pin", "jobId", "req_sent", "ctx"):
            with self.subTest(field=field):
                self.clock, self.pin = 1000, 1
                self.holder["jobId"], self.facts["req_sent"] = "resumed", 10
                self.facts["ctx"] = 500_000
                server.api_resume({"sid": self.sid, "slim": "asis", "cold_quote": {"ctx": 500_000, "cost": 1}})
                if field in ("clock", "pin"):
                    setattr(self, field, 4601 if field == "clock" else 2)
                elif field == "jobId":
                    self.holder["jobId"] = "changed"
                else:
                    self.facts[field] = 60 if field == "req_sent" else 750_000
                self.assertEqual(self.send(), 409)
        self.deliver.assert_not_called()

    def test_plain_resume_does_not_acknowledge_cold_cost(self):
        server.api_resume({"sid": self.sid})
        self.assertEqual(self.send(), 409)
        self.deliver.assert_not_called()

    def test_running_slim_restart_acknowledges_resulting_fork(self):
        self.target = self.fork
        with patch.object(server, "restart_slim", return_value={"sid": self.fork, "job": "resumed", "fork": self.fork}):
            server.api_slim_restart({"sid": self.sid, "slim": "strip", "cold_quote": {"ctx": 500_000, "cost": 1}})
        self.assertEqual(self.send(self.fork), 200)
        self.assertEqual(self.send(self.fork), 409)


class FactsCacheTest(unittest.TestCase):
    def test_unchanged_transcripts_are_not_read_again_after_a_restart(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "-demo" / "11111111-1111-4111-8111-111111111111.jsonl"
        path.parent.mkdir()
        path.write_text(json.dumps({"type": "user", "cwd": "/demo", "permissionMode": "default", "timestamp": "2026-12-01T10:00:00Z",
                                    "promptSource": "typed", "message": {"role": "user", "content": "Hello"}}) + "\n")
        store = str(folder / "facts.json")
        versions = server.facts_versions()
        with patch.object(server, "_head_cache", {}) as heads, patch.object(server, "_scan_cache", {}) as scans, \
                patch.object(server.transcript, "AGENT_ONLY", {}) as agents:
            before = server.head_facts(str(path)), server.scan(str(path), 0)
            self.assertFalse(server.transcript.agent_only(str(path)))
            server.facts_cache.save(versions, heads, scans, agents, store)
        self.assertEqual(os.stat(store).st_mode & 0o777, 0o600)
        load = server.facts_cache.load
        self.assertEqual(load({k: "other code" for k in versions}, {}, {}, {}, store), 0)
        self.assertEqual(load({**versions, "scans": "other code"}, {}, {}, {}, store), 2)      # the other kinds stay
        with patch.object(server, "_head_cache", {}) as heads, patch.object(server, "_scan_cache", {}) as scans, \
                patch.object(server.transcript, "AGENT_ONLY", {}) as agents:
            self.assertEqual(load(versions, heads, scans, agents, store), 3)
            with patch.object(server.transcript, "_scan_agent_only", side_effect=AssertionError("read again")):
                self.assertFalse(server.transcript.agent_only(str(path)))
            with patch.object(server, "open", side_effect=AssertionError("read again"), create=True):
                self.assertEqual((server.head_facts(str(path)), server.scan(str(path), 0)), before)
            with open(path, "a") as f:
                f.write(json.dumps({"type": "user", "cwd": "/demo", "permissionMode": "plan"}, separators=(",", ":")) + "\n")
            self.assertEqual(server.head_facts(str(path))["perm"], "plan")


class AgentOnlyGrowthTest(unittest.TestCase):
    def test_only_added_rows_are_read_and_a_new_file_is_read_whole(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "t.jsonl"
        robot = json.dumps({"type": "user", "origin": {"kind": "peer"}, "message": {"role": "user", "content": "robot"}}) + "\n"
        human = json.dumps({"type": "user", "promptSource": "typed", "origin": {"kind": "human"},
                            "message": {"role": "user", "content": "Hello"}}) + "\n"
        read, real = [], server.transcript._scan_agent_only

        def spy(stream, codex):
            read.append(stream.tell())
            return real(stream, codex)
        with patch.object(server.transcript, "AGENT_ONLY", {}), \
                patch.object(server.transcript, "_scan_agent_only", side_effect=spy):
            only = lambda: server.transcript.agent_only(str(path))
            path.write_text(robot * 3)
            self.assertTrue(only())
            self.assertTrue(only())
            with path.open("a") as f:
                f.write(robot + human[:40])         # the last row is still being written
            self.assertTrue(only())
            with path.open("a") as f:
                f.write(human[40:])
            self.assertFalse(only())
            end = len(robot) * 3
            self.assertEqual(read, [0, end, end])
            with path.open("a") as f:
                f.write(robot)
            self.assertFalse(only())                # found once: nothing to read
            self.assertEqual(len(read), 3)
            new = path.with_suffix(".new")
            new.write_text(robot * 9)
            os.replace(new, path)                   # edited: another file under the same name
            self.assertTrue(only())
            self.assertEqual(read[3:], [0])


class NewSessionTrustTest(unittest.TestCase):
    def setUp(self):
        self.cwd = os.path.realpath(self.enterContext(tempfile.TemporaryDirectory()))
        refused = SimpleNamespace(returncode=1, stdout="", stderr=(
            f"Workspace not trusted. Run `claude` in {self.cwd} once and accept the trust prompt, then retry."))
        started = SimpleNamespace(returncode=0, stdout="backgrounded · new1", stderr="")
        actions = server.actions
        self.run = self.enterContext(patch.object(actions.subprocess, "run", side_effect=[refused, started]))
        self.enterContext(patch.object(actions, "jobs", return_value={"s": {"id": "new1", "sessionId": "s"}}))
        self.enterContext(patch.object(actions, "_launch_flags", return_value=[]))
        self.enterContext(patch.object(actions, "_remember_launch"))
        self.trust = self.enterContext(patch.object(actions, "trust_workspace", return_value="trusted"))

    def test_unknown_folder_offers_the_trust_button(self):
        with patch.object(server.actions, "known_workspace", return_value=False), patch.object(server, "TOKEN", "t"):
            with self.assertRaises(server.actions.WorkspaceNotTrusted) as caught:
                server.actions.new_session(self.cwd)
            self.assertEqual(server.workspace_error(caught.exception)["trust"]["cwd"], self.cwd)
        self.trust.assert_not_called()

    def test_folder_created_here_is_trusted_without_asking(self):
        with patch.object(server.actions, "known_workspace", return_value=True):
            self.assertEqual(server.actions.new_session(self.cwd)["sid"], "s")
        self.trust.assert_called_once()
        self.assertEqual(self.run.call_count, 2)


class MoveClosedSessionTest(unittest.TestCase):
    sid = "11111111-1111-4111-8111-111111111111"

    def setUp(self):
        self.root = Path(os.path.realpath(self.enterContext(tempfile.TemporaryDirectory())))
        self.cwd = str(self.root / "new place")
        os.mkdir(self.cwd)
        self.enterContext(patch.object(server, "CC", str(self.root)))
        self.enterContext(patch.object(server, "PATHS", {}))
        self.enterContext(patch.object(server.actions, "SESS", str(self.root / "sess")))
        self.enterContext(patch.object(server.actions, "jobs", return_value={}))
        self.enterContext(patch.object(server, "live_rec", return_value=None))
        self.enterContext(patch.object(server, "distill_guard"))
        self.resume = self.enterContext(patch.object(server, "resume_claude"))
        self.home = self.root / "projects/-home"
        (self.home / self.sid / "subagents").mkdir(parents=True)
        self.path = self.home / f"{self.sid}.jsonl"
        self.text = json.dumps({"type": "user", "cwd": "/home", "sessionId": self.sid}) + "\n"
        self.path.write_text(self.text)
        os.utime(self.path, (1000, 1000))
        (self.home / "22222222-2222-4222-8222-222222222222.jsonl").write_text("other\n")
        self.target = self.root / "projects" / server.claude_project_folder(self.cwd)

    def move(self):
        return server.api_move_project({"sid": self.sid, "cwd": self.cwd})

    def test_moves_the_files_without_waking_claude(self):
        self.assertEqual(self.move(), {"ok": True, "cwd": self.cwd})
        self.resume.assert_not_called()
        moved = self.target / self.path.name
        self.assertEqual(json.loads(moved.read_text().splitlines()[-1]),
                         {"type": "relocated", "sessionId": self.sid, "relocatedCwd": self.cwd})
        self.assertEqual(moved.stat().st_mtime, 1000)
        self.assertTrue((self.target / self.sid / "subagents").is_dir())
        self.assertEqual([p.name for p in self.home.iterdir()], ["22222222-2222-4222-8222-222222222222.jsonl"])
        self.assertEqual(server.transcript_of(self.sid), str(moved))
        self.assertEqual(server.head_facts(str(moved))["cwd"], self.cwd)

    def test_a_failed_move_changes_nothing(self):
        real = os.rename

        def rename(source, target):
            if os.path.basename(source) == self.sid and "-home" in source:
                raise OSError("disk trouble")
            real(source, target)

        with patch.object(server.os, "rename", side_effect=rename), self.assertRaisesRegex(ValueError, "nothing was changed"):
            self.move()
        self.assertEqual(self.path.read_text(), self.text)
        self.assertEqual(list(self.target.iterdir()), [])

    def test_never_overwrites_files_in_the_new_folder(self):
        self.target.mkdir(parents=True)
        (self.target / self.path.name).write_text("keep me")
        with self.assertRaisesRegex(ValueError, "already has files"):
            self.move()
        self.assertEqual((self.target / self.path.name).read_text(), "keep me")
        self.assertEqual(self.path.read_text(), self.text)


class ForkForTaskTest(unittest.TestCase):
    sid = "33333333-3333-4333-8333-333333333333"

    def setUp(self):
        self.root = Path(os.path.realpath(self.enterContext(tempfile.TemporaryDirectory())))
        self.here, self.there = str(self.root / "here"), str(self.root / "there")
        os.mkdir(self.here)
        os.mkdir(self.there)
        self.enterContext(patch.object(server, "CC", str(self.root)))
        self.enterContext(patch.object(server, "PATHS", {}))
        self.enterContext(patch.object(server.actions, "SESS", str(self.root / "sess")))
        self.enterContext(patch.object(server, "distill_guard"))
        self.store = Mock()
        self.enterContext(patch.object(server.skills_api, "require", return_value=SimpleNamespace(STORE=self.store)))
        self.resume = self.enterContext(patch.object(server, "resume_fork", side_effect=lambda sid, *a, **k: {
            "ok": True, "sid": sid, "job": "j"}))
        self.queue = self.enterContext(patch.object(server, "queue_message"))
        folder = self.root / "projects" / server.claude_project_folder(self.here)
        folder.mkdir(parents=True)
        self.source = folder / f"{self.sid}.jsonl"
        self.source.write_text(json.dumps({"type": "user", "cwd": self.here}) + "\n")
        self.fork = "44444444-4444-4444-8444-444444444444"

        def strip(path, mode, keep):
            (folder / f"{self.fork}.jsonl").write_text(Path(path).read_text())
            return self.fork, {}

        self.slim = self.enterContext(patch.object(server.slim, "slim", side_effect=strip))

    def ask(self, **body):
        return server.api_fork({"sid": self.sid, "mode": "strip", "task": "Write the installer README", "cwd": self.here,
                                **body})

    def test_a_new_session_for_the_task_next_to_the_untouched_source(self):
        before = self.source.read_text()
        result = self.ask()
        self.assertEqual(result["fork"], self.fork)
        self.store.mark_fork.assert_called_once_with(self.fork, self.sid, "Write the installer README")
        self.assertEqual(self.resume.call_args.kwargs["cwd"], self.here)
        self.queue.assert_called_once_with(self.fork, "Write the installer README", [], [], None)
        self.assertEqual(self.source.read_text(), before)

    def test_into_another_folder_without_starting(self):
        self.ask(cwd=self.there, start=False, name="Docs")
        moved = self.root / "projects" / server.claude_project_folder(self.there) / f"{self.fork}.jsonl"
        self.assertTrue(moved.is_file())
        self.assertEqual(self.resume.call_args.kwargs, {"name": "Docs", "cwd": self.there})
        self.queue.assert_not_called()

    def test_needs_a_task_and_a_real_folder(self):
        for body in ({"task": " "}, {"cwd": str(self.root / "missing")}, {"mode": "everything"}):
            with self.assertRaises(ValueError):
                self.ask(**body)
        self.slim.assert_not_called()


class ForkTitleTest(unittest.TestCase):
    def test_a_fork_for_another_task_keeps_its_title_to_itself(self):
        view = SimpleNamespace(ids={"fork": "fork"}, data={"branches": {"fork": {"forked_from": "src"}}},
                               facts={}, lineage_members=lambda sid: [])
        view.id_of = lambda sid: view.ids.get(sid, sid)
        heads = {"src": {"ai-title": "Bakery"}, "fork": {"custom-title": "Installer README"}, "strip": {"custom-title": "Bakery (Stripped)"}}
        self.assertEqual(set(server.title_heads(view, "src", heads)), {"src", "strip"})
        self.assertEqual(set(server.title_heads(view, "fork", heads)), {"src", "fork", "strip"})


class HelperProcessTest(unittest.TestCase):
    def test_the_claude_that_only_trusts_a_folder_is_not_a_session(self):
        rows = [{"pid": 1, "sessionId": "a"}, {"pid": 2, "sessionId": "b"}]
        with patch.object(server, "_live_cache", {"at": time.time(), "rows": rows}), patch.object(server.driver, "HELPERS", {2}):
            self.assertEqual(server.live(), rows[:1])


class TakenInTest(unittest.TestCase):
    def test_accented_file_name_is_found_after_claude_reads_it_from_its_queue(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()), "t.jsonl")
        path.write_text(json.dumps({"type": "queue-operation", "operation": "remove",
                                    "content": "see /Users/demo/M\u00fcller.pdf"}) + "\n")
        self.assertTrue(server.taken_in(path, 0, "see /Users/demo/Mu\u0308ller.pdf"))
        self.assertFalse(server.taken_in(path, 0, "see /Users/demo/Muller.pdf"))


class ForkLaunchRaceTest(unittest.TestCase):
    fork = "5" * 8 + "-5555-5555-5555-555555555555"
    extra = "6" * 8 + "-6666-6666-6666-666666666666"

    def test_fork_opened_by_slim_and_by_a_message_at_once_starts_one_job(self):
        started, running = [], {}

        def resume(sid, *_args, **_kwargs):
            started.append(sid)
            time.sleep(0.05)
            running[sid] = {"kind": "bg", "jobId": "job"}
            return {"ok": True, "sid": sid, "job": "job"}

        with (tempfile.TemporaryDirectory() as temp, patch.object(server.actions, "SESS", temp),
              patch.object(server, "resume_claude", side_effect=resume),
              patch.object(server.driver, "registry_record", side_effect=running.get)):
            results = []
            threads = [threading.Thread(target=lambda: results.append(server.resume_fork(self.fork, "", {})))
                       for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
        self.assertEqual(started, [self.fork])
        self.assertEqual([(r["sid"], r["job"]) for r in results], [(self.fork, "job")] * 2)

    def test_extra_copy_of_a_running_session_is_closed(self):
        actions = server.actions
        with (tempfile.TemporaryDirectory() as cwd, patch.object(actions, "jobs", return_value={}),
              patch.object(actions, "session_folder", return_value=cwd),
              patch.object(actions, "_launch_flags", return_value=[]), patch.object(actions, "_job_of", return_value="extra"),
              patch.object(actions.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")),
              patch.object(actions, "_verified_launch", return_value=self.extra),
              patch.object(actions.driver, "registry_record", side_effect=[None, {"jobId": "job"}]),
              patch.object(actions, "_remember_launch") as remember, patch.object(actions, "stop") as stop):
            with self.assertRaisesRegex(ValueError, "already running"):
                actions.resume(self.fork, cwd)
        stop.assert_called_once_with("extra", profile=server.claude_profiles.get())
        remember.assert_not_called()


class FilePathTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.docs = (root / "home" / "Documents" / "purchases")
        self.docs.mkdir(parents=True)
        self.cwd = root / "repo"
        self.cwd.mkdir()
        self.enterContext(patch.object(server, "session_project", return_value=str(self.cwd)))
        self.enterContext(patch.object(server, "REVEAL_ROOTS", (str(root / "home"),)))
        self.enterContext(patch.dict(os.environ, {"HOME": str(root / "home")}))
        self.outside = root / "outside"
        self.outside.mkdir()

    def test_relative_paths_prefer_absolute_mentions_and_fall_back_to_cwd(self):
        (self.cwd / ".git").mkdir()  # isolate the fixture even when TMPDIR is inside the sess checkout
        for folder in (self.docs, self.cwd, self.outside):
            (folder / "listing.pdf").touch()
        (self.docs / "NOTES.md").touch()
        (self.docs / "escape").symlink_to(self.outside, target_is_directory=True)
        request = {"sid": "fixture", "path": "listing.pdf"}
        for mention in ("~/Documents/purchases/", str(self.docs), str(self.docs / "NOTES.md")):
            result = server.api_resolve_path({**request, "extra_bases": [mention]})
            self.assertEqual(result["path"], str(self.docs / "listing.pdf"))
        for invalid in ("Documents/purchases", str(self.outside), str(self.docs / "escape"), None):
            result = server.api_resolve_path({**request, "extra_bases": [invalid]})
            self.assertEqual(result["path"], str(self.cwd / "listing.pdf"))
        (self.cwd / "escape").mkdir()
        (self.cwd / "escape" / "listing.pdf").touch()
        result = server.api_resolve_path({**request, "path": "escape/listing.pdf",
                                          "extra_bases": [str(self.docs)]})
        self.assertEqual(result["path"], str(self.cwd / "escape" / "listing.pdf"))

    def test_planned_path_returns_existing_parent_without_indexing(self):
        parent = self.cwd / "trainers" / "coordination" / "voice-samples"
        parent.mkdir(parents=True)
        planned = parent / "t3-test" / "audio"
        with patch.object(server, "_project_path_index") as index:
            for path in ("coordination/voice-samples/t3-test/audio/", str(planned)):
                self.assertEqual(server.api_resolve_path({"sid": "fixture", "path": path}),
                                 {"kind": "missing", "parent": str(parent)})
            index.assert_not_called()

    def test_path_that_repeats_the_project_folder_name_resolves_inside_it(self):
        # "site/site-web/draft/out/index.html" written from ~/github while the session runs in ~/github/site,
        # which also has an unrelated site/ subfolder: the literal path pointed there and showed "Not created yet".
        name = self.cwd.name
        page = self.cwd / "site" / "out" / "index.html"
        page.parent.mkdir(parents=True)
        page.write_text("<html>")
        (self.cwd / name).mkdir()
        with patch.object(server, "_project_path_index", return_value=[]):
            found = server.api_resolve_path({"sid": "fixture", "path": f"{name}/site/out/index.html"})
        self.assertEqual(found["path"], str(page))
        literal = self.cwd / name / "site" / "out" / "index.html"
        literal.parent.mkdir(parents=True)
        literal.write_text("<html>")
        with patch.object(server, "_project_path_index", return_value=[]):
            found = server.api_resolve_path({"sid": "fixture", "path": f"{name}/site/out/index.html"})
        self.assertEqual(found["path"], str(literal))     # a literal match still wins

    def test_codex_tool_root_gets_its_own_path_index(self):
        nested = self.cwd / "trainers"
        tool_dir = nested / "tools"
        tool_dir.mkdir(parents=True)
        (nested / ".git").touch()
        deeper = nested / "src"
        deeper.mkdir()
        path = deeper / "guide.md"
        path.touch()
        rollout = self.cwd / "rollout.jsonl"
        rollout.write_text(json.dumps({"payload": {"workdir": str(tool_dir)}}) + "\n")
        with (patch.dict(server.BRIDGE.threads, {"fixture": {"path": str(rollout)}}),
              patch.object(server, "_project_path_index", side_effect=lambda root, _cwd: server._scan_path_index(root)) as index):
            found = server.api_resolve_path({"sid": "codex:fixture", "path": "guide.md"})
            self.assertEqual(found["path"], str(path))
            index.assert_called_once_with(str(nested), str(self.cwd))

    def test_partial_index_can_resolve_a_match_and_return_a_parent_on_miss(self):
        path = self.cwd / "src" / "guide.md"
        path.parent.mkdir()
        path.touch()
        index = server.ProjectPathIndex({path.name: [(str(path), False)]}, {}, 0, 0, True)
        with patch.object(server, "_project_path_index", return_value=index):
            found = server.api_resolve_path({"sid": "fixture", "path": path.name})
            self.assertEqual(found["path"], str(path))
            missing = server.api_resolve_path({"sid": "fixture", "path": "unknown.md"})
            self.assertEqual(missing, {"kind": "missing", "parent": str(self.cwd), "uncertain": True})

    def test_staggered_index_builds_do_not_keep_searching_on_a_miss(self):
        nested = self.cwd / "trainers"
        nested.mkdir()
        indexes = [server.ProjectPathIndex({}, {}, 8, 8, False),
                   server.ProjectPathIndex({}, {}, 9.5, 9.5, True)]
        with (patch.object(server, "_session_work_dirs", return_value=[str(nested)]),
              patch.object(server, "_project_path_index", side_effect=indexes) as lookup,
              patch.object(server.time, "monotonic", return_value=10)):
            result = server.api_resolve_path({"sid": "fixture", "path": "unknown.md"})
            self.assertEqual(result, {"kind": "missing", "parent": str(self.cwd), "uncertain": True})
            self.assertEqual(lookup.call_count, 2)

    def test_reveal_opens_directories_and_selects_files_and_packages(self):
        dotted = self.docs / "folder.with-dots"
        app = self.docs / "Fixture.app"
        file = self.docs / "NOTES.md"
        dotted.mkdir()
        app.mkdir()
        file.touch()
        with patch.object(server.subprocess, "Popen") as start:
            start.return_value.communicate.return_value = (None, "")
            start.return_value.returncode = 0
            for path, opts in ((self.docs, []), (dotted, []), (app, ["-R"]), (file, ["-R"])):
                self.assertEqual(server.api_reveal({"path": str(path), "directory": True})["path"], str(path))
                self.assertEqual(start.call_args.args[0], ["/usr/bin/open", *opts, str(path)])

    def test_only_existing_html_files_open_in_the_browser(self):
        page, script, folder = self.docs / "page.html", self.docs / "run.command", self.docs / "site.html.d"
        page.touch()
        script.touch()
        folder.mkdir()
        with patch.object(server.subprocess, "Popen") as start:
            start.return_value.communicate.return_value = (None, "")
            start.return_value.returncode = 0
            server.api_reveal({"path": str(page), "browser": True})
            self.assertEqual(start.call_args.args[0], ["/usr/bin/open", str(page)])
            start.reset_mock()
            for path in (script, folder, self.docs / "gone.html"):
                with self.assertRaisesRegex(ValueError, "Only existing HTML"):
                    server.api_reveal({"path": str(path), "browser": True})
            start.assert_not_called()

    def test_open_shows_documents_in_their_app_and_never_runs_a_script(self):
        folder = self.docs / "Fixture.app"
        folder.mkdir()
        with patch.object(server.subprocess, "Popen") as start:
            start.return_value.communicate.return_value = (None, "")
            start.return_value.returncode = 0
            for name, opts in (("a.PNG", []), ("b.pdf", []), ("c.md", []), ("d.command", ["-t"]), ("e.py", ["-t"]),
                               ("f.webloc", ["-t"]), ("png", ["-t"])):
                (self.docs / name).touch()
                with self.subTest(name=name):
                    server.api_reveal({"path": str(self.docs / name), "open": True})
                    self.assertEqual(start.call_args.args[0], ["/usr/bin/open", *opts, str(self.docs / name)])
            start.reset_mock()
            for path in (folder, self.docs / "gone.png"):
                with self.assertRaisesRegex(ValueError, "Only existing files"):
                    server.api_reveal({"path": str(path), "open": True})
            start.assert_not_called()

    def test_reveal_timeout_returns_pending_and_document_denials_explain_permission(self):
        with (patch.object(server.subprocess, "Popen") as start,
              patch.object(server.threading, "Thread") as thread):
            process = start.return_value
            process.communicate.side_effect = subprocess.TimeoutExpired("open", 2)
            self.assertIn("still opening", server.api_reveal({"path": str(self.docs)})["note"])
            process.communicate.assert_called_once_with(timeout=2)
            thread.assert_called_once_with(target=process.communicate, daemon=True)
            thread.return_value.start.assert_called_once_with()
            process.communicate.side_effect = None
            process.communicate.return_value = (None, "Operation not permitted")
            process.returncode = 1
            with self.assertRaisesRegex(ValueError, "Documents Folder.*Python.*Files & Folders"):
                server.api_reveal({"path": str(self.docs)})


class StoppedByErrorTest(unittest.TestCase):
    def ends(self, *rows):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "s.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return server.transcript.stopped_by_error(str(path), server.stat_key(str(path)))

    def test_only_an_error_nothing_came_after(self):
        def said(text, **more):
            return dict(type="assistant", message=dict(role="assistant", content=[dict(type="text", text=text)]), **more)
        def asked(text, **more):
            return dict(type="user", message=dict(role="user", content=text), **more)
        full = said("Prompt is too long", isApiErrorMessage=True, error="invalid_request")
        self.assertEqual(self.ends(asked("go"), full), ("context", "Prompt is too long"))
        self.assertEqual(self.ends(full, dict(type="system", content="x"), asked("note", isMeta=True),
                                   said("sub", isSidechain=True))[0], "context")
        self.assertEqual(self.ends(said("You've hit your limit", isApiErrorMessage=True, error="rate_limit"))[0], "limit")
        self.assertEqual(self.ends(said("Please run /login", isApiErrorMessage=True, error="authentication_failed"))[0], "login")
        self.assertEqual(self.ends(said("API Error: 500", isApiErrorMessage=True))[0], "error")
        self.assertIsNone(self.ends(full, asked("continue")))
        self.assertIsNone(self.ends(full, asked("continue"), said("Going on.")))
        self.assertIsNone(self.ends(said("The error was: Prompt is too long")))


class NewSessionFolderTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = root / "home"
        self.home.mkdir()
        self.outside = root / "outside"
        self.outside.mkdir()
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        self.enterContext(patch.object(server.actions, "SESS", str(root / "state")))
        self.enterContext(patch.object(server.skills_api, "require"))
        self.start = self.enterContext(patch.object(server.BRIDGE, "start", return_value={
            "id": "test-thread", "first_turn": {"status": "not_requested"},
        }))

    def test_missing_folder_requires_explicit_creation(self):
        path = self.home / "nested" / "new"
        with self.assertRaisesRegex(ValueError, "Folder doesn't exist"):
            server.api_new({"cli": "codex", "cwd": str(path)})
        self.assertFalse(path.parent.exists())
        self.start.assert_not_called()
        result = server.api_new({"cli": "codex", "cwd": "~/nested/new", "create_folder": True})
        self.assertEqual(result["created_folder"], str(path))
        self.assertTrue(path.is_dir())
        self.assertEqual(self.start.call_args.args[0], str(path))

    def test_refuses_unsafe_creation_targets(self):
        library = self.home / "Library"
        library.mkdir()
        (self.home / "escape").symlink_to(self.outside, target_is_directory=True)
        (self.home / "library-link").symlink_to(library, target_is_directory=True)
        file = self.home / "file"
        file.touch()
        for path in (self.outside / "new", self.home / "library" / "new",
                     self.home / "escape" / "new", self.home / "library-link" / "new",
                     file, file / "new"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                server.api_new({"cli": "codex", "cwd": str(path), "create_folder": True})
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertEqual(list(library.iterdir()), [])
        self.start.assert_not_called()

    def test_truthy_non_boolean_cannot_create_a_folder(self):
        path = self.home / "new"
        with self.assertRaises(ValueError):
            server.api_new({"cli": "codex", "cwd": str(path), "create_folder": "true"})
        self.assertFalse(path.exists())
        self.start.assert_not_called()

    def test_launch_failure_reports_the_created_folder(self):
        path = self.home / "new"
        self.start.side_effect = ValueError("model unavailable")
        with self.assertRaisesRegex(ValueError, "Created folder.*model unavailable"):
            server.api_new({"cli": "codex", "cwd": str(path), "create_folder": True})
        self.assertTrue(path.is_dir())

    def test_claude_trusts_only_a_folder_created_by_that_request(self):
        start = self.enterContext(patch.object(server.driver, "trust_workspace"))
        normal = self.enterContext(patch.object(server.actions.subprocess, "run"))
        result = subprocess.CompletedProcess([], 0, "backgrounded · scratch-job", "")
        normal.return_value = result
        self.enterContext(patch.object(server.actions, "jobs", return_value={
            "test-session": {"id": "scratch-job", "sessionId": "test-session"},
        }))
        self.enterContext(patch.object(server.actions, "_remember_launch"))
        path = self.home / "new"
        body = {"cwd": str(path), "create_folder": True, "perm": "bypassPermissions", "prompt": "Hello"}
        self.assertEqual(server.api_new(body)["created_folder"], str(path))
        start.assert_called_once()
        self.assertEqual(start.call_args.args[0], str(path))
        normal.assert_called_once()
        self.assertIn("Hello", normal.call_args.args[0])
        self.assertNotIn("created_folder", server.api_new(body))
        start.assert_called_once()
        self.assertEqual(normal.call_count, 2)


class ClaudeWorkspaceTrustTest(unittest.TestCase):
    def setUp(self):
        self.cwd = os.path.realpath(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = os.stat(self.cwd)
        self.terminal = self.enterContext(patch.object(server.driver, "_Terminal")).return_value
        self.terminal.closed = False
        self.rows = self.enterContext(patch.object(server.driver, "_visible_rows"))
        self.saved = self.enterContext(patch.object(server.driver, "_workspace_trust_saved", return_value=False))

    def dialog(self, path, selected="No, exit"):
        choices = ["No, exit", "Yes, I trust this folder"]
        return ["Accessing workspace:", "", path, "", "Quick safety check: Is this a project you created or one you trust?",
                *(("❯ " if choice == selected else "  ") + choice for choice in choices),
                "", "Enter to confirm · Esc to cancel"]

    def launch(self):
        return server.driver.trust_workspace(self.cwd)

    def test_selects_then_confirms_the_verified_trust_option(self):
        def pump(secs, until=None):
            keys = [call.args[0] for call in self.terminal.write.call_args_list]
            if keys.count(b"\x03") == 2:
                self.terminal.closed = True
                self.saved.return_value = True
            selected = "Yes, I trust this folder" if keys else "No, exit"
            self.rows.return_value = [] if b"\r" in keys else self.dialog(self.cwd, selected)
            return bool(until and until())

        self.terminal.pump.side_effect = pump
        self.terminal.process.wait.return_value = 0
        self.assertTrue(self.launch())
        self.assertEqual([call.args for call in self.terminal.write.call_args_list],
                         [(b"\x1b[B",), (b"\r",), (b"\x03",), (b"\x03",)])
        self.terminal.close.assert_called_once()

    def test_does_not_confirm_a_different_workspace(self):
        self.rows.return_value = self.dialog(self.cwd + "-other")
        self.terminal.pump.return_value = True
        with self.assertRaises(server.driver.DriverError):
            self.launch()
        self.terminal.write.assert_not_called()

    def test_does_not_press_enter_if_the_selection_did_not_change(self):
        self.rows.return_value = self.dialog(self.cwd)
        self.terminal.pump.side_effect = [True, False, False]
        with self.assertRaises(server.driver.DriverError):
            self.launch()
        self.terminal.write.assert_called_once_with(b"\x1b[B")

    def test_does_not_press_enter_if_the_screen_resets_after_selection(self):
        self.rows.side_effect = [self.dialog(self.cwd), self.dialog(self.cwd)]
        self.terminal.pump.side_effect = [True, False, True, False]
        with self.assertRaisesRegex(server.driver.DriverError, "selection changed"):
            self.launch()
        self.terminal.write.assert_called_once_with(b"\x1b[B")

    def test_times_out_without_typing_on_an_unrecognized_screen(self):
        self.terminal.pump.return_value = False
        self.rows.return_value = ["❯ Enter a message"]
        with self.assertRaisesRegex(server.driver.DriverError, "Timed out"):
            self.launch()
        self.terminal.write.assert_not_called()
        self.terminal.close.assert_called_once()


class WorkspaceTrustRecoveryTest(unittest.TestCase):
    sid = "12345678-1234-1234-1234-123456789abc"

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cwd = root / "work"
        self.cwd.mkdir()
        self.path = root / f"{self.sid}.jsonl"
        self.path.write_text(json.dumps({"sessionId": self.sid, "cwd": str(self.cwd)}) + "\n")
        self.enterContext(patch.object(server, "TOKEN", "test-token"))
        self.enterContext(patch.object(server, "HOME", str(root)))
        self.enterContext(patch.object(server, "STORE", None))
        self.enterContext(patch.object(server.actions, "SESS", str(root / "state")))
        self.enterContext(patch.object(server.actions, "LAUNCHED", str(root / "state" / "launched.json")))
        self.enterContext(patch.object(server, "history", return_value={}))
        self.enterContext(patch.object(server, "resume_title", return_value="scratch-sess-fix31-resume"))
        self.enterContext(patch.object(server.actions, "rebind_claude"))
        self.enterContext(patch.object(server.actions.DIALOGS, "bump"))
        self.trust = self.enterContext(patch.object(server.driver, "trust_workspace"))
        self.run = self.enterContext(patch.object(server.actions.subprocess, "run"))
        self.holder = self.enterContext(patch.object(server.driver, "registry_record"))
        self.jobs = self.enterContext(patch.object(server.actions, "jobs"))
        self.untrusted = subprocess.CompletedProcess([], 1, "",
            f"Workspace not trusted. Run `claude` in {self.cwd} once and accept the trust prompt, then retry.\n")

    def test_resume_retries_same_session_after_verified_transcript_folder_is_trusted(self):
        self.holder.side_effect = [None, None, {"jobId": "scratch-job"}]
        self.jobs.side_effect = [{}, {}, {self.sid: {"id": "scratch-job"}}]
        self.run.side_effect = [self.untrusted, subprocess.CompletedProcess([], 0, "backgrounded · scratch-job", "")]
        result = server.resume_claude(self.sid, str(self.path), {})
        self.assertEqual(result["sid"], self.sid)
        self.assertTrue(result["trust_status"].endswith("(first use from Simmer)"))
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual(self.run.call_args_list[0], self.run.call_args_list[1])
        self.trust.assert_called_once()

    def test_second_refusal_does_not_open_another_trust_prompt_or_retry_again(self):
        self.holder.return_value = None
        self.jobs.return_value = {}
        self.run.return_value = self.untrusted
        with self.assertRaisesRegex(ValueError, "hasn't worked in this folder"):
            server.resume_claude(self.sid, str(self.path), {})
        self.assertEqual(self.run.call_count, 2)
        self.trust.assert_called_once()

    def test_unknown_folder_requires_ticket_bound_to_that_folder(self):
        self.path.write_text(json.dumps({"sessionId": self.sid, "cwd": str(self.cwd) + "-other"}) + "\n")
        self.holder.return_value = None
        self.jobs.return_value = {}
        self.run.return_value = self.untrusted
        with self.assertRaisesRegex(ValueError, "hasn't worked in this folder") as caught:
            server.resume_claude(self.sid, str(self.path), {}, cwd=str(self.cwd))
        self.assertEqual(self.run.call_count, 1)
        self.trust.assert_not_called()
        offer = server.workspace_error(caught.exception)["trust"]
        second = self.cwd.parent / "other"
        second.mkdir()
        with self.assertRaises(ValueError):
            server.api_trust_workspace({**offer, "cwd": str(second)})
        self.trust.assert_not_called()
        self.assertIn("trusted ", server.api_trust_workspace(offer)["trust_status"])
        self.trust.assert_called_once()


class CodexReleaseEndpointTest(unittest.TestCase):
    def setUp(self):
        self.bridge = self.enterContext(patch.object(server.BRIDGE, 'close', return_value=True))   # archive+unarchive unloads
        self.old_token = server.TOKEN
        self.old_port = server.Handler.port
        server.TOKEN = 'fixture-token'
        self.addCleanup(setattr, server, 'TOKEN', self.old_token)
        self.addCleanup(setattr, server.Handler, 'port', self.old_port)
        self.httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        server.Handler.port = self.httpd.server_port
        self.addCleanup(self.httpd.server_close)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.httpd.shutdown)

    def post(self, token='fixture-token', sid='codex:thread-fixture'):
        port = self.httpd.server_port
        data = json.dumps({'sid': sid}).encode()
        request = Request(f'http://127.0.0.1:{port}/api/codex/release', data=data, method='POST', headers={
            'Content-Type': 'application/json',
            'Host': f'127.0.0.1:{port}',
            'Origin': f'http://127.0.0.1:{port}',
            'X-Sess-Token': token,
        })
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())

    def test_authenticated_release_keeps_thread_resumable(self):
        status, body = self.post()
        self.assertEqual(status, 200)
        self.assertEqual(body, {'ok': True, 'released': True})
        self.bridge.assert_called_once_with('thread-fixture')

    def test_release_requires_the_per_launch_token(self):
        with self.assertRaises(HTTPError) as error:
            self.post(token='wrong')
        self.assertEqual(error.exception.code, 403)
        error.exception.close()
        self.bridge.assert_not_called()

    def test_release_rejects_non_codex_session_ids(self):
        with self.assertRaises(HTTPError) as error:
            self.post(sid='claude-session')
        self.assertEqual(error.exception.code, 400)
        error.exception.close()
        self.bridge.assert_not_called()


class OpenTerminalEndpointTest(unittest.TestCase):
    claude = '1a2b3c4d-1234-1234-1234-123456789abc'
    codex = 'codex:019b1904-5678-7abc-9def-123456789abc'

    def setUp(self):
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Vic's $(notes) folder"
        self.cwd.mkdir()
        # Exercise the default layout without inheriting the caller's profiles or state.
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(self.cwd.parent), "SESS_CLAUDE_HOME": str(self.cwd.parent / ".claude"),
            "SESS_DIR": str(self.cwd.parent / "state"),
        }))
        self.row = dict(sid=self.claude, cli='claude', job='1234abcd', cwd=str(self.cwd))
        rows = [self.row, dict(sid=self.codex, cli='codex', cwd=str(self.cwd))]
        self.collect = self.enterContext(patch.object(server, 'collect', return_value={
            'projects': [{'sessions': rows}],
        }))
        self.enterContext(patch.object(server, '_snapshot', {}))
        self.enterContext(patch.object(server, 'TOKEN', 'fixture-token'))
        exists = os.path.exists
        self.iterm = True
        self.enterContext(patch.object(server.os.path, 'exists', side_effect=lambda path:
                                      self.iterm if path == '/Applications/iTerm.app' else exists(path)))
        self.enterContext(patch.object(server.shutil, 'which', side_effect=lambda name: f'/test bin/{name}'))
        self.osascript = self.enterContext(patch.object(server.subprocess, 'run',
                                                        return_value=subprocess.CompletedProcess([], 0)))
        self.httpd = self.enterContext(server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler))
        self.enterContext(patch.object(server.Handler, 'port', self.httpd.server_port))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)

    def post(self, sid, token='fixture-token', **fields):
        return self.post_json(dict(sid=sid, **fields), token)

    def post_json(self, payload, token='fixture-token'):
        origin = f'http://127.0.0.1:{self.httpd.server_port}'
        data = json.dumps(payload).encode()
        req = Request(origin + '/api/open-terminal?days=3650', data=data, headers={
            'Content-Type': 'application/json', 'Origin': origin, 'X-Sess-Token': token,
        })
        try:
            with urlopen(req, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def test_requires_token_before_looking_up_session(self):
        self.assertEqual(self.post(self.claude, token='wrong')[0], 403)
        self.collect.assert_not_called()
        self.osascript.assert_not_called()

    def test_runs_exactly_the_shown_command_in_the_session_folder(self):
        with patch.object(server, 'open_terminal', return_value={'ok': True}) as terminal:
            run = lambda command, sid=None: server.api_run_in_terminal({'sid': sid or self.claude, 'command': command}, 7)
            run(' ssh host cat /etc/key | pbcopy ')
            folder = shlex.quote(self.row['cwd'])
            terminal.assert_called_once_with(f'cd -- {folder} && ssh host cat /etc/key | pbcopy')
            run('echo "wow!x"')
            self.assertEqual(terminal.call_args.args[0], f"cd -- {folder} && zsh -c 'echo \"wow!x\"'")
            for command in ('rm -rf /tmp/x', 'ssh host sudo ls', 'find . -name a -delete', 'git push --force', 'echo a > b',
                            'cat list | xargs rm', '/bin/rm x', 'git reset --hard'):
                with self.subTest(command=command):
                    self.assertTrue(run(command)['typed'])
                    self.assertEqual(terminal.call_args.args[0], f"cd -- {folder} && print -rz -- {shlex.quote(command)}")
            for command in ('ssh host cat /etc/key | pbcopy', 'python3 x.py --confirm', 'npm run form', 'ls 2>&1', 'cat rm-list.txt'):
                with self.subTest(command=command):
                    self.assertFalse(run(command)['typed'])
            terminal.reset_mock()
            for command in (None, '', '  ', 'ls\nrm x', 'ls\r', 'ls \u202e x', 'ls\u200b', 'x' * 2001, ['ls']):
                with self.subTest(command=command), self.assertRaises(ValueError):
                    run(command)
            with self.assertRaisesRegex(ValueError, 'not found'):
                run('ls', '12345678-1234-1234-1234-123456789abc')
            terminal.assert_not_called()

    def test_run_in_terminal_needs_the_page_token(self):
        origin = f'http://127.0.0.1:{self.httpd.server_port}'
        request = Request(origin + '/api/run-in-terminal', data=json.dumps({'sid': self.claude, 'command': 'ls'}).encode(),
                          headers={'Content-Type': 'application/json', 'Origin': origin, 'X-Sess-Token': 'wrong'})
        with self.assertRaises(HTTPError) as refused:
            urlopen(request, timeout=5)
        self.assertEqual(refused.exception.code, 403)
        refused.exception.close()
        self.osascript.assert_not_called()

    def test_rejects_malformed_and_unknown_ids_and_invalid_jobs(self):
        for sid in (None, [], 'x; open', self.codex + '\n', '12345678-1234-1234-1234-123456789abc'):
            with self.subTest(sid=sid):
                code, body = self.post(sid)
                self.assertEqual(code, 400)
                self.assertRegex(body['error'], 'session ID|session was not found')
        for job in ('', [1], 'bad; open', '1234abcd\n'):
            with self.subTest(job=job):
                self.row['job'] = job
                self.assertEqual(self.post(self.claude, job='1234abcd')[0], 400)
        self.osascript.assert_not_called()

    def test_requires_an_object_as_the_request_body(self):
        for payload in (None, [], self.claude):
            with self.subTest(payload=payload):
                self.assertEqual(self.post_json(payload)[0], 400)
        self.collect.assert_not_called()
        self.osascript.assert_not_called()

    def test_rejects_an_unusable_working_directory(self):
        for cwd in ('?', str(self.cwd / 'missing'), str(self.cwd) + '\n', None):
            with self.subTest(cwd=cwd):
                self.row['cwd'] = cwd
                code, body = self.post(self.claude, cwd=str(self.cwd))
                self.assertEqual(code, 400)
                self.assertIn('working directory', body['error'])
        self.osascript.assert_not_called()

    def test_claude_opens_iterm_with_the_row_job_and_quoted_working_directory(self):
        status, _ = self.post(self.claude, job='aaaaaaaa', cwd='/somewhere/else', command='open anything')
        self.assertEqual(status, 200)
        self.collect.assert_called_once_with(3650)
        osascript, flag, script, command = self.osascript.call_args.args[0]
        self.assertEqual((osascript, flag), ('/usr/bin/osascript', '-e'))
        self.assertIn('create window with default profile', script)
        self.assertIn('write text commandText', script)
        self.assertIn('application id "com.googlecode.iterm2" is running', script)
        self.assertIn('set terminalWindow to window 1', script)
        self.assertEqual(shlex.split(command), ['cd', '--', str(self.cwd), '&&', '/usr/bin/env', '-u', 'CLAUDE_CONFIG_DIR', '/test bin/claude',
                                               'attach', '1234abcd'])

    def test_claude_attach_keeps_the_custom_a_home(self):
        custom = str(self.cwd.parent / "custom a")
        with patch.dict(os.environ, {"SESS_CLAUDE_HOME": custom}):
            self.assertEqual(self.post(self.claude)[0], 200)
        command = self.osascript.call_args.args[0][-1]
        self.assertEqual(shlex.split(command), [
            "cd", "--", str(self.cwd), "&&", "/usr/bin/env", "CLAUDE_CONFIG_DIR=" + custom,
            "/test bin/claude", "attach", "1234abcd",
        ])

    def test_codex_uses_terminal_app_when_iterm_is_absent(self):
        self.iterm = False
        self.assertEqual(self.post(self.codex)[0], 200)
        _, _, script, command = self.osascript.call_args.args[0]
        self.assertIn('do script commandText', script)
        self.assertIn('application id "com.apple.Terminal" is running', script)
        self.assertIn('do script commandText in window 1', script)
        self.assertEqual(shlex.split(command), ['cd', '--', str(self.cwd), '&&', '/test bin/codex',
                                               'resume', self.codex.removeprefix('codex:')])

    def test_automation_denial_names_the_permission_and_terminal(self):
        self.osascript.return_value = subprocess.CompletedProcess([], 1, stderr='Not authorized (-1743)')
        code, body = self.post(self.claude)
        self.assertEqual(code, 400)
        self.assertRegex(body['error'], 'System Settings.*Privacy & Security.*Automation.*iTerm')


class AgentOnlyTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write(self, name, *records):
        path = self.dir / name
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        return path

    @staticmethod
    def user(content, **fields):
        return {"type": "user", "message": {"content": content}, **fields}

    def test_claude_typed_machine_messages_do_not_count(self):
        messages = (
            "You are a fresh agent. First, register on the local agent chat: agent-chat register helper",
            "Read /workspace/docs/brief.md and do exactly that.",
            "[respawn] Your CLI was restarted into the stripped fork",
            "📨 agent-chat (helper):\nPlease continue",
            "[agent-chat] new message from helper",
            "Another Claude session sent a message:\nPlease continue",
            "[agent-chat keepalive] Cache check",
            "<task-notification><status>completed</status></task-notification>",
            "<command-name>/model</command-name><command-message>model</command-message>",
            "<local-command-stdout>Model updated</local-command-stdout>",
            "[sess park] Write PARK NOTES",
            "[sess distill c193bc100c34] Read the distill plan",
            "watchdog: retired idle worker helper after 4h",
        )
        path = self.write("claude.jsonl", *(self.user(s, promptSource="typed", origin={"kind": "human"})
                                           for s in messages),
                          self.user("Do this", promptSource="typed", isMeta=True),
                          self.user("Do this", origin={"kind": "human"}, isSidechain=True),
                          self.user("Do this", promptSource="queued", origin={"kind": "peer"}),
                          self.user("No origin fields"),
                          self.user([{"type": "tool_result", "content": "Do this"}], promptSource="typed"))
        self.assertTrue(transcript.agent_only(path))

    def test_claude_human_queued_typed_and_image_inputs_count(self):
        for i, record in enumerate((
            self.user("Read the release notes and send me your take.", promptSource="typed"),
            self.user("Read the previous paragraph and do exactly that.", promptSource="typed"),
            self.user("Go ahead with the fix.", promptSource="queued"),
            self.user("[sess distill c193bc100c34] Update only the current Smart distill plan. "
                      "Record rules in its JSON reply. Feedback:\nKeep the design notes.", promptSource="typed"),
            self.user([{"type": "image", "source": {"type": "base64", "data": "AAAA"}}],
                      origin={"kind": "human"}),
        )):
            with self.subTest(record=record):
                self.assertFalse(transcript.agent_only(self.write(f"{i}.jsonl", record)))

    @staticmethod
    def codex_message(text, role="user"):
        return {"type": "response_item", "payload": {"type": "message", "role": role,
                "content": [{"type": "input_text", "text": text}]}}

    def test_codex_context_and_queue_deliveries_do_not_count(self):
        path = self.write("codex.jsonl",
                          self.codex_message("# AGENTS.md instructions for /work\n\n<INSTRUCTIONS>"),
                          self.codex_message("<environment_context>\n  <cwd>/work</cwd>"),
                          self.codex_message("You are a fresh agent. First, register on the local agent chat"),
                          self.codex_message("📨 agent-chat (helper):\nPlease continue"),
                          self.codex_message("I have a real question", "assistant"),
                          {"type": "event_msg", "payload": {"type": "user_message",
                           "message": "[agent-chat] new task"}})
        self.assertTrue(transcript.agent_only(path, codex=True))
        with path.open("a") as stream:
            stream.write(json.dumps(self.codex_message("Could you explain that?")) + "\n")
        self.assertFalse(transcript.agent_only(path, codex=True))

    def test_codex_catalog_path_reads_compressed_rollout(self):
        try:
            from compression import zstd
        except ImportError:
            self.skipTest("requires stdlib zstd")
        path = self.dir / "rollout.jsonl"
        compressed = path.with_suffix(".jsonl.zst")
        compressed.write_bytes(zstd.compress(
            (json.dumps(self.codex_message("You are a fresh agent. First, register")) + "\n").encode()))
        self.assertTrue(transcript.agent_only(path, codex=True))
        compressed.write_bytes(zstd.compress(
            (json.dumps(self.codex_message("Please check the results.")) + "\n").encode()))
        self.assertFalse(transcript.agent_only(path, codex=True))

    def test_partial_append_and_replacement_invalidate_the_file_scan(self):
        path = self.write("claude.jsonl", self.user("[respawn] resumed", promptSource="typed"))
        self.assertTrue(transcript.agent_only(path))
        human = json.dumps(self.user("Here is my question", promptSource="typed"))
        with path.open("a") as stream:
            stream.write(human[:30])
        self.assertTrue(transcript.agent_only(path))
        with path.open("a") as stream:
            stream.write(human[30:] + "\n")
        self.assertFalse(transcript.agent_only(path))
        replacement = self.write("replacement.jsonl", self.user("[respawn] resumed", promptSource="typed"))
        replacement.replace(path)
        self.assertTrue(transcript.agent_only(path))
        path.write_text(human + "\n")
        self.assertFalse(transcript.agent_only(path))
        self.write(path.name, self.user("[respawn] " + "resumed " * 100, promptSource="typed"))
        self.assertTrue(transcript.agent_only(path))

    def test_older_branch_member_with_human_input_keeps_the_branch_visible(self):
        old = self.write("old.jsonl", self.user("Please help with this.", promptSource="typed"))
        head = self.write("new.jsonl", self.user("[respawn] rebooted", promptSource="typed"))
        heads = {sid: {"cwd": str(self.dir), "mtime": 1} for sid in ("old", "new")}
        row = server.make_row("old", "old", "new", list(heads), {}, "parked", heads,
                              {"old": old, "new": head}, {}, {}, {}, {}, {}, 1, {}, {}, [])
        self.assertIs(row.get("agent_only"), False)
        row = server.make_row("new", "new", "new", ["new"], {}, "active", {"new": heads["new"]},
                              {"new": head}, {}, {}, {}, {}, {}, 1, {}, {}, [])
        self.assertIs(row.get("agent_only"), True)
        server.apply_kept([row], {"branches": {"new": {"kept": True}}}, 0)
        self.assertIs(row["agent_only"], False)     # a star makes it the user's own


class TranscriptActivityTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory()), "parent.jsonl")
        self.path.touch()
        self.child_dir = self.path.with_suffix("") / "subagents"
        self.child_dir.mkdir(parents=True)
        self.proc_start = 1796600000
        self.holder = {"sessionId": "parent", "status": "idle", "_proc_start": self.proc_start}
        self.enterContext(patch.object(server, "live", return_value=[self.holder]))
        self.enterContext(patch.object(server, "session_dialog", return_value=None))
        self.enterContext(patch.object(server, "scan", return_value={"in_flight": False, "pending_tasks": {}}))

    def append(self, delay, record, path=None):
        timestamp = datetime.fromtimestamp(self.proc_start + delay, timezone.utc).isoformat()
        with (path or self.path).open("a") as stream:
            stream.write(json.dumps({**record, "timestamp": timestamp}) + "\n")

    def assistant(self, delay, *content, path=None, model="haiku", **fields):
        self.append(delay, {"type": "assistant", "message": {"content": content, "model": model}, **fields}, path)

    def call(self, delay, tool_id, name, inputs, path=None):
        self.assistant(delay, {"type": "tool_use", "id": tool_id, "name": name, "input": inputs}, path=path)

    def result(self, delay, tool_id, result, path=None, *, error=False):
        self.append(delay, {"type": "user", "toolUseResult": result, "message": {"content": [
            {"type": "tool_result", "tool_use_id": tool_id, "is_error": error, "content": "result"},
        ]}}, path)

    def launch(self, delay, task_id, path=None):
        self.call(delay, "tool-" + task_id, "Bash", {"command": "sleep 60"}, path)
        self.result(delay, "tool-" + task_id, {"backgroundTaskId": task_id}, path)

    def child(self, agent_id, finished=False):
        child = self.child_dir / f"agent-{agent_id}.jsonl"
        child.with_suffix(".meta.json").write_text(json.dumps({"finished": finished}))
        return child

    def activity(self):
        return server.transcript_activity("parent", str(self.path))

    def workflow(self, delay, task_id, run_id, name):
        tool_id = "tool-" + task_id
        self.call(delay, tool_id, "Workflow", {"name": name})
        self.result(delay, tool_id, {"status": "async_launched", "taskType": "local_workflow",
                                    "taskId": task_id, "runId": run_id, "workflowName": name})
        folder = self.child_dir / "workflows" / run_id
        folder.mkdir(parents=True)
        return folder

    def test_workflow_progress_follows_its_journal_and_agent_usage(self):
        run = self.workflow(1, "task-one", "wf_one", "Translate book")
        self.workflow(2, "task-two", "wf_two", "Proofread")
        self.launch(3, "shell")
        journal = run / "journal.jsonl"
        events = [
            {"type": "launched", "timestamp": (self.proc_start + 0.5) * 1000},
            {"type": "started", "agentId": "one", "label": "Chapter 1", "phase": "Translate"},
            {"type": "result", "agentId": "one"},
            {"type": "started", "agentId": "two", "label": "Review chapter 1", "phase": "Review"},
            {"type": "started", "agentId": "two", "label": "Review chapter 1", "phase": "Review"},
        ]
        partial = json.dumps({"type": "result", "agentId": "two"})
        journal.write_text("".join(json.dumps(r) + "\n" for r in events) + partial)
        child = run / "agent-one.jsonl"
        self.append(3, {"type": "assistant", "isSidechain": True, "message": {
            "usage": {"input_tokens": 40, "cache_read_input_tokens": 500, "output_tokens": 8},
        }}, child)
        initial = self.activity()
        self.assertEqual(len(initial["tasks"]), 1)
        self.assertEqual(initial["background_tasks"], 3)
        translation, proofread = initial["workflows"]
        self.assertEqual((translation["name"], translation["started"]), ("Translate book", self.proc_start + 0.5))
        self.assertEqual((translation["finished"], translation["total"], translation["tokens"]), (1, 2, 548))
        self.assertEqual(translation["phases"], [
            {"name": "Translate", "finished": 1, "total": 1},
            {"name": "Review", "finished": 0, "total": 1},
        ])
        self.assertEqual(translation["agents"][1], {
            "id": "two", "label": "Review chapter 1", "phase": "Review", "finished": False, "tokens": 0,
        })
        self.assertEqual((proofread["total"], proofread["tokens"]), (0, 0))
        self.assertEqual(self.activity(), initial)

        with journal.open("a") as stream:
            stream.write("\n")
        self.append(4, {"type": "assistant", "message": {
            "usage": {"input_tokens": 600, "output_tokens": 7},
        }}, run / "agent-two.jsonl")
        updated = self.activity()["workflows"][0]
        self.assertEqual((updated["finished"], updated["total"], updated["tokens"]), (2, 2, 1155))
        self.assertEqual(updated["phases"][1]["finished"], 1)

        finished = self.path.with_suffix("") / "workflows"
        finished.mkdir()
        (finished / "wf_one.json").write_text('{"status":"completed"}')
        self.assertEqual([w["id"] for w in self.activity()["workflows"]], ["wf_two"])
        self.append(5, {"type": "queue-operation", "operation": "enqueue", "content":
                        "<task-notification><task-id>task-two</task-id><status>failed</status></task-notification>"})
        self.assertEqual(self.activity()["workflows"], [])
        self.assertEqual(self.activity()["background_tasks"], 1)

    def test_workflow_transcript_paths_are_scoped_to_the_parent_and_run(self):
        normal = self.child("worker")
        run = self.workflow(1, "task", "wf_one", "Translate")
        self.assertEqual(server.subagent_transcript(self.path, "worker"), str(normal))
        self.assertEqual(server.subagent_transcript(self.path, "worker", "wf_one"), str(run / normal.name))
        self.assertIsNone(server.subagent_transcript(self.path, "../worker", "wf_one"))
        self.assertIsNone(server.subagent_transcript(self.path, "worker", "../wf_one"))
        self.holder["startedAt"] = (self.proc_start + 2) * 1000
        self.assertEqual(self.activity()["workflows"], [])

    def test_running_shells_require_a_current_process_launch_and_no_completion(self):
        self.launch(-10, "from-old-process")
        self.launch(1, "fast")
        self.append(2, {"type": "queue-operation", "operation": "enqueue", "content":
                        "<task-notification><task-id>fast</task-id><status>completed</status></task-notification>"})
        self.launch(3, "active")
        activity = self.activity()
        self.assertEqual(activity["background_tasks"], 1)
        self.assertEqual(activity["tasks"], [{"id": "active", "name": "Background task", "started": self.proc_start + 3}])

    def test_stop_matches_ids_in_tool_inputs_and_results(self):
        child = self.child("worker", finished=True)
        self.launch(1, "child-shell", child)
        self.launch(2, "parent-shell")
        self.call(3, "stop-child", "TaskStop", {"task_id": "child-shell"})
        self.result(4, "stop-child", "Stopped task")
        self.call(5, "stop-parent", "KillShell", {"shell_id": "parent-shell"})
        self.result(6, "stop-parent", "Already gone", error=True)
        self.assertEqual(self.activity()["background_tasks"], 1)
        self.call(7, "retry", "KillShell", {"shell_id": "parent-shell"})
        self.result(8, "retry", {"shellId": "parent-shell", "message": "Successfully killed shell"})
        self.assertEqual(self.activity()["background_tasks"], 0)

    def test_prewarmed_worker_uses_the_time_it_took_over_the_session(self):
        child = self.child("old-worker")
        self.launch(1, "old-parent-shell")
        self.launch(2, "old-child-shell", child)
        self.assistant(3, {"type": "text", "text": "Still working"}, path=child)
        self.assertEqual(self.activity()["background_tasks"], 2)
        self.holder["startedAt"] = (self.proc_start + 4) * 1000
        activity = self.activity()
        self.assertEqual(activity["background_tasks"], 0)
        self.assertEqual(activity["agents"], [])

    def test_finished_agents_do_not_count_as_running_even_with_live_shells(self):
        normal = self.child("normal", finished=True)
        failed = self.child("failed")
        self.launch(1, "normal-shell", normal)
        self.launch(1, "failed-shell", failed)
        self.assistant(2, {"type": "text", "text": "Prompt is too long"}, path=failed,
                       model="<synthetic>", isApiErrorMessage=True)
        activity = self.activity()
        agents = {agent["id"]: agent for agent in activity["agents"]}
        self.assertEqual(activity["background_tasks"], 2)
        self.assertTrue(agents["normal"]["finished"])
        self.assertEqual(agents["normal"]["waiting"], 1)
        self.assertTrue(agents["failed"]["finished"])
        self.assertTrue(agents["failed"]["error"])
        self.assertEqual(agents["failed"]["action"], "Prompt is too long")
        self.assertEqual(agents["failed"]["waiting"], 0)
        self.assistant(3, {"type": "text", "text": "Resumed"}, path=failed)
        agents = {agent["id"]: agent for agent in self.activity()["agents"]}
        self.assertFalse(agents["failed"]["finished"])

    def test_api_error_encodings_put_agents_in_the_finished_group(self):
        examples = [
            ("flag", "haiku", True, "Request failed"),
            ("synthetic", "<synthetic>", False, "Service unavailable"),
            ("length", "haiku", False, "API Error: Prompt is too long"),
        ]
        for agent_id, model, flag, error in examples:
            self.assistant(1, {"type": "text", "text": error}, path=self.child(agent_id),
                           model=model, isApiErrorMessage=flag)
        agents = {agent["id"]: agent for agent in self.activity()["agents"]}
        for agent_id, _, _, error in examples:
            self.assertTrue(agents[agent_id]["finished"])
            self.assertEqual(agents[agent_id]["action"], error)


class ElicitationTest(unittest.TestCase):
    schema = {"type": "object", "required": ["approved", "name"], "properties": {
        "approved": {"type": "boolean", "default": False},
        "name": {"type": "string", "minLength": 2},
        "amount": {"type": "integer", "minimum": 1, "maximum": 4},
        "choice": {"type": "string", "oneOf": [{"const": "standard", "title": "Standard"}]},
        "tags": {"type": "array", "items": {"anyOf": [{"const": "local", "title": "Local"}]}},
    }}
    values = {"approved": False, "name": "Zoë", "amount": 2, "choice": "standard", "tags": ["local"]}

    def setUp(self):
        self.hub = server.actions.Dialogs()
        self.event = dict(hook_event_name="Elicitation", session_id="claude-fixture", mcp_server_name="fixture",
                          message="Review", requested_schema=self.schema, mode="form")

    def test_form_accepts_typed_values_before_claude_opens_its_terminal_dialog(self):
        rid = self.hub.add(self.event)
        card, = self.hub.pending()
        self.assertEqual(card["tool"], "elicitation")
        self.assertEqual(card["input"]["fields"][0]["default"], False)
        self.assertEqual(card["input"]["fields"][3]["choices"], [{"value": "standard", "title": "Standard"}])
        for invalid in ({}, {**self.values, "approved": 0}, {**self.values, "amount": 4.5},
                        {**self.values, "name": "x"}, {**self.values, "tags": ["local", "local"]},
                        {**self.values, "extra": True}):
            with self.assertRaises(ValueError):
                self.hub.answer(rid, {"action": "accept", "content": invalid})
        self.hub.answer(rid, {"action": "accept", "content": self.values})
        self.assertEqual(self.hub.wait(rid), {"hookSpecificOutput": {
            "hookEventName": "Elicitation", "action": "accept", "content": self.values}})
        self.assertEqual(self.hub.pending(), [])
        with self.assertRaises(ValueError):
            self.hub.answer(rid, {"action": "decline"})

    def test_non_accept_answers_and_terminal_fallback(self):
        for action in ("decline", "cancel"):
            rid = self.hub.add(self.event)
            self.hub.answer(rid, {"action": action, "content": self.values})
            self.assertEqual(self.hub.wait(rid), {"hookSpecificOutput": {
                "hookEventName": "Elicitation", "action": action}})
        rid = self.hub.add({**self.event, "mode": "url", "url": "https://example.test/"})
        with self.assertRaises(ValueError):
            self.hub.answer(rid, {"action": "accept", "content": {}})
        self.hub.answer(rid, {"action": "defer"})
        self.assertEqual(self.hub.wait(rid), {"gone": True})
        rid = self.hub.add({**self.event, "requested_schema": {"type": "array"}})
        self.assertIsNone(self.hub.pending()[0]["input"]["fields"])
        with self.assertRaises(ValueError):
            self.hub.answer(rid, {"action": "accept", "content": {}})
        self.hub.close_elicitation(rid, self.event["session_id"])
        self.assertEqual(self.hub.wait(rid), {"gone": True})

    def test_result_and_expired_lease_only_remove_the_matching_card(self):
        rid = self.hub.add({**self.event, "elicitation_id": "first"})
        other = self.hub.add({**self.event, "elicitation_id": "second"})
        self.hub.note({**self.event, "hook_event_name": "ElicitationResult", "elicitation_id": "first"})
        self.assertEqual(self.hub.wait(rid), {"gone": True})
        self.assertEqual([d["id"] for d in self.hub.pending()], [other])
        self.hub.items[other]["lease"] = 0
        self.assertEqual(self.hub.wait(other), {"gone": True})
        self.assertEqual(self.hub.pending(), [])

    def test_dead_hook_removes_its_card_without_answering(self):
        rid = self.hub.add({**self.event, "hook_pid": 42})
        with patch.object(server.actions.os, "kill", side_effect=ProcessLookupError) as probe:
            self.assertEqual(self.hub.wait(rid), {"gone": True})
            probe.assert_called_once_with(42, 0)
        self.assertEqual(self.hub.pending(), [])

    def test_formats_and_ranges_are_checked_before_acceptance(self):
        schema = {"type": "object", "properties": {
            "email": {"type": "string", "format": "email", "maxLength": 20},
            "date": {"type": "string", "format": "date"},
            "timestamp": {"type": "string", "format": "date-time"},
            "site": {"type": "string", "format": "uri"},
        }}
        content = {"email": "sample@example.test", "date": "2024-02-29", "timestamp": "2024-02-29T22:30:00Z",
                   "site": "https://example.test/"}
        rid = self.hub.add({**self.event, "requested_schema": schema})
        for key, bad in (("email", "x"), ("email", "longer-than-20@example.test"), ("date", "2025-02-29"),
                         ("timestamp", "2024-02-29T22:30:00"), ("site", "example.test")):
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                self.hub.answer(rid, {"action": "accept", "content": {**content, key: bad}})
        self.hub.answer(rid, {"action": "accept", "content": content})
        self.assertEqual(self.hub.wait(rid)["hookSpecificOutput"]["content"], content)

    def test_codex_uses_the_same_form_and_sends_a_json_rpc_result(self):
        changed = threading.Event()
        bridge = codex_bridge.Bridge(on_change=changed.set)
        bridge.client = SimpleNamespace(alive=True, respond=Mock())
        bridge.generation = object()
        params = dict(threadId="fixture", serverName="fixture", mode="form", message="Review",
                      requestedSchema=self.schema)
        for wire_id, action, values in ((1, "accept", self.values), (2, "decline", None),
                                        (3, "cancel", None), (4, None, None)):
            changed.clear()
            worker = threading.Thread(target=bridge._request, args=(bridge.generation, wire_id,
                                      "mcpServer/elicitation/request", params), daemon=True)
            worker.start()
            self.assertTrue(changed.wait(1))
            card, = bridge.dialogs()
            self.assertEqual(card["tool"], "elicitation")
            self.assertEqual(card["sid"], "codex:fixture")
            if action:
                bridge.answer(card["id"], {"action": action, "content": values})
                bridge.client.respond.assert_called_with(wire_id, {"action": action, "content": values})
            else:
                bridge.client.respond.reset_mock()
                bridge._notify(bridge.generation, "serverRequest/resolved", {"requestId": wire_id})
                bridge.client.respond.assert_not_called()
            worker.join(1)
            self.assertFalse(worker.is_alive())
            self.assertEqual(bridge.dialogs(), [])

    def test_codex_url_confirmation_sends_accept_with_null_content(self):
        changed = threading.Event()
        bridge = codex_bridge.Bridge(on_change=changed.set)
        bridge.client = SimpleNamespace(alive=True, respond=Mock())
        bridge.generation = object()
        params = dict(threadId="fixture", serverName="fixture", mode="url", message="Authorize",
                      url="https://example.test/", elicitationId="fixture-url")
        worker = threading.Thread(target=bridge._request, args=(bridge.generation, 1,
                                  "mcpServer/elicitation/request", params), daemon=True)
        worker.start()
        self.assertTrue(changed.wait(1))
        card, = bridge.dialogs()
        self.assertEqual(card["input"]["url"], params["url"])
        bridge.answer(card["id"], {"action": "accept"})
        bridge.client.respond.assert_called_once_with(1, {"action": "accept", "content": None})
        worker.join(1)
        self.assertFalse(worker.is_alive())


class CodexBridgeReleaseTest(unittest.TestCase):
    def test_release_unsubscribes_and_remains_suppressed_from_refresh(self):
        calls = []

        class Client:
            alive = True

            @staticmethod
            def request(method, params, timeout=None):
                calls.append((method, params))
                if method == 'thread/unsubscribe':
                    return {'status': 'unsubscribed'}
                if method == 'thread/loaded/list':
                    return {'data': []}
                raise AssertionError(method)

        bridge = codex_bridge.Bridge()
        bridge.client = Client()
        bridge.generation = object()
        bridge.threads['thread-fixture'] = {'id': 'thread-fixture', 'status': {'type': 'idle'}}
        bridge.subscribed.add('thread-fixture')
        self.assertTrue(bridge.release('thread-fixture'))
        self.assertIn('thread-fixture', bridge.released)
        self.assertNotIn('thread-fixture', bridge.subscribed)
        self.assertEqual(calls[0], ('thread/unsubscribe', {'threadId': 'thread-fixture'}))


class RewoundTranscriptTest(unittest.TestCase):
    @staticmethod
    def user(uuid, parent, text):
        return {"type": "user", "uuid": uuid, "parentUuid": parent, "promptSource": "typed",
                "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}

    @staticmethod
    def assistant(uuid, parent, text):
        return {"type": "assistant", "uuid": uuid, "parentUuid": parent,
                "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}

    @staticmethod
    def queued(text, parent=None):
        record = {"type": "attachment", "attachment": {"type": "queued_command", "humanTurn": True,
                                                           "prompt": text}}
        if parent:
            record["parentUuid"] = parent
        return record

    @staticmethod
    def append(path, records):
        with open(path, "a") as f:
            for record in records:
                f.write(json.dumps(record) + "\n")

    def test_message_sent_while_working_keeps_its_picture(self):
        # "Send now" with a picture: Claude records it as a queued_command whose blocks are under "prompt".
        import base64
        png = base64.b64encode(b"\x89PNG fake").decode()
        record = {"type": "attachment", "attachment": {"type": "queued_command", "humanTurn": True, "prompt": [
            {"type": "text", "text": "[Image #1] look at this"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png}}]}}
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "midturn.jsonl")
            self.append(path, [self.user("u1", None, "first"), record])
            pos = os.path.getsize(path) - len(json.dumps(record)) - 1
            rows = transcript.rows_from_record(record, pos)
            self.assertEqual(rows[0]["k"], "prompt")
            self.assertEqual(rows[0]["images"], [{"pos": pos, "i": 1, "media": "image/png"}])
            self.assertEqual(transcript.image(path, pos, 1), ("image/png", b"\x89PNG fake"))

    def test_active_chain_hides_dropped_branch_and_keeps_queued_prompt(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "rewound.jsonl")
            self.append(path, [
                self.user("u1", None, "root prompt"),
                self.assistant("a1", "u1", "root answer"),
                self.user("old-u", "a1", "dropped prompt"),
                self.queued("dropped queued prompt"),
                self.assistant("old-a", "old-u", "dropped answer"),
                self.user("new-u", "a1", "edited prompt"),
                self.queued("active implicit queued prompt"),
                self.queued("active queued prompt", "new-u"),
                self.assistant("new-a", "new-u", "edited answer"),
                {"type": "last-prompt", "leafUuid": "new-a"},
            ])
            full = transcript.read_window(path, limit=50)
            self.assertEqual([(r["k"], r.get("text")) for r in full["rows"]], [
                ("prompt", "root prompt"), ("text", "root answer"),
                ("prompt", "edited prompt"), ("prompt", "active implicit queued prompt"),
                ("prompt", "active queued prompt"),
                ("text", "edited answer"),
            ])

            pages, before = [], None
            with patch.object(transcript, "WINDOW", 100):
                while True:
                    page = transcript.read_window(path, before=before, limit=2)
                    pages[0:0] = page["rows"]
                    if not page["start"]:
                        break
                    before = page["start"]
            self.assertEqual(pages, full["rows"])

    def test_message_claude_names_as_taken_back_is_hidden_even_after_bookkeeping_records(self):
        # Claude 2.1.352, Esc right after sending: the rewind leaf is the previous answer, and its stop-hook and
        # turn-duration records lie between that answer and the taken-back message.
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "taken-back.jsonl")
            self.append(path, [
                self.user("u1", None, "good morning"),
                self.assistant("a1", "u1", "morning news"),
                {"type": "system", "subtype": "stop_hook_summary", "uuid": "s1", "parentUuid": "a1"},
                {"type": "system", "subtype": "turn_duration", "uuid": "s2", "parentUuid": "s1"},
                self.user("u2", "s2", "any news on PGO optimization"),
                {"type": "attachment", "uuid": "at1", "parentUuid": "u2", "attachment": {}},
                {"type": "last-prompt", "lastPrompt": "any news on PGO optimization", "leafUuid": "at1"},
            ])
            before = transcript.read_window(path, limit=50)
            self.assertEqual([r.get("text") for r in before["rows"] if r["k"] in ("prompt", "text")],
                             ["good morning", "morning news", "any news on PGO optimization"])
            self.append(path, [{"type": "last-prompt", "lastPrompt": "any news on PGO optimization", "leafUuid": "a1",
                                "explicit": True, "rewound": True, "cutUuid": "u2"}])
            update = transcript.read_window(path, after=before["end"], limit=50)
            self.assertTrue(update["replace"])
            self.assertEqual([r.get("text") for r in update["rows"] if r["k"] in ("prompt", "text")],
                             ["good morning", "morning news"])
            self.assertEqual([r.get("text") for r in transcript.read_window(path, limit=50)["rows"]
                              if r["k"] in ("prompt", "text")], ["good morning", "morning news"])

    def test_new_rewind_signature_forces_poll_to_replace_old_branch(self):
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "rewound.jsonl")
            self.append(path, [
                self.user("u1", None, "root prompt"),
                self.assistant("a1", "u1", "root answer"),
                self.user("old-u", "a1", "dropped prompt"),
                self.assistant("old-a", "old-u", "dropped answer"),
                {"type": "last-prompt", "leafUuid": "old-a"},
            ])
            initial = transcript.read_window(path, limit=50)
            self.append(path, [
                self.user("new-u", "a1", "edited prompt"),
                self.assistant("new-a", "new-u", "edited answer"),
                {"type": "last-prompt", "leafUuid": "new-a"},
            ])
            update = transcript.read_window(path, after=initial["end"], limit=50)
            self.assertTrue(update["replace"])
            self.assertEqual([r.get("text") for r in update["rows"]],
                             ["root prompt", "root answer", "edited prompt", "edited answer"])

    def test_linear_and_branched_appends_reuse_chain_index(self):
        with tempfile.TemporaryDirectory() as temp:
            linear = os.path.join(temp, "linear.jsonl")
            self.append(linear, [self.user("u1", None, "one"), self.assistant("a1", "u1", "one-a"),
                                 {"type": "last-prompt", "leafUuid": "a1"}])
            transcript.read_window(linear)
            branched = os.path.join(temp, "branched.jsonl")
            self.append(branched, [
                self.user("u1", None, "root"), self.assistant("a1", "u1", "root-a"),
                self.user("old-u", "a1", "old"), self.assistant("old-a", "old-u", "old-a"),
                self.user("new-u", "a1", "new"), self.assistant("new-a", "new-u", "new-a"),
                {"type": "last-prompt", "leafUuid": "new-a"},
            ])
            first = transcript.read_window(branched)
            first_generation = first["end"].rsplit(":", 1)[0]

            real_builder = transcript._build_active_chain
            with patch.object(transcript, "_build_active_chain", wraps=real_builder) as builder:
                self.append(linear, [self.user("u2", "a1", "two"), self.assistant("a2", "u2", "two-a"),
                                     {"type": "last-prompt", "leafUuid": "a2"}])
                transcript.read_window(linear)
                self.append(branched, [self.user("u3", "new-a", "three"),
                                       self.assistant("a3", "u3", "three-a"),
                                       {"type": "last-prompt", "leafUuid": "a3"}])
                second = transcript.read_window(branched)
            builder.assert_not_called()
            self.assertEqual(first_generation, second["end"].rsplit(":", 1)[0])

if __name__ == '__main__':
    unittest.main()


class ChosenParentTests(unittest.TestCase):
    def rows(self):
        return [dict(key=k, sid=k, title=k.upper(), cwd="/p", cli="claude") for k in ("lead", "a", "b")]

    def test_dropped_session_nests_under_its_chosen_lead(self):
        rows = self.rows()
        server.link_relations(rows, {"a": {"parent": "lead"}}, {}, {})
        a = rows[1]
        self.assertEqual((a["role"], a["parent"], a["parent_chosen"], a["started_by"]), ("worker", "lead", True, "LEAD"))
        self.assertEqual((rows[2]["role"], rows[2]["parent"]), (None, None))

    def test_a_loop_or_a_missing_lead_is_ignored(self):
        rows = self.rows()
        server.link_relations(rows, {"a": {"parent": "b"}, "b": {"parent": "a"}, "lead": {"parent": "gone"}}, {}, {})
        self.assertEqual([r["parent_chosen"] for r in rows], [False, False, False])

    def test_show_as_own_session_still_wins(self):
        rows = self.rows()
        server.link_relations(rows, {"a": {"parent": "lead", "role": "session"}}, {}, {})
        self.assertEqual((rows[1]["role"], rows[1]["parent"]), ("session", "lead"))


class EditMessagesTest(unittest.TestCase):
    def test_a_message_sent_while_claude_was_working_can_be_read_and_edited(self):
        # Claude keeps it as an attachment with the text in prompt, not as a user message.
        lines = [
            {"type": "assistant", "uuid": "a1", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "working"}]}},
            {"type": "attachment", "uuid": "q1", "parentUuid": "a1", "attachment": {
                "type": "queued_command", "prompt": "RUN the paste command", "commandMode": "prompt",
                "origin": {"kind": "human"}}},
        ]
        data = ("\n".join(json.dumps(r, separators=(",", ":")) for r in lines) + "\n").encode()
        pos = data.index(b'{"type":"attachment"')
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "c.jsonl")
            with open(path, "wb") as f:
                f.write(data)
            self.assertEqual(transcript.texts(path, pos), ["RUN the paste command"])
        new, first = transcript.edited(data, [(pos, "RUN the paste command", "Please run the paste command")])
        self.assertEqual(first, pos)
        self.assertEqual(new, data.replace(b"RUN the paste", b"Please run the paste"))

    def test_edits_change_only_that_text_and_keep_every_other_byte(self):
        lines = [
            {"type": "user", "uuid": "u1", "message": {"role": "user", "content": "my mother is Anna"}},
            {"type": "assistant", "uuid": "a1", "message": {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "", "signature": "sig"},
                {"type": "text", "text": "Your grandma Anna, ż"}], "usage": {"input_tokens": 2,
                "cache_read_input_tokens": 900, "cache_creation_input_tokens": 100}}},
            {"type": "user", "uuid": "u2", "message": {"role": "user", "content": "ok"}},
        ]
        data = ("\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in lines) + "\n").encode()
        pos = data.index(b'{"type":"assistant"')
        new, first = transcript.edited(data, [(pos, "Your grandma Anna, ż", "Your mom Anna, ż")])
        self.assertEqual(first, pos)
        self.assertEqual(new, data.replace("grandma".encode(), b"mom"))
        self.assertIn(b'"signature":"sig"', new)
        with self.assertRaisesRegex(ValueError, "changed since"):
            transcript.edited(data, [(pos, "something else", "x")])
        with self.assertRaisesRegex(ValueError, "moved"):
            transcript.edited(data, [(pos + 3, "Your grandma Anna, ż", "x")])
        more = data + (json.dumps({"type": "assistant", "uuid": "a2", "message": {"role": "assistant", "content": [
            {"type": "text", "text": "noted"}], "usage": {"input_tokens": 1, "cache_read_input_tokens": 1500,
            "cache_creation_input_tokens": 9}}}, separators=(",", ":")) + "\n").encode()
        with tempfile.TemporaryDirectory() as temp:
            path = os.path.join(temp, "c.jsonl")
            with open(path, "wb") as f:
                f.write(more)
            # Claude saves cache points after prompts and tool results; the first prompt gets none of its own.
            self.assertEqual(transcript.cache_point(path, pos)[:2], (None, 0))
            second = more.index(b'{"type":"user","uuid":"u2"')
            answer = more.index(b'{"type":"assistant","uuid":"a2"')
            self.assertEqual(transcript.cache_point(path, answer)[:2], (second, 1510))
            self.assertEqual(transcript.cache_point(path, second)[:2], (None, 0))      # before it: the first prompt


class ReviewPlanLocationTests(unittest.TestCase):
    def test_reads_the_plan_from_the_claude_config_drafts_folder(self):
        import tempfile, server
        from unittest.mock import patch
        sid = "12345678-1234-1234-1234-123456789abc"
        with tempfile.TemporaryDirectory() as home:
            drafts = os.path.join(home, "plans", sid + "-drafts")
            os.makedirs(drafts)
            with open(os.path.join(drafts, "plan-for-review.md"), "w") as f:
                f.write("# Plan\n- step one\n")
            profile = type("P", (), {"home": home})()
            with patch.object(server.claude_profiles, "configured", return_value=(profile,)):
                plan = server.review_plan(sid)
        self.assertEqual(plan["text"], "# Plan\n- step one\n")
        self.assertIsNone(server.review_plan("not-a-session-id"))


class ClaudeTodosTests(unittest.TestCase):
    def test_reads_the_task_files_in_id_order_and_skips_deleted(self):
        import json as _json, tempfile, server
        from unittest.mock import patch
        sid = "12345678-1234-1234-1234-123456789abc"
        with tempfile.TemporaryDirectory() as home:
            folder = os.path.join(home, "tasks", sid)
            os.makedirs(folder)
            for i, status in ((10, "pending"), (2, "in_progress"), (3, "deleted")):
                with open(os.path.join(folder, f"{i}.json"), "w") as f:
                    _json.dump({"id": str(i), "subject": f"task {i}", "activeForm": f"doing {i}", "status": status}, f)
            profile = type("P", (), {"home": home})()
            with patch.object(server.claude_profiles, "configured", return_value=(profile,)):
                todos = server.claude_todos(sid)
        self.assertEqual([t["id"] for t in todos], ["2", "10"])
        self.assertEqual(todos[0]["activeForm"], "doing 2")
        self.assertEqual(server.claude_todos("nope"), [])


class PlanStartedTests(unittest.TestCase):
    def test_finds_start_and_reads_only_new_lines_afterwards(self):
        import json as _json, tempfile, server
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.jsonl")
            row = lambda text, ts: _json.dumps({"type": "user", "timestamp": ts, "message": {"content": text}}) + "\n"
            with open(path, "w") as f:
                f.write(row("On the plan: x", "2026-12-22T13:00:00Z"))
            self.assertEqual(server.plan_started_at(path), 0)
            with open(path, "a") as f:
                f.write(row("Start the plan", "2026-12-22T13:58:48Z"))
            self.assertAlmostEqual(server.plan_started_at(path), 1797947928.0, places=0)
            with open(path, "a") as f:
                f.write(row("Start the plan please", "2026-12-22T15:00:00Z"))   # not the exact message
            self.assertAlmostEqual(server.plan_started_at(path), 1797947928.0, places=0)


class PendingSettingTests(unittest.TestCase):
    def setUp(self):
        server._pending_settings.clear()
        self.addCleanup(server._pending_settings.clear)
        self.rec = {"kind": "bg", "jobId": "job", "status": "busy"}
        for name, value in (("session_dialog", False), ("at_prompt", True)):
            self.enterContext(patch.object(server, name, return_value=value))
        self.enterContext(patch.object(server.driver, "registry_record", side_effect=lambda _sid: self.rec))
        self.send = self.enterContext(patch.object(server, "api_send", return_value=(200, {"delivered": True})))

    def test_a_menu_choice_while_claude_answers_waits_then_applies_to_this_session_only(self):
        code, result = server.api_command({"sid": "s1", "cmd": "model", "arg": "claude-opus-5-6"})
        self.assertEqual((code, result["pending"]), (200, True))
        server.api_command({"sid": "s1", "cmd": "effort", "arg": "max"})
        server.apply_pending_settings()
        self.send.assert_not_called()                       # still answering
        self.rec["status"] = "idle"
        server.apply_pending_settings()
        self.assertEqual([c.args[0]["text"] for c in self.send.call_args_list],
                         ["/model claude-opus-5-6", "/effort max"])
        self.assertTrue(all(c.kwargs["session_only"] for c in self.send.call_args_list))
        self.assertEqual(server._pending_settings.get("s1"), {})

    def test_an_idle_session_switches_right_away_and_drops_a_waiting_choice(self):
        server._pending_settings["s1"] = {"model": "haiku"}
        self.rec["status"] = "idle"
        server.api_command({"sid": "s1", "cmd": "model", "arg": "claude-opus-5-6"})
        self.assertEqual(self.send.call_args.args[0]["text"], "/model claude-opus-5-6")
        self.assertEqual(server._pending_settings["s1"], {})


class ScratchPathTest(unittest.TestCase):
    def test_scratch_and_dot_scratch_are_disposable(self):
        home = "/Users/x"
        roots = (home + "/scratch", home + "/.scratch", "/tmp", "/private/tmp", "/var/folders", "/private/var/folders")
        with patch.object(server, "HOME", home), patch.object(server, "SCRATCH_ROOTS", roots):
            for p in (home + "/scratch/x", home + "/.scratch/hub-test/run",
                      home + "/github/sess/.scratch/probe", "/tmp/t", "/private/var/folders/z"):
                self.assertTrue(server.is_scratch_path(p), p)
            for p in (home + "/github/myproject", home + "/github/sess",
                      home + "/scratchpad", home + "/github/scratchy/app"):
                self.assertFalse(server.is_scratch_path(p), p)
