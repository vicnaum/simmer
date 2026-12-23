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
