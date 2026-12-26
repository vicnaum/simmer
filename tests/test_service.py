import unittest_sandbox  # noqa: F401 - isolate homes before importing Simmer's modules

import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import checkout
import service

SERVER = Path(__file__).resolve().parent.parent / "server"


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(service, "HOME", str(self.home)))

    def test_shell_path_comes_first_and_the_bundled_tools_last(self):
        path = service.tool_path(["/custom/bin", "/usr/bin"]).split(":")
        self.assertEqual(path[0], "/custom/bin")
        self.assertIn(str(self.home / ".local/bin"), path)
        self.assertEqual(path[-1], os.path.join(service.RESOURCES, "bin"))
        self.assertEqual(len(path), len(set(path)))

    def test_login_path_ignores_what_the_shell_prints(self):
        shell = self.home / "shell"
        shell.write_text("#!/bin/sh\necho Welcome\necho SESS_PATH=/opt/x:relative:/opt/y\necho bye\n")
        shell.chmod(0o755)
        with patch.dict(os.environ, {"SHELL": str(shell)}):
            self.assertEqual(service.login_path(), ["/opt/x", "/opt/y"])
        with patch.dict(os.environ, {"SHELL": "/nonexistent"}):
            self.assertEqual(service.login_path(), [])

    def test_a_checkout_install_is_found(self):
        agents = self.home / "Library/LaunchAgents"
        self.enterContext(patch.object(checkout, "AGENTS", str(agents)))
        self.assertEqual(checkout.installed(), set())
        self.assertIsNone(checkout.port())
        agents.mkdir(parents=True)
        (agents / "com.sess.web.plist").write_bytes(plistlib.dumps(
            {"Label": "com.sess.web", "ProgramArguments": ["python", "server.py", "--port", "8001"]}))
        (agents / "com.sess.usage.plist").write_text("broken")
        self.assertEqual(checkout.installed(), {"web"})
        self.assertEqual(checkout.port(), 8001)
        with open(checkout.plist("web"), "wb") as f:
            plistlib.dump({"Label": "com.simmer.checkout.web", "ProgramArguments": ["x", "--port", "8002"]}, f)
        self.assertEqual(checkout.port(), 8002)     # an older agent left in place doesn't count

    def test_the_service_starts_without_the_apps_packages(self):
        code = "import sys, service; print(sorted({'actions', 'pyte', 'orjson'} & set(sys.modules)))"
        out = subprocess.run([sys.executable, "-c", code], cwd=SERVER, capture_output=True, text=True, timeout=20)
        self.assertEqual(out.stdout.strip(), "[]", out.stderr)

    def test_codex_is_started_unless_switched_off(self):
        self.enterContext(patch.object(service, "SESS_DIR", str(self.home)))
        self.assertTrue(service.wants_codex())
        (self.home / "settings.json").write_text('{"start_codex": false}')
        self.assertFalse(service.wants_codex())


class KeepWarmTest(unittest.TestCase):
    def decision(self, settings, hold):
        scripts = os.environ.get("SESS_SKILLS_SCRIPTS") or str(Path("~/github/vics-agent-skills/skills/sess/scripts").expanduser())
        folder = self.enterContext(tempfile.TemporaryDirectory())
        Path(folder, "settings.json").write_text(settings)
        code = ("import sys, keep_warm, time; k = keep_warm.keepalive; k.main = lambda: print(k.decide(status='idle', age_min=50, "
                f"ctx=100000, stripped=False, pending={{'work'}}, idle_h=1, hold={hold})[0]); keep_warm.main()")
        result = subprocess.run([sys.executable, "-c", code], cwd=SERVER, capture_output=True, text=True, timeout=20,
                                env={**os.environ, "SESS_DIR": folder, "SESS_SKILLS_SCRIPTS": scripts, "AGENT_CHAT_HOME": folder})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_only_chosen_sessions_are_kept_warm_unless_automatic(self):
        self.assertEqual(self.decision("{}", None), "skip")
        self.assertEqual(self.decision("{}", "time.time() + 3600"), "ping")
        self.assertEqual(self.decision('{"keep_warm": "auto"}', None), "ping")


if __name__ == "__main__":
    unittest.main()
