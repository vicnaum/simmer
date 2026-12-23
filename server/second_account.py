"""An optional second Claude account (for example a work login next to a personal one), set up on the settings page.

Claude Code keeps a login in a config folder. The first account uses the usual one; the second gets its own folder,
chosen by the user, and logs in there with `CLAUDE_CONFIG_DIR=<folder> claude auth login`. Simmer saves the folder
as `claude_profile_b` in its settings.json, where claude_profiles reads it.

A new, empty folder is set up to share conversations with the first account: its projects, history, plans, tasks and
similar folders are links to the first account's. Then a session can continue on either account. A folder that
already holds its own work is used as it is (its sessions show, but they can't move to the other account); moving
existing work over is share_claude_work.py's job and is not done from the page."""
import json
import os
from pathlib import Path
import unicodedata

import actions
import claude_profiles
import share_claude_work


def _settings_path():
    return claude_profiles.state_home() / "settings.json"


def _folder():
    try:
        value = json.loads(_settings_path().read_text()).get("claude_profile_b")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and value else None


def status():
    """What the settings page shows. The login check runs Claude, so this takes a moment."""
    folder = _folder()
    if not folder:
        return {"folder": None}
    try:
        profiles = claude_profiles.configured()
    except ValueError as error:
        return {"folder": folder, "error": str(error)}
    if len(profiles) < 2:
        return {"folder": folder}
    profile = profiles[1]
    return {"folder": folder, "home": str(profile.home), "shared": claude_profiles.shared(profiles),
            "logged_in": profile.config.is_file() and _logged_in(profile),
            "problem": actions.account_unavailable(profile)}


def _logged_in(profile):
    try:
        login = json.loads(profile.config.read_text()).get("oauthAccount")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(login, dict) and bool(login.get("accountUuid"))


def _fresh(home):
    """No work of its own yet: nothing a link would hide."""
    return not any(os.path.lexists(home / name) for name in (*share_claude_work.DIRECTORIES, share_claude_work.HISTORY))


def _share(a, b):
    """Link the shared folders of a new second account to the first account's."""
    for name in share_claude_work.DIRECTORIES:
        (a / name).mkdir(parents=True, exist_ok=True)
    (a / share_claude_work.HISTORY).touch(exist_ok=True)
    for name in (*share_claude_work.DIRECTORIES, share_claude_work.HISTORY):
        (b / name).symlink_to(a / name)


def _remote_control_off(profile):
    """The second account starts without Remote Control (claude_profiles refuses to launch it otherwise). Claude
    rewrites its config file while it runs, so only change it when no session of this account is open."""
    if any(True for _ in claude_profiles.records(profile)):
        return
    path = profile.config
    try:
        config = json.loads(path.read_text())
    except FileNotFoundError:
        config = {}
    if not isinstance(config, dict):
        raise ValueError(f"{path} is not a Claude config file")
    if config.get("remoteControlAtStartup") is not False:
        actions.atomic_json(path, {**config, "remoteControlAtStartup": False}, indent=2)


def choose(folder):
    """Use this folder for the second account, or stop using one (an empty folder name)."""
    if not isinstance(folder, str) or any(c in folder for c in "\0\r\n"):
        raise ValueError("Choose a folder for the second Claude account.")
    folder = folder.strip()
    path = _settings_path()
    previous = _folder()
    if not folder:
        with actions.edit_json(str(path), {}) as settings:
            settings.pop("claude_profile_b", None)
        actions.write_hooks_settings()
        actions.DIALOGS.bump()
        return status()
    home = Path(unicodedata.normalize("NFC", os.path.expanduser(folder)))
    if not home.is_absolute():
        raise ValueError("Give the folder as a full path, for example ~/.claude-work.")
    a = claude_profiles.default_home().resolve()
    if home.exists() and not home.is_dir():
        raise ValueError(f"{home} is a file, not a folder.")
    home = home.resolve()
    if home == a or a in home.parents or home in a.parents:
        raise ValueError("The second account needs its own folder, apart from Claude's usual one.")
    created = not home.exists()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if created or _fresh(home):
        _share(a, home)
    with actions.edit_json(str(path), {}) as settings:
        settings["claude_profile_b"] = str(home)
    try:
        profiles = claude_profiles.configured()
        if len(profiles) < 2:
            raise ValueError("The second Claude account could not be set up.")
        _remote_control_off(profiles[1])
        actions.sync_b_settings()
    except (ValueError, OSError):
        with actions.edit_json(str(path), {}) as settings:
            if previous:
                settings["claude_profile_b"] = previous
            else:
                settings.pop("claude_profile_b", None)
        raise
    actions.write_hooks_settings()
    actions.DIALOGS.bump()
    return status()
