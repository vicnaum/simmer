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

    def test_blank_text_from_claudes_box_is_never_kept_or_shown(self):
        outbox.set_aside("s", " \n\n ")
        self.assertEqual(outbox.box_saved(), {})
        with outbox.actions.edit_json(outbox.BOX_SAVED, {}) as d:
            d["old"] = [{"text": "\n", "at": 1}]
            d["both"] = [{"text": "", "at": 2}, {"text": "my draft", "at": 3}]
        self.assertEqual(outbox.box_saved(), {"both": [{"text": "my draft", "at": 3}]})


if __name__ == "__main__":
    unittest.main()
