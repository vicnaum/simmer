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
