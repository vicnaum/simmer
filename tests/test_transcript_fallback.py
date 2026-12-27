import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
import os
import tempfile
import unittest

import transcript


class ModelFallbackTest(unittest.TestCase):
    """Claude's safeguards can move a whole session to a weaker model; the list must say so until it is back."""

    def setUp(self):
        self.path = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "s.jsonl")

    def add(self, *records):
        with open(self.path, "a") as f:
            f.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in records)
        return transcript.model_fallback(self.path)

    @staticmethod
    def says(model, **extra):
        return {"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": "hi"}]}, **extra}

    SWITCH = {"type": "system", "subtype": "model_refusal_fallback", "content": "Switched to Opus 4.8.", "level": "warning",
              "originalModel": "claude-opus-5-6", "fallbackModel": "claude-opus-4-8", "apiRefusalCategory": "cyber",
              "timestamp": "2026-12-27T08:58:42Z", "uuid": "u"}

    def test_reported_until_another_model_answers(self):
        self.assertIsNone(self.add(self.says("claude-opus-5-6")))
        found = self.add(self.SWITCH)
        self.assertEqual((found["from"], found["to"], found["category"]), ("claude-opus-5-6", "claude-opus-4-8", "cyber"))
        self.assertTrue(self.add(self.says("claude-opus-4-8"), self.says("<synthetic>"), self.says("claude-haiku-4-5", isSidechain=True)))
        self.assertIsNone(self.add(self.says("claude-opus-5-6")))
        self.assertTrue(self.add(self.SWITCH))

    def test_choosing_a_model_ends_it_and_talking_about_it_does_not(self):
        self.add(self.SWITCH)
        self.assertTrue(self.add({"type": "user", "origin": {"kind": "human"}, "message": {"content": "Set model to what?"}}))
        self.assertIsNone(self.add({"type": "user", "message": {
            "content": "<local-command-stdout>Set model to Opus 5.6 for this session only</local-command-stdout>"}}))

    def test_a_half_written_line_is_read_again_and_a_missing_file_is_fine(self):
        line = json.dumps(self.SWITCH, separators=(",", ":"))
        with open(self.path, "a") as f:
            f.write(line[:60])
        self.assertIsNone(transcript.model_fallback(self.path))
        with open(self.path, "a") as f:
            f.write(line[60:] + "\n")
        self.assertTrue(transcript.model_fallback(self.path))
        self.assertIsNone(transcript.model_fallback(self.path + "x"))

    def test_the_conversation_shows_it(self):
        rows = transcript.rows_from_record(self.SWITCH, 0)
        self.assertEqual([(r["k"], r["text"]) for r in rows], [("error", "Switched to Opus 4.8.")])


if __name__ == "__main__":
    unittest.main()
