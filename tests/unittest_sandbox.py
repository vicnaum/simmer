"""Import before application code in every test module, including direct unittest runs.

Application and skills modules cache file locations at import time. Use one fresh
home for this Python process and its children. Individual fixtures can narrow it.
The guard catches ordinary path mistakes. It cannot reliably check fd-only or dir_fd-relative opens.
"""
import atexit
import fcntl
import os
from pathlib import Path
import pwd
import shutil
import sys
import tempfile
from urllib.parse import unquote, urlsplit


class LiveHomeAccess(BaseException):
    """Raised before an operation can access a real user's files."""


REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
ORIGINAL_HOME = Path.home().resolve()
PROJECT = Path(__file__).resolve().parent.parent   # the repository: server/, tests/, ui/
TESTS = PROJECT / "tests"
SERVER = PROJECT / "server"
# Never let an inherited TMPDIR redirect even the first tempfile probe into live state.
_temp = tempfile.TemporaryDirectory(prefix="sess-tests-", dir="/tmp")
HOME = Path(_temp.name).resolve()
tempfile.tempdir = str(HOME)
sys.dont_write_bytecode = True

# Keep access to the installed skills *code* when replacing HOME. Never load a
# settings file or an installed skill from either live Claude configuration.
def _skills():
    explicit = os.environ.get("SESS_SKILLS_SCRIPTS")
    installed = shutil.which("sess")
    candidates = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    if installed:
        candidates.append(Path(installed).resolve().parent)
    # A checkout of the skills next to this one, as the README describes.
    candidates.append(PROJECT.parent / "vics-agent-skills/skills/sess/scripts")
    for folder in candidates:
        folder = folder.resolve()
        if not _private(folder) and (folder / "sess_api.py").is_file():
            return folder
    raise RuntimeError("Tests require the sess skills scripts outside live Claude or Codex homes")


def _private(path):
    return any(path.is_relative_to(home / name) for home in (REAL_HOME, ORIGINAL_HOME)
               for name in (".claude", ".claude.json", ".codex"))


SKILLS = _skills()
for name in list(os.environ):
    if name.startswith(("SESS_", "CLAUDE_", "ANTHROPIC_", "AGENT_CHAT_", "CODEX_")):
        del os.environ[name]
os.environ.update(
    HOME=str(HOME), TMPDIR=str(HOME), PYTHONDONTWRITEBYTECODE="1",
    SESS_DIR=str(HOME / "state"), SESS_CLAUDE_HOME=str(HOME / ".claude"),
    CODEX_HOME=str(HOME / ".codex"), AGENT_CHAT_HOME=str(HOME / "chat"),
    SESS_SKILLS_SCRIPTS=str(SKILLS),
)
for name in ("state", ".claude", ".codex", "chat"):
    (HOME / name).mkdir()

# Child processes inherit the temporary home. Keep the real CLIs off the
# default path as well (fixtures can prepend their own fake executable).
_bin = HOME / "bin"
_bin.mkdir()
for name in ("claude", "codex", "agent-chat", "episodic-memory"):
    stub = _bin / name
    stub.write_text("#!/bin/sh\nexit 1\n")
    stub.chmod(0o700)
os.environ["PATH"] = str(_bin) + os.pathsep + os.environ.get("PATH", os.defpath)

# Python audit events cover builtins.open, pathlib, os.open and SQLite.
# Check both lexical and resolved names so links cannot redirect into a real home.
_CODE = (PROJECT, SKILLS.parents[1] if SKILLS.parent.name == "sess" else SKILLS,
         Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve())
_EVENTS = {"open", "sqlite3.connect", "os.listdir", "os.scandir", "os.mkdir", "os.remove", "os.rmdir",
           "os.rename", "os.link", "os.symlink", "os.truncate", "os.chmod", "os.utime"}


def _targets(event, args):
    # Unlike open, these audit events include directory descriptors.
    if event in ("os.rename", "os.link"):
        return ((args[0], args[2]), (args[1], args[3]))
    if event == "os.symlink":
        return ((args[1], args[2]),)
    if event in ("os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.utime"):
        return ((args[0], args[-1]),)
    return ((args[0], -1),)


def _directory(fd):
    if sys.platform == "darwin":
        return os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0")[0])
    return os.readlink(f"/proc/self/fd/{fd}")


def _guard(event, args):
    if event not in _EVENTS:
        return
    for name, fd in _targets(event, args):
        if name is None or isinstance(name, int):
            continue
        raw = os.fsdecode(name)
        if fd is not None and fd >= 0 and not os.path.isabs(raw):
            raw = os.path.join(_directory(fd), raw)
        if event == "sqlite3.connect" and raw in ("", ":memory:"):
            continue
        if event == "sqlite3.connect" and raw.startswith("file:"):
            raw = unquote(urlsplit(raw).path)
        # Resolve before collapsing ".." since a preceding component can be a link.
        path = Path(raw)
        # Unlink removes the symlink itself, including during fixture cleanup.
        resolved = path.parent.resolve() / path.name if event == "os.remove" else path.resolve()
        for candidate in (Path(os.path.abspath(raw)), resolved):
            if candidate.is_relative_to(HOME):
                continue
            if not (candidate.is_relative_to(REAL_HOME) or candidate.is_relative_to(ORIGINAL_HOME)):
                continue
            read = event in ("os.listdir", "os.scandir") or (
                event == "open" and not args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
            if not read or _private(candidate) or not any(
                    candidate.is_relative_to(folder) for folder in _CODE):
                raise LiveHomeAccess(f"Tests must not access the real home: {event} {candidate}")


# The open audit event omits dir_fd. Keep relative names (including the
# ledger's spool writes) out of the source tree even when interpreted from cwd.
for folder in (TESTS, SERVER):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
atexit.register(os.chdir, os.getcwd())
os.chdir(HOME)
sys.addaudithook(_guard)
