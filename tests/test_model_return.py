import unittest_sandbox  # noqa: F401 - isolate homes before importing sess

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

import model_return

NOW = 1798365600.0
STRONG, WEAK = "claude-opus-5-6", "claude-opus-4-8"


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def flag(t):
    return {"type": "system", "subtype": "model_refusal_fallback", "originalModel": STRONG, "fallbackModel": WEAK,
            "apiRefusalCategory": "cyber", "timestamp": stamp(t)}


def says(model, id, *tools):
    return {"type": "assistant", "uuid": id, "message": {"model": model, "id": id, "content": [
        {"type": "tool_use", "id": i, "name": name, "input": given} for i, name, given in tools] or [
        {"type": "text", "text": "hi"}]}}


def result(id):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id, "content": "ok"}]}}


def chose(name):
    return {"type": "user", "message": {"content": f"<local-command-stdout>Set model to `{name}`</local-command-stdout>"}}


class ModelReturnTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = os.path.join(folder, "s.jsonl")
        self.running, self.models, self.stops, self.told, self.backs = True, [], [], [], []
        self.r = self.returner(folder)

    def returner(self, folder):
        return model_return.Returner(lambda sid: self.running, lambda sid, m: self.models.append(m),
                                     self.stops.append, lambda sid, t: self.told.append(t),
                                     lambda sid, uuid: self.backs.append(uuid) or True,
                                     os.path.join(folder, "returns.json"))

    def add(self, *records):
        with open(self.path, "a") as f:
            f.writelines(json.dumps(r, separators=(",", ":")) + "\n" for r in records)

    def cycle(self, t):
        """Flagged at t, stopped and back at t + 5."""
        self.add(flag(t))
        self.r.step("s", self.path, t)
        self.add(chose("Opus 5.6"))
        self.r.step("s", self.path, t + 5)
        self.add(says(STRONG, f"m{t}"))

    def test_waits_for_a_running_tool_then_stops_the_turn_once(self):
        self.add(says(STRONG, "a"), flag(NOW), says(WEAK, "b", ("t1", "Edit", {"file_path": "/x.py"})))
        self.r.step("s", self.path, NOW)
        self.assertEqual((self.models, self.stops), ([STRONG], []))
        self.add(result("t1"))
        self.r.step("s", self.path, NOW + 1)
        self.r.step("s", self.path, NOW + 2)
        self.assertEqual((self.models, self.stops), ([STRONG], ["s"]))
        self.r.step("s", self.path, NOW + 7)            # the stop didn't take
        self.assertEqual(self.stops, ["s", "s"])

    def test_back_it_is_told_once_what_the_weaker_model_did(self):
        self.add(flag(NOW), says(WEAK, "b", ("t1", "Edit", {"file_path": "/x.py"}), ("t2", "Bash", {"command": "ls"})),
                 result("t1"), result("t2"))
        self.r.step("s", self.path, NOW)
        self.add(chose("Opus 5.6"))
        self.r.step("s", self.path, NOW + 5)
        self.r.step("s", self.path, NOW + 6)
        self.assertEqual(len(self.told), 1)
        self.assertIn("Opus 4.8 did 1 step, 1 command and changed /x.py in between.", self.told[0])
        self.assertIn("carry on where you were", self.told[0])

    def test_repeated_flags_name_the_material_then_hand_over_then_hold(self):
        self.cycle(NOW)
        self.add(says(STRONG, "r", ("t", "Bash", {"description": "Read the notes"})), result("t"))
        self.cycle(NOW + 60)
        self.cycle(NOW + 120)
        self.cycle(NOW + 180)
        self.assertEqual(len(self.told), 3)
        self.assertIn("Bash: Read the notes", self.told[1])
        self.assertIn("another agent", self.told[2])
        self.assertEqual(self.models, [STRONG] * 3)         # returned three times, then held on the fourth flag

    def test_after_the_cap_it_holds_on_the_weaker_model_until_the_user_acts(self):
        for i in range(3):
            self.cycle(NOW + 60 * i)
        self.add(flag(NOW + 180))
        self.r.step("s", self.path, NOW + 180)
        self.assertEqual(self.models, [STRONG] * 3)         # three returns, then no more switching back
        self.assertIn("s", self.stops)                      # the weaker-model turn is stopped
        self.assertTrue(self.r.held("s", self.path))
        self.assertFalse(self.r.gave_up("s", self.path))    # held, not the stuck-then-edit path
        self.add(says(STRONG, "z"))                         # the user switched back and it answered
        self.assertFalse(self.r.held("s", self.path))

    def test_flagged_again_before_it_could_answer_it_is_not_told_to_carry_on_again(self):
        self.add(flag(NOW))
        self.r.step("s", self.path, NOW)
        self.add(chose("Opus 5.6"))
        self.r.step("s", self.path, NOW + 5)
        self.add({**says(STRONG, "x"), "uuid": "gone"}, {**flag(NOW + 8), "retractedMessageUuids": ["gone"]})
        self.r.step("s", self.path, NOW + 8)
        self.add(chose("Opus 5.6"))
        self.r.step("s", self.path, NOW + 12)
        self.assertEqual((len(self.told), self.models), (1, [STRONG, STRONG]))
        self.assertTrue(self.r.gave_up("s", self.path))

    def fails_twice(self, *first):
        """A message comes in, and neither it nor the note after the return gets an answer."""
        self.add(says(STRONG, "before"), *first)
        for t in (NOW, NOW + 8):
            self.add(flag(t))
            self.r.step("s", self.path, t)
            self.add(chose("Opus 5.6"))
            self.r.step("s", self.path, t + 4)
            self.add({"type": "user", "uuid": f"n{t}", "message": {"content": "[Simmer] You are back"}})
        self.running = False
        self.r.step("s", self.path, NOW + 13)
        self.r.step("s", self.path, NOW + 14)

    PEER = {"type": "user", "uuid": "peer", "isMeta": True, "origin": {"kind": "peer"},
            "message": {"content": "Another Claude session sent a message:\n[#x] [2026-12-27 11:39] eng-a → you: hello"}}

    def test_what_cannot_be_answered_is_taken_out_once(self):
        self.fails_twice(self.PEER)
        self.assertEqual(self.backs, ["peer"])
        self.assertIn("the last messages from eng-a", self.told[-1])
        self.add(flag(NOW + 20))
        self.r.step("s", self.path, NOW + 20)
        self.add(chose("Opus 5.6"))
        for t in (24, 25, 26):
            self.r.step("s", self.path, NOW + t)
        self.assertEqual((len(self.backs), len(self.told)), (1, 2))
        self.assertTrue(self.r.gave_up("s", self.path))

    def test_the_users_own_message_and_finished_work_are_never_taken_out(self):
        self.fails_twice({"type": "user", "uuid": "me", "origin": {"kind": "human"}, "message": {"content": "do this"}})
        self.assertEqual(self.backs, [])
        self.add(says(STRONG, "ok"))
        self.fails_twice(self.PEER, says(WEAK, "w", ("t", "Bash", {"command": "ls"})), result("t"))
        self.assertEqual(self.backs, [])

    def test_a_slimmed_or_woken_session_starts_on_the_users_model(self):
        self.add(says(STRONG, "a"))
        self.assertIsNone(model_return.users_model(self.path))
        self.add(flag(NOW), says(WEAK, "b"))
        self.assertEqual(model_return.users_model(self.path), STRONG)
        self.add(chose("Opus 5.6"))
        self.assertEqual(model_return.users_model(self.path), STRONG)
        self.add(chose("Opus 4.8"))
        self.assertIsNone(model_return.users_model(self.path))
        self.add(flag(NOW + 9), says(STRONG, "c"))
        self.assertIsNone(model_return.users_model(self.path))

    def test_a_flag_much_later_starts_over(self):
        self.cycle(NOW)
        self.cycle(NOW + 3600)
        self.assertIn("Carry on where you were", self.told[1])

    def test_old_switches_and_the_users_own_choice_are_left_alone(self):
        self.add(flag(NOW - 7200))
        self.r.step("s", self.path, NOW)
        self.assertEqual((self.models, self.stops), ([], []))
        self.add(flag(NOW))
        self.r.step("s", self.path, NOW)
        self.add(chose("Opus 4.8"))
        self.r.step("s", self.path, NOW + 5)
        self.r.step("s", self.path, NOW + 9)
        self.assertEqual(self.told, [])

    def test_a_restarted_server_does_not_repeat_itself(self):
        self.cycle(NOW)
        self.returner(os.path.dirname(self.path)).step("s", self.path, NOW + 10)
        self.assertEqual((len(self.told), len(self.models)), (1, 1))

    def test_a_session_that_was_never_flagged_is_left_alone(self):
        self.add(says(STRONG, "a"))
        self.r.step("s", self.path, NOW)
        self.assertEqual((self.models, self.stops, self.told), ([], [], []))


if __name__ == "__main__":
    unittest.main()
