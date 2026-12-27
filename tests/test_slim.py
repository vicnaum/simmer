import unittest_sandbox  # noqa: F401
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import slim


class EstimateTests(unittest.TestCase):
    def test_cache_revision_keep_prices_and_private_results(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        p = root / "one"
        p.write_bytes(b"a")
        api = Mock()
        api.prices.return_value = (1, 2)
        api.slim_preview.return_value = dict(chain=[], tokens_saved=5, tool_lengths=[])
        self.enterContext(patch.object(slim.skills_api, "require", return_value=api))
        slim.estimate(p, 100, 10, 5)["modes"]["asis"]["error"] = "account"
        self.assertNotIn("error", slim.estimate(p, 100, 10, 5)["modes"]["asis"])
        self.assertEqual(api.slim_preview.call_count, 1)
        stamp = p.stat().st_mtime_ns
        p.write_bytes(b"aa")
        os.utime(p, ns=(stamp, stamp))
        slim.estimate(p, 100, 10, 5)
        os.utime(p, ns=(stamp, stamp + 1000000000))
        slim.estimate(p, 100, 10, 5)
        slim.estimate(p, 100, 11, 5)
        slim.estimate(p, 101, 11, 5)
        slim.estimate(p, 101, 11, 6)
        other = root / "two"
        os.link(p, other)
        slim.estimate(other, 101, 11, 6)
        self.assertEqual(api.slim_preview.call_count, 7)

    def test_stripmail_optional_preview_and_verified_fork(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "source"
        path.write_text("test")
        api = Mock()
        api.prices.return_value = (1, 2)
        api.slim_preview.return_value = dict(chain=[], tokens_saved=5000, tool_lengths=[])
        self.enterContext(patch.object(slim.skills_api, "require", return_value=api))
        self.assertNotIn("stripmail", slim.estimate(path, 100000, 10, 5)["modes"])
        api.slim_preview.return_value["mail"] = dict(tokens_saved=40000, share=.5, count=10)
        self.assertEqual(slim.estimate(path, 100000, 11, 5)["modes"]["stripmail"],
                         dict(ctx=55000, cost=.55, mail=.5, count=10))
        api.strip_all.return_value = dict(fork="copy", path=str(path.parent / "copy"))
        slim.slim(path, "stripmail", agents={}, summary_profile="a")
        api.strip_all.assert_called_once_with(path, mail=True, agents={})
        api.verify.assert_called_once_with(path.parent / "copy")

    def test_strip_with_extras_names_what_it_removes(self):
        self.assertEqual(slim.extras("strip+calls+files"), ("calls", "files"))
        self.assertEqual([slim.mode_ok(m) for m in ("strip", "trim", "strip+", "strip+calls+calls", "trim+calls",
                                                    "strip+rm", None, 3)], [True, True] + [False] * 6)

    def test_stripmail_with_installed_preview_and_session_list(self):
        import json
        import server
        import uuid

        api = slim.skills_api.require()
        if not getattr(api, "MAIL_PREVIEW", False):
            self.skipTest("installed skills predate mail preview")
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / (str(uuid.uuid4()) + ".jsonl")
        mail = "📨 agent-chat (reader):\n" + "\n".join(
            f"[#test] [2026-01-01 10:0{i}] writer → you: " + "x" * 1000 for i in range(6))
        first = dict(sessionId=path.stem, uuid=str(uuid.uuid4()), parentUuid=None, isSidechain=False,
                     type="user", message=dict(role="user", content=mail), origin=dict(kind="peer"),
                     timestamp="2026-01-01T10:06:00Z")
        last = dict(first, uuid=str(uuid.uuid4()), parentUuid=first["uuid"], origin=dict(kind="human"),
                    message=dict(role="user", content="Continue"), timestamp="2026-01-02T10:06:00Z")
        path.write_text(json.dumps(first) + "\n" + json.dumps(last) + "\n")
        rows = [dict(agent="writer", running=True, first_prompt="review"),
                dict(agent_was="writer", running=False, first_prompt="older")]
        with patch.dict(server._snapshot, result={"projects": [{"sessions": rows}]}):
            opts = server.slim_options("stripmail")
        preview = api.slim_preview(path, 4000, **opts)
        choice = slim.estimate(path, preview["tokens_before"], 0, 5, **opts)["modes"]["stripmail"]
        fork, _ = slim.slim(path, "stripmail", **opts)
        copy = path.with_name(fork + ".jsonl")
        self.assertIn("review | running", copy.read_text())
        self.assertEqual(choice["ctx"], api.slim_preview(copy, 4000, **opts)["tokens_before"])
