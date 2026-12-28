import unittest_sandbox  # noqa: F401 - isolate homes before importing Simmer's modules

import os
import tempfile
import unittest
from unittest.mock import patch

import outbox


class CarryTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(outbox, "OUTBOX", os.path.join(folder, "outbox.json")))
        self.enterContext(patch.object(outbox, "BOX_SAVED", os.path.join(folder, "box-saved.json")))

    def test_unsent_messages_follow_the_session_to_its_new_id(self):
        old, new = "old-session", "new-session"
        outbox.add(old, "failed one", client_id="a", state="failed", error="the session isn't running")
        outbox.add(old, "queued one", client_id="b", state="queued")
        outbox.add(old, "already sent", client_id="c", state="delivered")
        self.assertEqual(outbox.carry(old, new), 2)
        moved = {i["id"]: i for i in outbox.load().get(new, [])}
        self.assertEqual(set(moved), {"a", "b"})
        self.assertEqual(moved["a"]["origin"], old)
        self.assertEqual([i["id"] for i in outbox.load().get(old, [])], ["c"])
        self.assertEqual(outbox.carry(new, new), 0)

    def test_a_message_being_edited_is_out_of_the_queue_until_it_is_saved(self):
        for iid, text in (("a", "first"), ("b", "second")):
            outbox.add("s", text, client_id=iid)
        self.assertEqual(outbox.hold("s", "a")["state"], "editing")
        self.assertEqual([i["id"] for i in outbox.claim("s")], ["b"])       # the turn ends: only the other one goes
        self.assertEqual(outbox.claim("s"), [])
        self.assertEqual([i["text"] for i in outbox.visible_items("s")][0], "first")     # still shown, also after a reload
        with self.assertRaisesRegex(ValueError, "Too late to edit"):
            outbox.hold("s", "b")
        saved = outbox.edit("s", "a", "first, edited")
        self.assertEqual((saved["state"], saved["text"]), ("queued", "first, edited"))
        self.assertEqual([i["text"] for i in outbox.claim("s")], ["first, edited"])

    def test_editing_can_be_given_up_or_the_message_cancelled(self):
        outbox.add("s", "one", client_id="a")
        outbox.hold("s", "a")
        self.assertEqual(outbox.hold("s", "a")["state"], "editing")
        self.assertEqual(outbox.release("s", "a")["state"], "queued")
        self.assertEqual(outbox.release("s", "a")["state"], "queued")
        outbox.hold("s", "a")
        self.assertEqual(outbox.carry("s", "new"), 1)                       # a slim meanwhile takes it along
        self.assertEqual(outbox.find("new", "a")["state"], "editing")
        outbox.cancel("new", "a")
        self.assertEqual(outbox.claim("new"), [])
        outbox.add("s", "failed", client_id="f", state="failed", error="x")
        self.assertEqual(outbox.hold("s", "f")["state"], "failed")

    def test_an_undelivered_slim_notice_holds_nothing_up(self):
        import agent_slim
        notice = agent_slim.message("lead", 900_000, 400_000, "source")
        outbox.add("s", notice, client_id="old", state="failed", error="the session is busy")
        self.assertEqual(outbox.for_session("s"), [])
        self.assertEqual(outbox.carry("s", "copy"), 0)
        outbox.add("s", notice, client_id="waiting", state="queued")        # this one is still on its way
        outbox.add("s", "[sess slim] is what I typed", client_id="mine", state="failed", error="x")
        self.assertEqual([i["id"] for i in outbox.for_session("s")], ["waiting", "mine"])

    def test_blank_text_from_claudes_box_is_never_kept_or_shown(self):
        outbox.set_aside("s", " \n\n ")
        self.assertEqual(outbox.box_saved(), {})
        with outbox.actions.edit_json(outbox.BOX_SAVED, {}) as d:
            d["old"] = [{"text": "\n", "at": 1}]
            d["both"] = [{"text": "", "at": 2}, {"text": "my draft", "at": 3}]
        self.assertEqual(outbox.box_saved(), {"both": [{"text": "my draft", "at": 3}]})


if __name__ == "__main__":
    unittest.main()
