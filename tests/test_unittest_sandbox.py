import unittest_sandbox as sandbox

import ast
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class SandboxTests(unittest.TestCase):
    def test_isolation_precedes_application_imports_even_for_single_file_runs(self):
        for path in sandbox.TESTS.glob("test*.py"):
            with self.subTest(path=path):
                tree = ast.parse(path.read_text())
                first = next(node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))
                             and getattr(node, "module", None) != "__future__")
                self.assertIsInstance(first, ast.Import)
                self.assertEqual(first.names[0].name, "unittest_sandbox")

    def test_inherited_paths_and_live_job_selectors_are_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory)
            for name in (".claude/sess", ".claude-second", ".codex", "chat"):
                (original / name).mkdir(parents=True)
            code = original / "code"
            code.mkdir()
            (code / "fixture.py").write_text("intact")
            env = dict(os.environ, HOME=directory, TMPDIR=directory,
                       SESS_DIR=str(original / ".claude/sess"), SESS_CLAUDE_HOME=str(original / ".claude-second"),
                       CLAUDE_CONFIG_DIR=str(original / ".claude-second"), CODEX_HOME=str(original / ".codex"),
                       AGENT_CHAT_HOME=str(original / "chat"), SESS_FIX7_TEST_JOB="live",
                       SESS_FIX11_TEST_JOB="live")
            child = subprocess.run([sys.executable, "-c", """
import test_server
import unittest_sandbox as sandbox
import os, sqlite3, tempfile
from pathlib import Path
import actions, claude_profiles, server, sess_branches

home = Path.home()
assert home == sandbox.HOME != sandbox.ORIGINAL_HOME
assert Path(tempfile.gettempdir()) == home
assert Path(actions.SESS) == server.STORE.dir == claude_profiles.state_home() == home / "state"
assert Path(server.CC) == sess_branches.CLAUDE_HOME == home / ".claude"
assert Path(os.environ["AGENT_CHAT_HOME"]) == home / "chat"
assert Path(os.environ["CODEX_HOME"]) == home / ".codex"
assert not {"CLAUDE_CONFIG_DIR", "SESS_FIX7_TEST_JOB", "SESS_FIX11_TEST_JOB"} & os.environ.keys()
sid = "12345678-1234-1234-1234-123456789012"
claude_profiles.remember(sid, "b")
assert (home / "state/claude-accounts" / sid).read_text() == "b"

old = sandbox.ORIGINAL_HOME
source = old / "code/fixture.py"
sandbox._CODE += (source.parent,)
assert source.read_text() == "intact"
link = home / "alias"
link.symlink_to(old / ".claude")
fd = os.open(source.parent, os.O_RDONLY)
for attempt in (lambda: os.remove(source.name, dir_fd=fd),
                lambda: os.rename(source.name, home / "moved", src_dir_fd=fd),
                lambda: os.chmod(source.name, 0o600, dir_fd=fd),
                lambda: source.unlink(),
                lambda: source.rename(home / "moved"),
                lambda: (home / "state").rename(source),
                lambda: source.write_text("bad"),
                lambda: (old / ".claude.json").read_bytes(),
                lambda: (old / ".claude-second/settings.json").write_text("bad"),
                lambda: os.open(link / "sess/file", os.O_CREAT | os.O_WRONLY),
                lambda: sqlite3.connect((old / ".claude/sess/db").as_uri(), uri=True),
                lambda: os.listdir(old / "chat")):
    try:
        attempt()
    except sandbox.LiveHomeAccess:
        continue
    raise AssertionError("real home access permitted")
os.close(fd)
print(home)
"""], cwd=sandbox.TESTS, env=env, capture_output=True, text=True)
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertFalse(Path(child.stdout.strip()).exists(), "leaked sandbox")
            self.assertEqual((code / "fixture.py").read_text(), "intact")
            self.assertEqual([p for p in original.rglob("*") if p.is_file()], [code / "fixture.py"])
