"""Anthropic's security program: detected per account, corrected by the user, and used for a flagged session."""
import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import actions
import security_program as program


class SecurityProgramTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(actions, "SESS", str(self.root)))
        program._seen.clear()
        self.profiles = [self.profile("a", "claude-opus-5-6", "claude-mythos-5-2"), self.profile("b", "claude-opus-5-6"),
                         self.profile("c")]
        self.enterContext(patch.object(program.claude_profiles, "configured", side_effect=lambda: self.profiles))

    def profile(self, letter, *models):
        config = self.root / f"{letter}.json"
        config.write_text(json.dumps({"additionalModelCostsCache": {m: {} for m in models},
                                      "cachedFeatureFlags": {"x": ["Mythos"]}}))    # the name alone is in every account
        return SimpleNamespace(id=letter, config=config)

    def test_only_an_account_that_lists_the_models_is_detected(self):
        self.assertEqual([program.detected(p) for p in self.profiles], [True, False, False])
        self.profiles[1].config.write_text(json.dumps({"additionalModelCostsCache": {"claude-mythos-5-2": {}}}))
        self.assertTrue(program.detected(self.profiles[1]))
        for broken in ("", "[]", '{"additionalModelCostsCache": null}'):
            self.profiles[2].config.write_text(broken)
            self.assertFalse(program.detected(self.profiles[2]))
        self.assertFalse(program.detected(SimpleNamespace(id="z", config=self.root / "gone.json")))

    def test_the_users_word_counts_until_it_says_the_same(self):
        a, b, _ = self.profiles
        program.choose(b, True)
        program.choose(a, False)
        self.assertEqual((program.member(a), program.member(b)), (False, True))
        program.choose(b, False)
        program.choose(a, True)
        self.assertNotIn("claude_security", json.loads((self.root / "settings.json").read_text()))
        self.assertRaises(ValueError, program.choose, a, "yes")

    def test_a_flagged_session_is_offered_an_account_in_the_program(self):
        self.assertEqual([program.better_account(x) for x in "abc"], [None, "a", "a"])
        program.choose(self.profiles[0], False)
        self.assertEqual([program.better_account(x) for x in "abc"], [None, None, None])
        with patch.object(program.claude_profiles, "configured", side_effect=ValueError):
            self.assertIsNone(program.better_account("b"))


if __name__ == "__main__":
    unittest.main()
