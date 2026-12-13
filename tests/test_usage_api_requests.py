import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from usage_ledger import Ledger, _ApiBodyCollector


SERVER = Path(__file__).resolve().parent.parent / "server"


class ApiRequestFixtures(unittest.TestCase):
    def setUp(self):
        scratch = Path("/private/tmp/sess-fix23")
        temp = tempfile.TemporaryDirectory(dir=scratch if scratch.is_dir() else None)
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.sess = self.home / "sess"
        self.bodies = self.sess / "apibodies"
        self.bodies.mkdir(parents=True)
        self.index = self.bodies / "index.jsonl"
        self.now = 1796400000

    def fixture(self, name, ts, *, sid="session", entrypoint="cli", billing_extra="", ready=True,
                schema="string"):
        req = self.bodies / f"{name}.request.json"
        res = self.bodies / f"req_{name}.response.json"
        body = {"system": [{"type": "text", "text": f"x-anthropic-billing-header: cc_entrypoint={entrypoint};"
                                                  f" cc_version=2.1.336; {billing_extra}"},
                           {"type": "text", "text": "You are Claude Code. More system instructions."}],
                "model": "claude-opus-5-5", "max_tokens": 32000, "thinking": {"type": "adaptive"},
                "output_config": {"effort": "high"}, "betas": ["a-test", "b-test"],
                "tools": [{"name": "Write", "input_schema": {"type": schema}}, {"name": "Read"}],
                "metadata": {"session_id": sid}, "messages": [{"role": "user", "content": "private text"}]}
        req.write_text(json.dumps(body))
        if ready:
            res.write_text(json.dumps({"content": [{"text": "private reply"}],
                                       "usage": {"input_tokens": 3, "output_tokens": 8,
                                                 "cache_read_input_tokens": 9}}))
        row = {"timestamp": ts, "session_id": sid, "query_source": "test", "model": body["model"],
               "request_id": "req_" + name, "message_id": "msg_" + name, "message_uuid": "uuid_" + name,
               "request_file": req.name, "response_file": res.name}
        return row, req, res

    def index_rows(self, *rows):
        with self.index.open("ab") as stream:
            for row in rows:
                stream.write(json.dumps(row).encode() + b"\n")
        os.utime(self.index, (time.time() - 10, time.time() - 10))

    def collect(self, now=None):
        with Ledger(self.home / "claude", self.home / "codex", self.sess) as ledger:
            stats = ledger.collect_api_bodies(now=self.now if now is None else now)
            return stats, ledger.api_request_report(0, self.now + 86400)

    def test_receipt_precedes_cleanup_and_daily_first_is_pruned(self):
        first, first_req, first_res = self.fixture("first", self.now - 200)
        later, later_req, later_res = self.fixture("later", self.now - 100, billing_extra="cch=other;")
        outside = self.bodies / "unlisted.request.json"
        outside.write_text("{}")
        self.index_rows(later, first, later)
        stats, rows = self.collect()
        self.assertEqual(stats["api_ingested"], 2)
        self.assertEqual(self.index.read_bytes(), b"")
        self.assertTrue(first_req.exists())
        self.assertFalse(any(path.exists() for path in (first_res, later_req, later_res)))
        self.assertTrue(outside.exists())
        group, = rows
        self.assertEqual((group["entrypoint"], group["model"], group["requests"]),
                         ("cli", "claude-opus-5-5", 2))
        system, = group["systems"]
        self.assertEqual((system["identity"], system["chars"], system["requests"]),
                         ("You are Claude Code.", len("You are Claude Code. More system instructions."), 2))
        self.assertEqual(group["tool_sets"][0]["names"], ["Read", "Write"])
        self.assertEqual(group["params"][0]["effort"], "high")
        self.assertEqual(group["tokens_per_request"]["output"], 8)
        self.collect(self.now + 7 * 86400)
        self.assertFalse(first_req.exists())
        self.assertTrue(outside.exists())

    def test_incomplete_and_unsafe_records_survive_without_deleting_any_referenced_file(self):
        good, req, res = self.fixture("good", self.now - 10)
        missing, pending_req, pending_res = self.fixture("missing", self.now - 9, ready=False)
        outside = self.home / "external.request.json"
        outside.write_text("{}")
        symlink = self.bodies / "link.request.json"
        symlink.symlink_to(outside)
        unsafe = dict(good, request_id="other", request_file="../external.request.json")
        linked = dict(good, request_id="linked", request_file=symlink.name)
        self.index_rows(good, missing, unsafe, linked)
        stats, rows = self.collect()
        self.assertEqual((stats["api_ingested"], stats["api_pending"]), (1, 3))
        self.assertTrue(all(path.exists() for path in (outside, symlink, pending_req, req, res)))
        self.assertEqual([json.loads(line) for line in self.index.read_bytes().splitlines()],
                         [missing, unsafe, linked])
        pending_res.write_text('{"usage":{"input_tokens":1,"output_tokens":1}}')
        self.index_rows()
        self.assertEqual(self.collect()[0]["api_ingested"], 1)

    def test_request_groups_keep_distinct_tool_schemas_and_daily_samples(self):
        first, first_req, _ = self.fixture("prior", self.now - 86400)
        next_day, next_req, _ = self.fixture("next", self.now - 60, schema="number")
        separate, separate_req, _ = self.fixture("separate", self.now - 40, sid="different",
                                                  entrypoint="sdk-cli")
        self.index_rows(first, next_day, separate)
        _, rows = self.collect()
        self.assertTrue(all(path.exists() for path in (first_req, next_req, separate_req)))
        cli, sdk = rows
        self.assertEqual([cli["entrypoint"], sdk["entrypoint"]], ["cli", "sdk-cli"])
        self.assertEqual(len(cli["systems"]), 1)
        self.assertEqual(len(cli["tool_sets"]), 2)
        self.assertEqual({tuple(group["names"]) for group in cli["tool_sets"]}, {("Read", "Write")})

    def test_append_to_old_inode_during_compaction_is_recovered(self):
        first, _, _ = self.fixture("first", self.now - 20)
        late, late_req, late_res = self.fixture("late", self.now - 10)
        self.index_rows(first)
        original_swap = _ApiBodyCollector._swap
        with self.index.open("ab", buffering=0) as writer:
            def append_after_swap(collector, staged_name):
                original_swap(collector, staged_name)
                writer.write(json.dumps(late).encode() + b"\n")

            with patch.object(_ApiBodyCollector, "_swap", append_after_swap):
                self.assertEqual(self.collect()[0]["api_ingested"], 1)
            self.assertTrue(late_req.exists() and late_res.exists())
        stats, rows = self.collect()
        self.assertEqual(stats["api_ingested"], 1)
        self.assertEqual(rows[0]["requests"], 2)
        self.assertFalse(late_req.exists() or late_res.exists())

    def test_body_replaced_between_check_and_removal_survives(self):
        row, req, res = self.fixture("retire", self.now - 10)
        incoming = self.home / "replacement"
        incoming.write_text('{"meaning":"new un-ingested file"}')
        self.index_rows(row)
        real_rename = os.rename

        def replace_before_retirement(src, dst, **fds):
            if src == res.name:
                incoming.replace(res)
            return real_rename(src, dst, **fds)

        with patch("usage_ledger.os.rename", side_effect=replace_before_retirement):
            self.collect()
        self.assertEqual(res.read_text(), '{"meaning":"new un-ingested file"}')
        self.assertTrue(req.exists())

    def test_rollback_leaves_index_and_bodies_intact(self):
        first, first_req, first_res = self.fixture("rollback1", self.now - 20)
        second, second_req, second_res = self.fixture("rollback2", self.now - 10)
        self.index_rows(first, second)
        original = _ApiBodyCollector._ingest

        def fail_on_second(collector, row):
            if row["request_id"] == second["request_id"]:
                raise RuntimeError("interrupted collection")
            return original(collector, row)

        with patch.object(_ApiBodyCollector, "_ingest", fail_on_second):
            with self.assertRaisesRegex(RuntimeError, "interrupted collection"):
                self.collect()
        self.assertTrue(all(path.exists() for path in (first_req, first_res, second_req, second_res)))
        self.assertEqual([json.loads(line) for line in self.index.read_bytes().splitlines()], [first, second])
        self.assertEqual(self.collect()[0]["api_ingested"], 2)

    def test_report_and_collect_subcommands_are_isolated(self):
        row, req, res = self.fixture("one", self.now - 10)
        self.index_rows(row)
        base = [sys.executable, "-B", str(SERVER / "usage-report"), "--claude-home", str(self.home / "claude"),
                "--codex-home", str(self.home / "codex"), "--sess-dir", str(self.sess)]
        report_args = ["--requests", "--json", "--since", "1970-01-01", "--until", "2099-01-01"]
        empty = subprocess.run(base + report_args, check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(empty.stdout)["api_requests"], [])
        self.assertTrue(req.exists() and res.exists())
        subprocess.run(base + ["--collect-only"], check=True, capture_output=True, text=True)
        post = subprocess.run(base + report_args, check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(post.stdout)["api_requests"][0]["requests"], 1)
        self.assertFalse(res.exists())
