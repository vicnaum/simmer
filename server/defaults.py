"""Settings a user can change (sess/settings.json). A new install starts careful: agents ask for permission."""
import json
import os

import actions

PATH = os.path.join(actions.SESS, "settings.json")
# keep_warm: "chosen" pings only sessions the user keeps warm, "auto" also those that seem to wait for something.
# new_session_agent: what a new session starts on, a Claude account's letter or "codex".
# quick_folder: where quick sessions live, for small things that belong to no project.
# start_codex: start Codex's background process at login, so its sessions are there.
NEW_INSTALL = {"new_session_permission": "default", "keep_warm": "chosen", "helpers": False, "start_codex": True,
               "setup_done": False, "new_session_agent": "a", "quick_folder": "~/Simmer"}
# Before settings.json existed every new Claude session skipped permission questions. Those installs keep that.
BEFORE_SETTINGS = {"new_session_permission": "bypassPermissions", "keep_warm": "auto", "helpers": False,
                   "start_codex": True, "setup_done": True}
KEEP_WARM = ("chosen", "auto")
PERMISSIONS = ("default", "acceptEdits", "plan", "bypassPermissions")


def _read(path):
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load(path=None):
    path = path or PATH
    saved = _read(path)
    if saved is None and not os.path.exists(path):
        state = _read(os.path.join(os.path.dirname(path), "state.json")) or {}
        saved = dict(BEFORE_SETTINGS if state.get("kept_seeded") else NEW_INSTALL)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        actions.atomic_json(path, saved, indent=1)
    settings = {**NEW_INSTALL, **(saved or {})}
    if settings["new_session_permission"] not in PERMISSIONS:
        settings["new_session_permission"] = NEW_INSTALL["new_session_permission"]
    for key in ("new_session_agent", "quick_folder"):
        if not isinstance(settings[key], str) or not settings[key]:
            settings[key] = NEW_INSTALL[key]
    return settings


def save(path=None, **changes):
    path = path or PATH
    load(path)
    with actions.edit_json(path, {}) as settings:
        settings.update(changes)
