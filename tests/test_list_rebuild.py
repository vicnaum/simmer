import unittest_sandbox  # noqa: F401 - set paths before importing server

import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import server
from sess_state import StateStore


class ListRebuildTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = root / "projects" / "sample"
        self.folder.mkdir(parents=True)
        self.store = StateStore(root / "state", claude_roots=lambda: [root])
        self.sid = "11111111-1111-4111-8111-111111111111"
        self.path = self.folder / (self.sid + ".jsonl")
        self.path.write_text(json.dumps(dict(type="user", cwd=str(root), sessionId=self.sid,
                                             message=dict(role="user", content="Hello"))) + "\n")
        self.live, self.threads, self.dialogs = [], [], []
        self.cache = server.RowCache()
        self.enterContext(patch.multiple(server, STORE=self.store, STATUS_DIR=str(root), PATHS={},
                                         _list_cache=self.cache, live=lambda: self.live, history=lambda: {},
                                         usage=lambda *a, **kw: {}, plan_values=lambda: {},
                                         historical_registrations=lambda *a, **kw: {}))
        self.enterContext(patch.multiple(server.BRIDGE, list=lambda *a, **kw: self.threads,
                                         dialogs=lambda: self.dialogs, models_shown=lambda: []))
        self.enterContext(patch.object(server.SESSION_COSTS, "get", return_value=None))
        self.enterContext(patch.object(server.actions, "jobs", return_value={}))
        self.enterContext(patch.object(server.asks, "collect", return_value={}))
        self.rec = dict(sessionId=self.sid, cwd=str(root), _proc_start=0, account="a", status="idle")
        self.live.append(self.rec)

    def rows(self, verify=True):
        data = server.collect(7, verify=verify)
        return {r["sid"]: r for p in data["projects"] for r in p["sessions"]}

    def test_report_rule_must_belong_to_current_process(self):
        info = dict(rule=100, answer=110, work=120)
        server.asks.collect.return_value = {self.sid: info}
        self.assertEqual(self.rows()[self.sid]["attention"], info)
        self.rec["_proc_start"] = 101
        self.assertNotIn("attention", self.rows()[self.sid])

    def test_reuse_and_repair(self):
        self.rows()
        with patch.object(server, "make_row", wraps=server.make_row) as make:
            self.dialogs.append({"sid": self.sid})
            self.assertEqual(server.collect(7)["dialogs"], self.dialogs)
            self.assertEqual(make.call_count, 0)
            self.assertTrue(server.asks.collect.called)
            self.rec.update(status="busy")
            self.assertEqual(self.rows(False)[self.sid]["status"], "busy")
            self.assertEqual(make.call_count, 1)
        self.cache.rows[self.sid][1]["title"] = "stale"
        with self.assertRaisesRegex(AssertionError, "projects"):
            self.rows()
        self.cache.check_at = 0
        with self.assertLogs(level="WARNING") as logs:
            self.assertNotEqual(self.rows(False)[self.sid]["title"], "stale")
        self.assertIn("title", logs.output[0])
        self.rows()

    def test_changes(self):
        self.assertTrue(self.rows()[self.sid]["running"])
        self.store.rename({self.sid: "New name"}, "user")
        self.store.set_kept(self.sid, True)
        row = self.rows()[self.sid]
        self.assertEqual(row["title"], "New name")
        self.assertTrue(row["kept"])
        self.rec.update(account="b")
        self.assertEqual(self.rows()[self.sid]["account"], "b")
        self.live.clear()
        self.store.set_state("done", key=self.sid)
        self.assertFalse(self.rows()[self.sid]["running"])
        self.assertEqual(self.rows()[self.sid]["state"], "done")
        self.path.unlink()
        self.assertNotIn(self.sid, self.rows())

    def test_codex_worker_and_status_changes(self):
        thread = dict(id="child", status={"type": "idle"}, updatedAt=time.time())
        self.threads.append(thread)
        key = "codex:child"
        self.assertEqual(self.rows()[key]["status"], "idle")
        thread["status"].update(type="active", activeFlags=["waitingOnApproval"])
        self.assertEqual(self.rows()[key]["status"], "waiting")
        with patch.object(server, "spawn_index", return_value={
                key: dict(role="worker", spawned_by=dict(session_id=self.sid))}):
            self.assertEqual(self.rows()[key]["parent"], self.sid)
        self.assertIsNone(self.rows()[key]["parent"])
        file = Path(server.STATUS_DIR) / "sample.json"
        stamp = int(time.time()) * 10**9
        for n in (1, 2):
            file.write_text(json.dumps(dict(sid=self.sid, used=n, ts=stamp)))
            os.utime(file, ns=(stamp, stamp + n))
            self.assertEqual(self.rows()[self.sid]["ctx"], n)
        file.unlink()
        self.assertEqual(self.rows()[self.sid]["ctx"], 0)

    def test_clock_moves_both_ways(self):
        now = time.time()
        facts = dict(ctx=1, model="", stripped=False, req_sent=now, fresh=True,
                     in_flight=False, pending=[], last_real=None)
        with patch.object(server, "scan", return_value=facts):
            for delta in (0, 3601, 1):
                with patch.object(time, "time", return_value=now + delta):
                    self.assertEqual(bool(self.rows()[self.sid]["warm_until"]), delta < 3600)

    def test_stats_are_local_to_one_pass(self):
        real_stat = os.stat
        seen = []

        def track(path, *args, **kwargs):
            if str(path) == str(self.path):
                seen.append(path)
            return real_stat(path, *args, **kwargs)

        self.rows()
        with patch.object(server.os, "stat", track):
            self.rows(False)
        self.assertEqual(len(seen), 2)  # discovery in the CLI store, then the web collector
        first = server.stat_key(self.path)
        with self.path.open("a") as stream:
            stream.write('{"type":"custom-title","customTitle":"Edited"}\n')
        self.assertNotEqual(server.stat_key(self.path), first)
        self.rows()

    def test_switching_lookback_preserves_reuse(self):
        self.live.clear()
        when = time.time() - 3 * 86400
        os.utime(self.path, (when, when))
        self.enterContext(patch.object(server, "history", return_value={
            self.sid: dict(last=when, first=when, n=1, text="x", first_text="x")}))
        self.assertIn(self.sid, self.rows())
        with patch.object(server, "make_row", wraps=server.make_row) as make:
            self.assertEqual(server.collect(1)["totals"]["sessions"], 0)
            self.assertIn(self.sid, self.rows(False))
            self.assertEqual(make.call_count, 0)
