import unittest_sandbox  # noqa: F401 - isolate homes before importing Simmer's modules

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import defaults
import server


class NewDefaults(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = os.path.realpath(folder.name)
        self.path = os.path.join(self.home, "settings.json")
        for target in (patch.object(defaults, "PATH", self.path), patch.object(server, "HOME", self.home),
                       patch.dict(os.environ, {"HOME": self.home}),
                       patch.object(server.claude_profiles, "configured",
                                    return_value=[SimpleNamespace(id="a"), SimpleNamespace(id="b")])):
            target.start()
            self.addCleanup(target.stop)

    def saved(self):
        settings = defaults.load()
        return settings["new_session_agent"], settings["quick_folder"]

    def test_a_new_install_starts_on_the_first_account(self):
        self.assertEqual(self.saved(), ("a", "~/Simmer"))

    def test_each_one_changes_alone_and_keeps_other_settings(self):
        defaults.save(new_session_permission="bypassPermissions")
        server.api_new_defaults({"agent": "b"})
        server.api_new_defaults({"folder": self.home + "/github/chores"})
        self.assertEqual(self.saved(), ("b", "~/github/chores"))
        server.api_new_defaults({"agent": "codex"})
        self.assertEqual(self.saved(), ("codex", "~/github/chores"))
        self.assertEqual(json.loads(Path(self.path).read_text())["new_session_permission"], "bypassPermissions")

    def test_what_could_not_start_a_session_is_refused(self):
        Path(self.home, "file").write_text("")
        for body in ({}, {"agent": "c"}, {"agent": None}, {"folder": ""}, {"folder": "~"}, {"folder": self.home},
                     {"folder": "/tmp"}, {"folder": "~/a\nb"}, {"folder": "~/file"}, {"folder": "~/../x"}, {"other": 1}):
            with self.subTest(body), self.assertRaises(ValueError):
                server.api_new_defaults(body)
        self.assertEqual(self.saved(), ("a", "~/Simmer"))

    def test_a_broken_saved_value_falls_back(self):
        Path(self.path).write_text(json.dumps({"new_session_agent": 3, "quick_folder": None}))
        self.assertEqual(self.saved(), ("a", "~/Simmer"))


if __name__ == "__main__":
    unittest.main()
