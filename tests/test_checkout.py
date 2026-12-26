import unittest_sandbox  # noqa: F401 - isolate homes before importing Simmer's modules

import os
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import actions
import checkout
import defaults


class CheckoutTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.agents = self.root / "LaunchAgents"
        self.running = set()
        self.refuse = None
        self.sent = []
        (self.root / "ui/dist").mkdir(parents=True)
        (self.root / "ui/dist/index.html").write_text("")
        (self.root / "skills").mkdir()
        (self.root / "skills/sess_api.py").write_text("")
        self.enterContext(patch.object(checkout, "AGENTS", str(self.agents)))
        self.enterContext(patch.object(checkout, "HERE", str(self.root / "server")))
        self.enterContext(patch.object(actions, "SESS", str(self.root / "sess")))
        self.enterContext(patch.object(defaults, "PATH", str(self.root / "sess/settings.json")))
        self.enterContext(patch.object(checkout, "launchctl", self.launchctl))
        self.enterContext(patch.object(checkout.shutil, "which", lambda name, **_: f"/tools/{name}"))
        self.enterContext(patch.dict(os.environ, {"SESS_SKILLS_SCRIPTS": str(self.root / "skills")}))

    def launchctl(self, command, *args):
        """A launchd that only remembers what is loaded."""
        code = 0
        if command == "print":
            code = 0 if args[0].split("/")[-1] in self.running else 113
        elif command == "bootout":
            self.sent.append((command, args[0].split("/")[-1]))
            self.running.discard(args[0].split("/")[-1])
        elif command == "bootstrap":
            label = plistlib.loads(Path(args[1]).read_bytes())["Label"]
            self.sent.append((command, label))
            code = 5 if label == self.refuse else 0
            if not code:
                self.running.add(label)
        return SimpleNamespace(returncode=code, stdout="", stderr="refused" if code else "")

    def files(self):
        return sorted(p.stem for p in self.agents.glob("*.plist")) if self.agents.exists() else []

    def test_install_twice_and_uninstall(self):
        for _ in range(2):
            self.assertEqual(checkout.install(8787), ["usage", "keep-warm", "codex", "web"])
            self.assertEqual(self.running, {checkout.PREFIX + job for job in checkout.OLD})
        checkout.uninstall()
        self.assertEqual((self.running, self.files()), (set(), []))
        checkout.uninstall()

    def test_agents_run_this_checkout_through_the_launcher(self):
        launcher = self.root / "Agent.app/Contents/MacOS/agent"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("")
        launcher.chmod(0o755)
        (launcher.parent.parent / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "org.example.agent"}))
        checkout.install(8787, str(launcher))
        web = plistlib.loads(Path(checkout.plist("web")).read_bytes())
        self.assertEqual(web["ProgramArguments"],
                         [str(launcher), sys.executable, str(self.root / "server/server.py"), "--port", "8787"])
        self.assertEqual(web["AssociatedBundleIdentifiers"], ["org.example.agent"])
        self.assertEqual(web["EnvironmentVariables"]["SESS_SKILLS_SCRIPTS"], str(self.root / "skills"))
        codex = plistlib.loads(Path(checkout.plist("codex")).read_bytes())
        self.assertEqual(codex["ProgramArguments"][0], "/tools/codex")       # itself, for its own permissions
        self.assertTrue(codex["AbandonProcessGroup"])

    def test_nothing_changes_next_to_another_install(self):
        for label in ("com.sess.web", "com.agent-chat.keepalive", checkout.APP_SERVICE):
            self.running = {label}
            with self.assertRaises(ValueError):
                checkout.install(8787)
            self.assertEqual((self.sent, self.files()), ([], []))

    def test_codex_only_when_wanted_and_not_already_an_agent(self):
        self.running = {"com.sess.codexd"}
        self.assertNotIn("codex", checkout.install(8787))
        self.running.discard("com.sess.codexd")
        self.assertIn("codex", checkout.install(8787))
        defaults.save(start_codex=False)
        self.assertNotIn("codex", checkout.install(8787))
        self.assertNotIn(checkout.PREFIX + "codex", self.files())

    def test_a_failed_install_leaves_nothing_behind(self):
        for job in ("usage", "web"):
            self.refuse = checkout.PREFIX + job
            with self.assertRaisesRegex(RuntimeError, "refused"):
                checkout.install(8787)
            self.assertEqual((self.running, self.files()), (set(), []))

    def test_an_unbuilt_interface_is_refused(self):
        (self.root / "ui/dist/index.html").unlink()
        with self.assertRaisesRegex(ValueError, "Build the interface"):
            checkout.install(8787)


if __name__ == "__main__":
    unittest.main()
