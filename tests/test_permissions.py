import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import actions
import defaults


class SessionPermissionTests(unittest.TestCase):
    def test_wakes_follow_setup_except_for_session_choice(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        path = root / "jobs/job/state.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(sessionId="sid", state="done",
                                        respawnFlags=["--model", "opus", "--permission-mode=auto"])))
        with (patch.object(actions, "SESS", str(root)), patch.object(actions, "CLAUDE_HOME", str(root)),
              patch.object(defaults, "PATH", str(root / "settings.json")),
              patch.object(actions.driver, "registry_record", return_value=None)):
            for mode in ("default", "bypassPermissions", "plan"):
                if mode == "bypassPermissions":
                    defaults.save(new_session_permission=mode)
                if mode == "plan":
                    actions.remember_permission("sid", mode)
                actions.prepare_permission("sid", "job")
                flags = json.loads(path.read_text())["respawnFlags"]
                self.assertEqual(actions.permission_flags(flags), (mode, ["--model", "opus"]))

    def test_delayed_new_choice_is_bound_to_matching_job(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        path = root / "jobs/job/state.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(sessionId="sid", state="done", respawnFlags=["--permission-mode=plan"])))
        with (patch.object(actions, "SESS", str(root)), patch.object(actions, "CLAUDE_HOME", str(root)),
              patch.object(defaults, "PATH", str(root / "settings.json")),
              patch.object(actions.driver, "registry_record", return_value=None)):
            defaults.save(new_session_permission="bypassPermissions")
            actions.remember_permission(actions.pending_permission_key(root, "job"), "plan")
            actions.reconcile_permissions(root, {"wrong": {"id": "job"}})
            self.assertEqual(actions.session_permission("wrong"), "bypassPermissions")
            actions.prepare_permission("sid", "job")
            self.assertEqual(actions.session_permission("sid"), "plan")
