import unittest_sandbox  # noqa: F401
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import server
import slim


def message(kind, text):
    return {"type": kind, "origin": {"kind": "human"} if kind == "user" else {}, "message": {"content": text}}


class TrimMode(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "one.jsonl"
        self.path.write_text("{}\n")
        self.api = Mock()
        self.api.prices.return_value = (1, 2)
        self.enterContext(patch.object(slim.skills_api, "require", return_value=self.api))

    def estimate(self, chain):
        self.api.slim_preview.return_value = dict(chain=chain, tokens_saved=0, tool_lengths=[],
                                                  mail=dict(count=2, tokens_saved=20_000, share=0.4, tokens=20_000))
        slim._estimate.cache_clear()
        return slim.estimate(self.path, 200_000, 10, 4)["modes"]

    def test_estimate_counts_only_the_agents_words(self):
        modes = self.estimate([message("user", "u" * 30_000), message("assistant", "a" * 100_000)])
        self.assertEqual(modes["trim"]["ctx"], 200_000 - 20_000 - 15_000)
        self.assertAlmostEqual(modes["trim"]["extra"], 1.03, 2)

    def test_the_untouched_range(self):
        chain = [message("assistant", "a" * 100_000), message("user", "now"), message("assistant", "b" * 100_000)]
        self.api.slim_preview.return_value = dict(chain=chain, tokens_saved=0, tool_lengths=[],
                                                  kept=dict(messages=1, tokens=30_000, images=10_000, from_pos=1, from_uuid="u1"),
                                                  calibrated=dict(factor=1.5, before=300_000, after=240_000))
        slim._estimate.cache_clear()
        result = slim.estimate(self.path, 200_000, 1, 4)
        self.assertEqual((result["kept"], result["modes"]["strip"]["ctx"]), (40_000, 140_000))
        self.assertEqual(result["modes"]["trim"]["ctx"], 140_000 - 16_875)
        self.assertEqual(self.api.slim_preview.call_args.kwargs, {"keep_messages": 1})
        slim.estimate(self.path, 200_000, 10, 4, untouched=False)       # an agent's slim and the automatic one
        self.assertEqual(self.api.slim_preview.call_args.kwargs, {})

    def test_every_kind_of_slim_leaves_the_range_alone(self):
        for mode in ("strip", "stripmail", "trim"):
            for untouched, expected in ((True, {"keep_messages": 2}), (False, {})):
                fork = self.root / "two.jsonl"
                fork.write_text("{}\n")
                self.api.strip_all.return_value = {"fork": "two", "path": str(fork)}
                with patch.object(slim.trim, "trim", return_value={}) as readers:
                    slim.slim(self.path, mode, 2, summary_profile=Mock(), untouched=untouched)
                flags = self.api.strip_all.call_args.kwargs
                self.assertEqual({k: v for k, v in flags.items() if k == "keep_messages"}, expected)
                if mode == "trim":
                    self.assertEqual({k: v for k, v in readers.call_args.kwargs.items() if k == "keep_messages"}, expected)

    def test_little_text_is_not_worth_the_readers(self):
        self.assertIn("error", self.estimate([message("assistant", "short")])["trim"])

    def test_a_failed_reader_leaves_no_fork_behind_and_the_original_alone(self):
        fork = self.root / "two.jsonl"
        fork.write_text("{}\n")
        self.api.strip_all.return_value = {"fork": "two", "path": str(fork)}
        with patch.object(slim.trim, "trim", side_effect=RuntimeError("reader")), self.assertRaises(RuntimeError):
            slim.slim(self.path, "trim", summary_profile=Mock())
        self.assertTrue(self.api.strip_all.call_args.kwargs["mail"])
        self.assertEqual([p.name for p in self.root.glob("*")], ["one.jsonl"])
        self.assertEqual(self.path.read_text(), "{}\n")

    def test_the_unfinished_fork_is_out_of_sight_while_the_readers_read(self):
        fork = self.root / "two.jsonl"
        fork.write_text("{}\n")
        self.api.strip_all.return_value = {"fork": "two", "path": str(fork)}

        def readers(api, path, profile):
            self.assertFalse(fork.exists())
            self.assertEqual(len(list(self.root.glob("*.jsonl"))), 1)
            path.write_text("trimmed\n")
            return {"cost": 1}
        with patch.object(slim.trim, "trim", side_effect=readers):
            self.assertEqual(slim.slim(self.path, "trim", summary_profile=Mock()), ("two", {"mode": "trim", "trim": {"cost": 1}}))
        self.assertEqual(fork.read_text(), "trimmed\n")
        self.assertEqual(sorted(p.name for p in self.root.glob("*")), ["one.jsonl", "two.jsonl"])

    def test_an_original_opened_meanwhile_goes_on_and_the_copy_is_set_aside(self):
        fork = self.root / "two.jsonl"
        fork.write_text("{}\n")
        with (patch.object(server, "transcript_of", side_effect=lambda sid: str(self.root / f"{sid}.jsonl")),
              patch.object(server.driver, "registry_record", side_effect=[None, {"pid": 1}]),
              patch.object(server.slim, "slim", return_value=("two", {})),
              patch.object(server, "move_keepalive") as moved, self.assertRaises(ValueError)):
            server.slim_into_fork("one", "trim", 10)
        moved.assert_not_called()
        self.assertEqual(sorted(p.name for p in self.root.glob("*")), ["one.jsonl", "two.jsonl.failed"])

    def test_agents_and_the_automatic_slim_never_start_it(self):
        with self.assertRaises(ValueError):
            server.api_agent_slim({"mode": "trim", "target": "x", "by": "x"})
        with patch.object(server.slim, "estimate", return_value={"modes": {
                "strip": {"ctx": 900_000}, "offload": {"ctx": 900_000}, "trim": {"ctx": 100_000}}}):
            self.assertIsNone(server.auto_slim_mode(str(self.path), 950_000, "m", 1_000_000))


if __name__ == "__main__":
    unittest.main()
