"""Load only the public skills API and keep the web app available on failure."""
import importlib.util
import os
import shutil
from pathlib import Path

EXPECTED_VERSION = 1
_FUNCTIONS = ("live_sessions", "session_record", "scan_transcript", "prices", "load_holds", "agent_registry",
              "spawn_records", "keepalive_lines", "branch_heads", "stop_process", "strip_all", "chain_of",
              "collapse", "verify", "parse_ts")


def _load():
    configured = os.environ.get("SESS_SKILLS_SCRIPTS")
    executable = shutil.which("sess")
    installed = Path(executable).resolve().with_name("sess_api.py") if executable else None
    if configured:
        path = Path(configured).expanduser() / "sess_api.py"
    elif installed and installed.is_file():
        path = installed
    else:
        path = Path("~/github/vics-agent-skills/skills/sess/scripts/sess_api.py").expanduser()
    spec = importlib.util.spec_from_file_location("sess_api", path)
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    version = getattr(api, "API_VERSION", None)
    if version != EXPECTED_VERSION:
        raise RuntimeError(f"expected skills API {EXPECTED_VERSION}, found {version}")
    missing = [name for name in _FUNCTIONS if not callable(getattr(api, name, None))]
    if not getattr(api, "STORE", None):
        missing.append("STORE")
    if missing:
        raise RuntimeError("skills API is missing " + ", ".join(missing))
    return api


try:
    API = _load()
    WARNING = None
except Exception as e:
    API = None
    WARNING = f"Simmer skills unavailable ({e}). Claude controls and saved preferences are unavailable."


def require():
    if API is None:
        raise RuntimeError(WARNING)
    return API
