import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import usage_ledger
from usage_ledger import Ledger, Request, MeterPoint, TokenCounts, attribution, summarize


SERVER = Path(__file__).resolve().parent.parent / "server"


def append(path, *rows):
    with path.open("ab") as stream:
        for row in rows:
            stream.write(json.dumps(row).encode() + b"\n")


def assistant(ts, ident, content=None, usage=None, **extra):
    return {"type": "assistant", "timestamp": ts, "sessionId": "main", "entrypoint": "cli",
            "effort": "medium", **extra, "message": {"id": ident, "model": "claude-opus-5-5",
                "stop_reason": "end_turn", "content": content or [],
                "usage": usage or {"input_tokens": 10, "output_tokens": 5}}}


def prompt(ts, **extra):
    return {"type": "user", "timestamp": ts, "sessionId": "main", "cwd": "/project",
            "promptSource": "typed", **extra, "message": {"content": "question"}}


class FixtureTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup((temp := tempfile.TemporaryDirectory()).cleanup)
        self.home = Path(temp.name)
        self.claude = self.home / "claude"
        self.project = self.claude / "projects" / "project"
        self.project.mkdir(parents=True)
        self.codex = self.home / "codex"
        self.sessions = self.codex / "sessions"
        self.sessions.mkdir(parents=True)
        self.sess = self.home / "sess"
        self.status = self.sess / "status"
        self.status.mkdir(parents=True)
        self.path = self.project / "main.jsonl"

    def load(self, since=0, until=100):
        with Ledger(self.claude, self.codex, self.sess) as ledger:
            stats = ledger.refresh()
            return ledger.read(since, until), stats

    def test_uncached_neighbor_and_distinct_requests_only(self):
        cold = {"input_tokens": 777, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        append(self.path, assistant(10, "a", usage=cold), assistant(11, "a", usage=cold),
               assistant(12, "b"), assistant(13, "c", usage=dict(cold, input_tokens=800)),
               assistant(14, "d", usage={"input_tokens": 3, "cache_read_input_tokens": 1000}))
        data, _ = self.load()
        self.assertEqual([(r.id, r.tokens.input) for r in data.requests],
                         [("a", 777), ("b", 10), ("c", 0), ("d", 3)])

    def test_same_output_does_not_swap_receipts(self):
        normal = {"input_tokens": 2, "cache_read_input_tokens": 456, "output_tokens": 123}
        cold = {"input_tokens": 8888, "output_tokens": 123}
        append(self.path, assistant(10, "a", usage=normal), assistant(14, "b", usage=cold),
               assistant(19, "c", usage=cold))
        self.load()
        with Ledger(self.claude, self.codex, self.sess) as ledger:
            for ts, read in ((10.01, 999), (10.02, 456), (14.1, 567), (19.1, 678)):
                ledger.conn.execute("""INSERT INTO api_requests
                    (receipt,ts,session_id,entrypoint,model,body_bytes,response_usage)
                    VALUES (?,?,'main','cli','claude-opus-5-5',1,?)""",
                    (str(ts), ts, json.dumps(dict(normal, cache_read_input_tokens=read))))
            data = ledger.read(0, 70)
        self.assertEqual([r.tokens.cache_read for r in data.requests], [456, 567, 678])

    def test_parallel_agents_cannot_share_one_receipt(self):
        children = self.project / "main" / "subagents"
        children.mkdir(parents=True)
        a = {"input_tokens": 2, "cache_read_input_tokens": 9999, "output_tokens": 8}
        b = dict(a, input_tokens=4, cache_read_input_tokens=1234)
        append(children / "agent-b.jsonl", assistant(10, "b", usage=b, isSidechain=True))
        with Ledger(self.claude, self.codex, self.sess) as ledger:
            ledger.refresh()
            ledger.conn.execute("""INSERT INTO api_requests
                (receipt,ts,session_id,query_source,entrypoint,model,body_bytes,response_usage)
                VALUES ('raw',10,'main','agent:builtin:general-purpose','cli','claude-opus-5-5',1,?)""",
                (json.dumps(a),))
            reader = usage_ledger.SessionCostReader(ledger.db)
            self.assertEqual(reader.read()["main/agent-b"][1].tokens.cache_read, 9999)
            append(children / "agent-a.jsonl", assistant(10, "a", usage=a, isSidechain=True))
            ledger.refresh()
            data = ledger.read(0, 20)
        self.assertEqual(summarize(data, 0, 20)["usage"][0]["tokens"]["cache_read"], 11233)
        costs = reader.read()
        self.assertEqual(costs["main/agent-a"][1].tokens.cache_read, 9999)
        self.assertEqual(costs["main/agent-b"][1].tokens.cache_read, 1234)

    def test_api_receipts_correct_cached_costs_and_unknown_placeholder_input(self):
        placeholder = {"input_tokens": 143775, "cache_read_input_tokens": 0,
                       "cache_creation_input_tokens": 0, "output_tokens": 8}
        normal = {"input_tokens": 4, "cache_read_input_tokens": 500, "output_tokens": 9}
        append(self.path, prompt(9), assistant(10, "a", usage=normal),
               assistant(11, "b", usage=placeholder), assistant(12, "b", usage=placeholder),
               assistant(38, "c", usage=placeholder), assistant(60, "d", usage=placeholder))
        data, _ = self.load()
        self.assertEqual(sum(r.unknown_input for r in data.requests), 3)
        reader = usage_ledger.SessionCostReader(self.sess / "usage" / "ledger.sqlite3")
        self.assertEqual(reader.read()["main"][1].tokens.input, 4)
        with Ledger(self.claude, self.codex, self.sess) as ledger:
            def receipt(name, ts, usage, sid="main", source="repl_main_thread"):
                ledger.conn.execute("""INSERT INTO api_requests
                    (receipt,ts,session_id,query_source,entrypoint,model,body_bytes,response_usage)
                    VALUES (?,?,?,?,'cli','claude-opus-5-5',1,?)""",
                    (name, ts, sid, source, json.dumps(usage)))
            receipt("normal", 10, dict(normal, input_tokens=2))
            receipt("raw", 12.5, dict(normal, output_tokens=8, cache_creation_input_tokens=20))
            receipt("other", 38, placeholder, sid="different")
            receipt("summary", 38, placeholder, source="agent_summary")
            receipt("invalid", 38, {})
            receipt("real-cold", 60, placeholder)
            ledger.conn.execute("INSERT INTO meters VALUES ('claude','weekly','account',65,50,604800)")
            data = ledger.read(0, 70)
            report = ledger.read_period("claude", now=70, rates={"claude-opus-5-5": TokenCounts(input=1e6)})
        self.assertEqual(report["unknown_input_requests"], 1)
        self.assertEqual(report["projects"][0]["amount"], 143781)
        self.assertEqual(summarize(data, 0, 70)["usage"][0]["unknown_input_requests"], 1)
        expected = TokenCounts(input=143781, cache_read=1000, cache_unsplit=20, output=33)
        self.assertEqual(data.turns[0].tokens, expected)
        self.assertEqual(reader.read()["main"][1].tokens, expected)

    def test_account_transfers_preserve_historical_requests_and_subagents(self):
        b = self.home / "b"
        b.mkdir()
        (b / "projects").symlink_to(self.claude / "projects")
        (self.sess / "settings.json").write_text(json.dumps(dict(claude_profile_b=str(b))))
        sid = "55555555-5555-4555-8555-555555555555"
        owner = self.sess / "claude-accounts" / sid
        owner.parent.mkdir()
        path = self.project / (sid + ".jsonl")
        child = self.project / sid / "subagents" / "agent-test.jsonl"
        child.parent.mkdir(parents=True)
        append(path, assistant(10, "first", sessionId=sid))
        append(child, assistant(12, "child"))
        workflow = child.parent / "workflows/run/agent-work.jsonl"
        workflow.parent.mkdir(parents=True)
        append(workflow, assistant(24, "workflow"))
        moves = []
        ledger = Ledger(self.claude, self.codex, self.sess)
        with ledger:
            ledger.refresh()
            for at, source, target in [(20, "a", "b"), (30, "b", "a")]:
                moves.append(dict(at=at, account=source, target=target))
                owner.write_text(target)
                (self.sess / "launched.json").write_text(json.dumps({sid: dict(account_history=moves)}))
                ledger.refresh()
                append(path, assistant(at + 1, str(at), sessionId=sid))
                ledger.refresh()
            self.assertEqual([r.provider for r in ledger.read(0, 40).requests],
                             ["claude", "claude", "claude-b", "claude-b", "claude"])
            self.assertEqual(ledger.refresh()["changed"], 0)
            for name in ("claude", "claude-b"):
                ledger.conn.execute("INSERT INTO meters VALUES (?,?,?,?,?,?)",
                                    (name, "weekly", "account", 35, 10, 7 * 86400))
        costs = usage_ledger.SessionCostReader(ledger.db).read()
        split = costs[sid][1].usd_by_provider
        self.assertAlmostEqual(split["claude"], 2 * split["claude-b"])
        self.assertAlmostEqual(sum(split.values()), costs[sid][1].usd)
        self.assertEqual(ledger.read_period("claude", now=40)["requests"], 3)
        self.assertEqual(ledger.read_period("claude-b", now=40)["requests"], 2)

    def test_switched_session_fork_deduplicates_before_account_filter(self):
        b = self.home / "b"
        b.mkdir()
        (b / "projects").symlink_to(self.claude / "projects")
        (self.sess / "settings.json").write_text(json.dumps(dict(claude_profile_b=str(b))))
        sid, fork = "a" * 36, "b" * 36
        owners = self.sess / "claude-accounts"
        owners.mkdir()
        for name in (sid, fork):
            (owners / name).write_text("b")
        (self.sess / "launched.json").write_text(json.dumps({sid: dict(
            account_history=[dict(account="a", target="b", at=20)])}))
        old = dict(type="rate_limit_event", timestamp=11,
                   rate_limits=dict(seven_day=dict(used_percentage=95, resets_at=7 * 86400)))
        fresh = dict(type="rate_limit_event", timestamp=31,
                     rate_limits=dict(seven_day=dict(used_percentage=6, resets_at=7 * 86400)))
        append(self.project / (fork + ".jsonl"), assistant(10, "copied", sessionId=fork, forkedFrom={"sessionId": sid}),
               old, assistant(30, "new", sessionId=fork), fresh)
        append(self.project / (sid + ".jsonl"), assistant(10, "copied", sessionId=sid), old)
        with Ledger(self.claude, self.codex, self.sess) as ledger:
            ledger.refresh()
            self.assertEqual(ledger.conn.execute("SELECT provider,used FROM meters ORDER BY ts").fetchall(),
                             [("claude", 95), ("claude-b", 6)])
        for name in ("claude", "claude-b"):
            self.assertEqual(ledger.read_period(name, now=40)["requests"], 1)
        totals = usage_ledger.SessionCostReader(self.sess / "usage" / "ledger.sqlite3").read()
        self.assertEqual([totals[name][1].requests for name in (sid, fork)], [1, 1])

    def test_sidebar_costs_deduplicate_forks_and_price_token_types(self):
        append(self.path, prompt(10), assistant(11, "copied", usage={"output_tokens": 1}),
               assistant(12, "copied", usage={"input_tokens": 1_000_000, "output_tokens": 100_000,
                        "cache_creation_input_tokens": 700_000, "cache_read_input_tokens": 300_000,
                        "cache_creation": {"ephemeral_5m_input_tokens": 200_000,
                                           "ephemeral_1h_input_tokens": 400_000}}))
        append(self.project / "fork.jsonl", prompt(10, sessionId="fork"),
               assistant(12, "copied", sessionId="fork", forkedFrom={"sessionId": "main"}),
               assistant(20, "fresh", sessionId="fork"))
        append(self.sessions / "rollout-thread.jsonl",
               {"type": "session_meta", "payload": {"id": "thread", "cwd": "/project"}},
               {"type": "token_usage_record", "timestamp": 25, "payload": {"response_id": "resp-test",
                "model": "gpt-test", "usage": {"input_tokens": 12, "cached_input_tokens": 8,
                                               "output_tokens": 3}}},
               {"type": "event_msg", "timestamp": 25, "payload": {"type": "token_count", "info": {
                "last_token_usage": {"input_tokens": 12, "cached_input_tokens": 8, "output_tokens": 3}}}})
        self.load()
        db = self.sess / "usage" / "ledger.sqlite3"
        reader = usage_ledger.SessionCostReader(db)
        with patch.object(usage_ledger, "_sess_claude_rates", return_value=TokenCounts(4, 5, 8, 5, 0.2, 20)):
            totals = reader.read()
        self.assertEqual(set(totals), {"main", "fork", "codex:thread"})
        self.assertEqual(totals["main"][0], "/project")
        main, fork, codex = (totals[sid][1] for sid in ("main", "fork", "codex:thread"))
        self.assertEqual(main.tokens, TokenCounts(1_000_000, 200_000, 400_000, 100_000, 300_000, 100_000))
        self.assertAlmostEqual(main.usd, 10.76)
        self.assertEqual((main.first, main.last, fork.first, fork.last), (12, 12, 20, 20))
        self.assertEqual((main.requests, fork.requests, codex.requests), (1, 1, 1))
        self.assertIsNone(codex.usd)
        self.assertEqual((codex.unpriced_requests, codex.tokens), (1, TokenCounts(4, 0, 0, 0, 8, 3)))

    def test_sidebar_refresh_reassigns_copied_request_when_original_changes(self):
        append(self.path, assistant(10, "msg", usage={"input_tokens": 20}))
        append(self.project / "fork.jsonl", assistant(10, "msg", sessionId="fork", forkedFrom={"sessionId": "main"}))
        self.load()
        reader = usage_ledger.SessionCostReader(self.sess / "usage" / "ledger.sqlite3")
        self.assertEqual(set(reader.read()), {"main"})
        self.path.write_text("")
        self.load()
        totals = reader.read()
        self.assertEqual(set(totals), {"fork"})
        self.assertEqual(totals["fork"][1].tokens.input, 10)

    def test_cost_child_publishes_restart_totals_and_final_result(self):
        append(self.path, assistant(10, "first"))
        self.load()
        reader = usage_ledger.SessionCostReader(self.sess / "usage" / "ledger.sqlite3")
        initial = reader.read()
        append(self.path, assistant(20, "second"))
        self.load()
        saved = []
        fresh = reader.read_in_child(on_cached=saved.append)
        self.assertEqual(saved, [initial])
        self.assertEqual(fresh, reader.read())
        self.assertEqual(fresh["main"][1].requests, 2)
        with self.assertRaises(OSError):
            usage_ledger.SessionCostReader(self.sess / "missing.sqlite3").read_in_child()

    def test_sidebar_reader_restart_reuses_unchanged_files_and_refreshes_new_usage(self):
        append(self.path, assistant(10, "first"))
        append(self.project / "other.jsonl", assistant(12, "other", sessionId="other"))
        self.load()
        db = self.sess / "usage" / "ledger.sqlite3"
        initial = usage_ledger.SessionCostReader(db).read()
        with patch.object(usage_ledger, "_claude_file", side_effect=AssertionError("unchanged file reprocessed")):
            self.assertEqual(usage_ledger.SessionCostReader(db).read(), initial)

        append(self.path, assistant(20, "second"))
        self.load()
        with patch.object(usage_ledger.SessionCostReader, "refresh_totals",
                          side_effect=sqlite3.OperationalError("interrupted refresh")):
            with self.assertRaisesRegex(sqlite3.OperationalError, "interrupted refresh"):
                usage_ledger.SessionCostReader(db).read()
        parsed, restored = [], []
        parse = usage_ledger._claude_file

        def parse_changed(path, events, provider):
            parsed.append(path.name)
            return parse(path, events, provider)

        with patch.object(usage_ledger, "_claude_file", parse_changed):
            fresh = usage_ledger.SessionCostReader(db).read(on_cached=restored.append)
        self.assertEqual(parsed, ["main.jsonl"])
        self.assertEqual(restored, [initial])
        self.assertEqual(fresh["main"][1].requests, 2)
        self.assertEqual(fresh["other"], initial["other"])

    def test_sidebar_reader_rebuilds_corrupt_cache_and_replaced_ledger(self):
        append(self.path, assistant(10, "first"))
        self.load()
        db = self.sess / "usage" / "ledger.sqlite3"
        reader = usage_ledger.SessionCostReader(db)
        original = reader.read()
        reader.cache_path.write_bytes(b"not a database")
        self.assertEqual(usage_ledger.SessionCostReader(db).read(), original)

        db.replace(db.with_suffix(".old"))
        self.path.write_text("")
        append(self.path, assistant(25, "replacement", sessionId="replacement"))
        self.load()
        restored = []
        current = usage_ledger.SessionCostReader(db).read(on_cached=restored.append)
        self.assertEqual(restored, [])
        self.assertEqual(set(current), {"replacement"})

    def test_sidebar_reader_cannot_open_an_alias_of_the_ledger_as_a_cache(self):
        append(self.path, assistant(10, "first"))
        self.load()
        db = self.sess / "usage" / "ledger.sqlite3"
        reader = usage_ledger.SessionCostReader(db)
        before = db.read_bytes()
        os.link(db, reader.cache_path)
        with self.assertRaisesRegex(OSError, "must be separate"):
            reader.read()
        self.assertEqual(db.read_bytes(), before)

    def test_sidebar_reader_defers_to_the_process_holding_the_cache_lock(self):
        append(self.path, assistant(10, "first"))
        self.load()
        reader = usage_ledger.SessionCostReader(self.sess / "usage" / "ledger.sqlite3")
        with reader.cache_path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                reader.read()
            self.assertFalse(reader.cache_path.exists())
        self.assertEqual(set(reader.read()), {"main"})

    def test_streamed_and_copied_messages_count_once(self):
        tool = {"type": "tool_use", "id": "tool-1", "name": "Read"}
        n = {"input_tokens": 10, "output_tokens": 8, "cache_read_input_tokens": 30,
             "cache_creation_input_tokens": 12,
             "cache_creation": {"ephemeral_5m_input_tokens": 3, "ephemeral_1h_input_tokens": 9},
             "output_tokens_details": {"thinking_tokens": 4}}
        chunk = assistant(14, "msg-1", [tool], {"input_tokens": 0, "output_tokens": 1,
                                                "cache_creation_input_tokens": 12})
        answer = assistant(15, "msg-1", usage=n)
        append(self.path, prompt(10), chunk, answer)
        copy = dict(answer, sessionId="another", forkedFrom={"sessionId": "main"})
        append(self.project / "another.jsonl", prompt(10), copy)
        data, _ = self.load()
        self.assertEqual(len(data.requests), 1)
        request = data.requests[0]
        self.assertEqual((request.session_id, request.project, request.prompt_source, request.effort),
                         ("main", "/project", "typed", "medium"))
        self.assertEqual(request.tokens, TokenCounts(10, 3, 9, 0, 30, 8, 4))
        turn, = data.turns
        self.assertEqual((turn.requests, turn.tool_calls, turn.duration), (1, 1, 5))

    def test_append_resumes_at_complete_byte_and_replacement_rebuilds(self):
        append(self.path, prompt(10), assistant(11, "a"))
        line = json.dumps(assistant(12, "b")).encode() + b"\n"
        with self.path.open("ab") as stream:
            stream.write(line[:19])
        first, _ = self.load()
        self.assertEqual([r.id for r in first.requests], ["a"])
        with self.path.open("ab") as stream:
            stream.write(line[19:])
        second, stats = self.load()
        self.assertEqual([r.id for r in second.requests], ["a", "b"])
        self.assertEqual(stats["bytes_read"], len(line))
        _, stats = self.load()
        self.assertEqual(stats["bytes_read"], 0)
        replacement = self.project / "replacement"
        append(replacement, prompt(20), assistant(21, "c"))
        replacement.replace(self.path)
        third, _ = self.load()
        self.assertEqual([r.id for r in third.requests], ["c"])

    def test_synthetic_title_applies_to_subagents_and_reports_separately(self):
        children = self.project / "main" / "subagents"
        children.mkdir(parents=True)
        append(self.path, prompt(10), assistant(15, "parent"),
               {"type": "custom-title", "customTitle": "scratch-measure-cli", "sessionId": "main"})
        append(children / "agent-child.jsonl", prompt(12, isSidechain=True),
               assistant(14, "child", isSidechain=True))
        data, _ = self.load()
        self.assertEqual({r.id: r.subagent for r in data.requests}, {"parent": False, "child": True})
        self.assertTrue(all(r.synthetic for r in data.requests))
        report = summarize(data, 0, 100)
        self.assertEqual(report["usage"], [])
        self.assertEqual(sum(row["requests"] for row in report["synthetic"]), 2)

    def test_codex_response_ids_take_precedence_over_duplicate_counters(self):
        path = self.sessions / "rollout.jsonl"

        def codex(ts, kind, **payload):
            return {"type": kind, "timestamp": ts, "payload": payload}

        def event(ts, kind, **payload):
            return codex(ts, "event_msg", type=kind, **payload)

        tokens = {"input_tokens": 40, "cached_input_tokens": 30, "output_tokens": 12,
                  "reasoning_output_tokens": 7}
        limits = {"limit_id": "codex", "primary": {"used_percent": 20, "window_minutes": 10080,
                                                   "resets_at": 200}}
        append(path, codex(10, "session_meta", id="thread", cwd="/work", source="exec"),
               event(11, "task_started", turn_id="turn"),
               codex(12, "turn_context", model="codex-model", effort="high", turn_id="turn"),
               codex(13, "response_item", type="function_call", call_id="call"),
               codex(14, "token_usage_record", response_id="response", thread_id="thread",
                     turn_id="turn", usage=tokens, thread_token_usage=tokens),
               event(15, "token_count", info={"total_token_usage": tokens, "last_token_usage": tokens},
                     rate_limits=limits),
               event(16, "token_count", info={"total_token_usage": tokens, "last_token_usage": tokens},
                     rate_limits=limits),
               event(17, "task_complete", turn_id="turn", duration_ms=6000))
        data, _ = self.load()
        request, = data.requests
        self.assertEqual((request.id, request.entrypoint, request.model, request.effort),
                         ("response", "exec", "codex-model", "high"))
        self.assertEqual(request.tokens, TokenCounts(input=10, cache_read=30, output=12, thinking=7))
        turn, = data.turns
        self.assertEqual((turn.requests, turn.tool_calls, turn.duration), (1, 1, 6))
        self.assertEqual([(point.window, point.used_pct) for point in data.meters], [("weekly", 20)] * 2)

    def test_status_series_survives_snapshot_overwrite(self):
        path = self.status / "main.json"
        for ts, used in [(11, 6), (19, 8)]:
            path.write_text(json.dumps({"ts": ts, "sid": "main", "rate_limits": {
                "seven_day": {"used_percentage": used, "resets_at": 60},
                "five_hour": {"used_percentage": 20, "resets_at": 43}}}))
            data, _ = self.load()
        append(self.path, {"type": "system", "subtype": "rate_limit_event", "timestamp": 24,
                          "rate_limits": {"seven_day": {"used_percentage": 11, "resets_at": 60}}})
        data, _ = self.load()
        self.assertEqual([(point.ts, point.used_pct) for point in data.meters if point.window == "weekly"],
                         [(11, 6), (19, 8), (24, 11)])
        self.assertEqual(len([p for p in data.meters if p.window == "5-hour"]), 2)

    def test_tool_results_stay_with_the_initiating_human_or_peer(self):
        tool = {"type": "tool_use", "id": "tool-1", "name": "Read"}
        tool_result = {"type": "user", "timestamp": 14, "message": {
            "content": [{"type": "tool_result", "tool_use_id": "tool-1", "content": "result"}]}}
        append(self.path, prompt(10), assistant(12, "one", [tool]), tool_result, assistant(16, "two"),
               prompt(20, promptSource="system", origin={"kind": "peer"}),
               assistant(24, "three"))
        data, _ = self.load()
        self.assertEqual([(t.prompt_source, t.requests, t.tool_calls) for t in data.turns],
                         [("typed", 2, 1), ("peer", 1, 0)])

    def test_cli_json_uses_local_fixtures(self):
        append(self.path, prompt(10), assistant(11, "a"))
        result = subprocess.run([sys.executable, "-B", str(SERVER / "usage-report"), "--json",
                                 "--since", "1970-01-01T00:00:00Z", "--until", "1970-01-01T00:01:00Z",
                                 "--claude-home", str(self.claude), "--codex-home", str(self.codex),
                                 "--sess-dir", str(self.sess)], check=True, capture_output=True, text=True)
        row, = json.loads(result.stdout)["usage"]
        self.assertEqual((row["entrypoint"], row["requests"], row["turns"]), ("cli", 1, 1))

    def test_weekly_report_uses_provider_window_and_excludes_measurements(self):
        week = 7 * 86400
        project = str(Path.home() / "github" / "alpha")
        append(self.path, prompt(9, cwd=project), assistant(9, "before-reset"),
               assistant(10, "first"), prompt(11, cwd=project + "/child"),
               assistant(12, "next"), assistant(40, "future"))
        child = self.project / "main" / "subagents" / "agent-test.jsonl"
        child.parent.mkdir(parents=True)
        append(child, prompt(12, cwd=project + "/worktrees/child"), assistant(13, "child"))
        append(self.project / "measured.jsonl", {"type": "custom-title", "customTitle": "scratch-measure-test"},
               assistant(13, "synthetic", sessionId="measured", cwd=project))
        append(self.codex / "session_index.jsonl", {"id": "measure", "thread_name": "scratch-measure-test"})
        for sid in ("worker", "measure"):
            append(self.sessions / f"{sid}.jsonl", {"type": "session_meta", "payload": {
                "id": sid, "cwd": project + "/worktrees/worker", "parent_thread_id": "lead"}},
                {"type": "token_usage_record", "timestamp": 30, "payload": {"response_id": sid,
                 "model": "gpt-test", "usage": {"input_tokens": 9, "output_tokens": 3}}})
        ledger = Ledger(self.claude, self.codex, self.sess)
        with ledger:
            ledger.refresh()
            ledger.conn.executemany("INSERT INTO meters VALUES (?,?,?,?,?,?)", [
                ("claude", "weekly", "account", 20, 45, 10 + week),
                ("claude", "5-hour", "account", 25, 99, 60),
                ("codex", "weekly", "codex", 27, 70, 29 + week),
                ("codex", "weekly", "other", 31, 99, 30 + week),
            ])
        with patch.object(usage_ledger, "_sess_claude_rates", return_value=TokenCounts(input=1e6)):
            claude = ledger.read_period("claude", now=35)
        self.assertEqual((claude["since"], claude["used_pct"], claude["requests"], claude["amount"]), (10, 45, 3, 30))
        project_row, = claude["projects"]
        self.assertEqual((project_row["project"], project_row["share"]), ("~/github/alpha", 1))
        session, = project_row["sessions"]
        self.assertEqual((session["sid"], session["amount"], session["last_activity"]), ("main", 30, 13))

        codex = ledger.read_period("codex", now=35)
        self.assertEqual((codex["since"], codex["used_pct"], codex["requests"], codex["unit"], codex["amount"]),
                         (29, 70, 1, "tokens", 12))
        self.assertEqual([(r["sid"], r["worker"]) for r in codex["sessions"]], [("worker", True)])
        priced = ledger.read_period("codex", now=35, rates={"gpt-test": TokenCounts(input=1e6)})
        self.assertEqual((priced["unit"], priced["amount"]), ("usd", 9))
        self.assertIsNone(ledger.read_period("codex", now=29 + week))


class AttributionTests(unittest.TestCase):
    def test_mixed_intervals_estimate_both_slopes_and_uncertainty(self):
        points = [MeterPoint(0, "claude", "weekly", "account", 0, 100)]
        requests = []
        cost_a = (1, 0, 2, 1, 3, 2, 0, 1, 2)
        cost_b = (0, 2, 1, 1, 0, 3, 1, 2, 2)
        noise = (0.1, -0.1, 0.1, 0.01, -0.1, -0.1, 0.1, 0.05, 0.05)
        for i, (a, b, error) in enumerate(zip(cost_a, cost_b, noise), 1):
            points.append(MeterPoint(2*i, "claude", "weekly", "account",
                                     points[-1].used_pct + 2*a + 3*b + error, 100))
            for entrypoint, cost in (("cli", a), ("sdk-cli", b)):
                if cost:
                    requests.append(Request(id=f"{i}-{entrypoint}", ts=2*i-1, provider="claude",
                                            entrypoint=entrypoint, model="m", tokens=TokenCounts(input=cost)))
        fit = attribution(points, requests, cost_of=lambda r: r.tokens.input)
        self.assertEqual(fit["intervals"], 9)
        self.assertAlmostEqual(fit["weights"]["cli"]["pp_per_dollar"], 2, delta=0.15)
        self.assertAlmostEqual(fit["weights"]["sdk-cli"]["pp_per_dollar"], 3, delta=0.15)
        self.assertGreater(fit["weights"]["sdk-cli"]["stderr"], 0)
        self.assertAlmostEqual(sum(x["share"] for x in fit["weights"].values()), 1)

    def test_synthetic_intervals_and_meter_resets_do_not_train_fit(self):
        points = [MeterPoint(ts, "claude", "weekly", "account", pct, reset)
                  for ts, pct, reset in [(0, 10, 50), (10, 30, 50), (20, 1, 80), (30, 2, 80)]]
        requests = [Request(id="x", ts=4, provider="claude", entrypoint="cli", model="m",
                            synthetic=True, tokens=TokenCounts(input=1))]
        fit = attribution(points, requests, cost_of=lambda r: r.tokens.input)
        self.assertEqual(fit["excluded"]["synthetic"], 1)
        self.assertEqual(fit["excluded"]["reset_or_drop"], 1)
        self.assertEqual(fit["weights"], {})
        self.assertTrue(fit["reason"])

    def test_stale_reading_and_rebound_do_not_inflate_movement(self):
        points = [MeterPoint(ts, "claude", "weekly", "account", pct, 100)
                  for ts, pct in [(10, 10), (20, 20), (30, 15), (40, 20), (50, 25)]]
        fit = attribution(points, [])
        self.assertEqual(fit["observed_movement_pp"], 15)
        self.assertEqual(fit["excluded"]["stale_recovery"], 1)

    def test_collinear_usage_cannot_distinguish_entrypoints(self):
        points = [MeterPoint(ts, "claude", "weekly", "account", 2 * ts, 10) for ts in range(5)]
        requests = [Request(id=f"{i}-{source}", ts=i + .5, provider="claude", entrypoint=source,
                            model="m", tokens=TokenCounts(input=1))
                    for i in range(4) for source in ("cli", "sdk-cli")]
        fit = attribution(points, requests, cost_of=lambda r: r.tokens.input)
        self.assertEqual(fit["intervals"], 4)
        self.assertEqual(fit["weights"], {})
        self.assertIn("independently", fit["reason"])


if __name__ == "__main__":
    unittest.main()
