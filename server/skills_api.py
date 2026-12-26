"""Load only the public skills API and keep the web app available on failure."""
import importlib.util
import os
import shutil
from pathlib import Path

EXPECTED_VERSION = 1
_FUNCTIONS = ("live_sessions", "session_record", "scan_transcript", "prices", "load_holds", "agent_registry",
              "spawn_records", "keepalive_lines", "branch_heads", "stop_process", "strip_all", "chain_of",
              "collapse", "verify", "parse_ts")


def scripts():
    """The sess skill's scripts: named by the app or the user, else the installed `sess`, else a checkout of the
    skills next to this one."""
    configured = os.environ.get("SESS_SKILLS_SCRIPTS")
    if configured:
        return Path(configured).expanduser()
    executable = shutil.which("sess")
    installed = Path(executable).resolve().parent if executable else None
    if installed and (installed / "sess_api.py").is_file():
        return installed
    beside = Path(__file__).resolve().parents[2] / "vics-agent-skills/skills/sess/scripts"
    return beside if beside.is_dir() else Path("~/github/vics-agent-skills/skills/sess/scripts").expanduser()


def _load():
    path = scripts() / "sess_api.py"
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
