import unittest_sandbox  # noqa: F401
import json
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

import trim

BLOCKS = [{"start": 1, "who": "user", "ts": "2026-01-15T10:00:00Z", "text": "Which color?"},
          {"start": 2, "who": "agent", "ts": "2026-01-15T10:01:00Z", "text": "Let me look.\nBlue or red?", "from": 2},
          {"start": 4, "who": "user", "ts": "2026-01-15T10:02:00Z", "text": "The first one."},
          {"start": 5, "who": "other", "ts": "2026-01-15T10:03:00Z", "text": "x" * 5000},
          {"start": 6, "who": "agent", "ts": "2026-01-15T10:04:00Z", "text": "Done.", "from": 6}]
PROFILE = SimpleNamespace(env=lambda: {})


def answers(*texts):
    replies = [subprocess.CompletedProcess([], 0, json.dumps({"result": t, "total_cost_usd": 0.5}), "") for t in texts]
    return mock.patch.object(trim.subprocess, "run", side_effect=replies)


class Trim(unittest.TestCase):
    def test_only_ranges_count_as_an_answer(self):
        self.assertEqual(trim.ranges("2-3\n 7 \n", 1, 9), [(2, 3), (7, 7)])
        self.assertEqual(trim.ranges("None.", 1, 9), [])
        for bad in ("Delete 2-3", "5-2", "2-3, 5", "", "none\n2-3", "1-99999999999", "0"):
            with self.assertRaises(ValueError):
                trim.ranges(bad, 1, 9)

    def test_second_reader_brings_lines_back_and_users_lines_never_go(self):
        with answers("1-6", "3") as run:
            self.assertEqual(trim.read_part(BLOCKS, PROFILE), ({2, 6}, 1.0))
        second = run.call_args_list[1].kwargs["input"]
        self.assertIn("- 2: Let me look.", second)
        self.assertIn("  1: Which color?", second)

    def test_a_bad_answer_is_asked_again_then_fails(self):
        with answers("Sure! 2-3", "none"):
            self.assertEqual(trim.read_part(BLOCKS, PROFILE), (set(), 0.5))
        with answers("2", "", ""), self.assertRaises(RuntimeError):
            trim.read_part(BLOCKS, PROFILE)
        with answers("no idea", "no idea"), self.assertRaises(RuntimeError):
            trim.read_part(BLOCKS, PROFILE)

    def test_parts_keep_blocks_whole_and_long_mail_is_shown_short(self):
        self.assertEqual([[b["start"] for b in p] for p in trim.parts(BLOCKS, 60)], [[1, 2, 4], [5], [6]])
        self.assertLess(len(trim.render(BLOCKS)), 1000)

    def test_applies_what_both_readers_left(self):
        api = SimpleNamespace(trim_rows=lambda path, keep_messages=0: {"digest": "d", "lines": 6, "blocks": BLOCKS}, trim_apply=mock.Mock(
            return_value={"deleted_lines": 2, "refused_lines": 0, "removed_records": 1}))
        with answers("2\n6", "none"):
            result = trim.trim(api, "x.jsonl", profile=PROFILE)
        api.trim_apply.assert_called_once_with("x.jsonl", "d", [[2, 2], [6, 6]], keep=())
        self.assertEqual(result["cost"], 1.0)


if __name__ == "__main__":
    unittest.main()
