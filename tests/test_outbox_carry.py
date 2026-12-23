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


if __name__ == "__main__":
    unittest.main()
