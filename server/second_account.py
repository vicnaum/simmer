"""An optional second Claude account (for example a work login next to a personal one), set up on the settings page.

Claude Code keeps a login in a config folder. The first account uses the usual one; the second gets its own folder,
chosen by the user, and logs in there with `CLAUDE_CONFIG_DIR=<folder> claude auth login`. Simmer saves the folder
as `claude_profile_b` in its settings.json, where claude_profiles reads it.

A new, empty folder is set up to share conversations with the first account: its projects, history, plans, tasks and
similar folders are links to the first account's. Then a session can continue on either account. A folder that
already holds its own work is used as it is (its sessions show, but they can't move to the other account); moving
existing work over is share_claude_work.py's job and is not done from the page.

A folder without settings of its own follows the first account's settings (actions.sync_b_settings). One that
already has its own keeps them; Simmer only turns Remote Control, push notifications and non-essential traffic off.

Claude deletes conversations older than cleanupPeriodDays when it starts, also through a link. So a folder is linked
only after its settings.json keeps them at least as long as the first account's."""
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


def status(*, retry=False):
    """What the settings page shows. The login check runs Claude, so this takes a moment. With retry (Check again)
    it first tries again to turn Remote Control off, which an open session of the account can hold up."""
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
    blocked = False
    if retry:
        try:
            blocked = not _remote_control_off(profile)
        except (OSError, ValueError) as error:
            return {"folder": folder, "error": str(error)}
    problem = actions.account_unavailable(profile)
    if blocked or (problem and "Remote Control" in problem and _open_sessions(profile)):
        problem = ("Remote Control at startup has to be off for this account, and Simmer can only change that while "
                   "none of its sessions is open. Close them, then Check again.")
    return {"folder": folder, "home": str(profile.home), "shared": claude_profiles.shared(profiles),
            "own_settings": not claude_profiles.mirrors_settings(),
            "logged_in": profile.config.is_file() and _logged_in(profile), "problem": problem}


def _logged_in(profile):
    try:
        login = json.loads(profile.config.read_text()).get("oauthAccount")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(login, dict) and bool(login.get("accountUuid"))


def _fresh(home):
    """No work of its own yet: nothing a link would hide."""
    return not any(os.path.lexists(home / name) for name in (*share_claude_work.DIRECTORIES, share_claude_work.HISTORY))


# What Claude (or Simmer) writes into a settings.json by itself, before the user chose anything there.
_NOT_CHOSEN = {"$schema", "theme", "remoteControlAtStartup", "agentPushNotifEnabled", "env"}


def _own_settings(home):
    """Whether the folder has settings the user made. They are kept as they are; any other folder follows the first
    account's. A settings.json alone proves nothing: Claude writes one at its first start."""
    settings = actions.read_claude_settings(home / "settings.json")
    if actions.read_claude_settings(claude_profiles.state_home() / "claude-settings-mirror.json").get(
            "target") == str(home / "settings.json"):
        return False        # it followed the first account's before
    return bool(settings.keys() - _NOT_CHOSEN
                or settings.get("env", {}) not in ({}, {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}))


def _share(a, b):
    """Link the shared folders of a new second account to the first account's. Its settings come first: see above."""
    actions.protect_conversations(a, b)
    for name in share_claude_work.DIRECTORIES:
        (a / name).mkdir(parents=True, exist_ok=True)
    (a / share_claude_work.HISTORY).touch(exist_ok=True)
    for name in (*share_claude_work.DIRECTORIES, share_claude_work.HISTORY):
        (b / name).symlink_to(a / name)


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError, TypeError, ValueError):
        return isinstance(pid, int) and pid > 0
    return True


def _open_sessions(profile):
    """Running Claude processes of this account (a record left by a process that ended doesn't count)."""
    return [row for _, row in claude_profiles.records(profile) if isinstance(row.get("pid"), int) and _alive(row["pid"])]


def _remote_control_off(profile):
    """The second account starts without Remote Control (claude_profiles refuses to launch it otherwise). Claude
    rewrites its config file while it runs, so only change it when no session of this account is open.
    Returns False when an open session held it up."""
    if _open_sessions(profile):
        return False
    path = profile.config
    try:
        config = json.loads(path.read_text())
    except FileNotFoundError:
        config = {}
    if not isinstance(config, dict):
        raise ValueError(f"{path} is not a Claude config file")
    if config.get("remoteControlAtStartup") is not False:
        actions.atomic_json(path, {**config, "remoteControlAtStartup": False}, indent=2)
    return True


def _forget_plan_value():
    """The measured plan value belongs to the login that was measured: a new folder starts over."""
    try:
        os.unlink(claude_profiles.state_home() / "plan-value-b.json")
    except FileNotFoundError:
        pass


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
            settings.pop("claude_profile_b_mirror", None)
        _forget_plan_value()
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
    own_settings = not created and _own_settings(home)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if created or _fresh(home):
        _share(a, home)
    with actions.edit_json(str(path), {}) as settings:
        old_mirror = settings.get("claude_profile_b_mirror")
        settings["claude_profile_b"] = str(home)
        settings["claude_profile_b_mirror"] = not own_settings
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
                settings["claude_profile_b_mirror"] = old_mirror if old_mirror is not None else True
            else:
                settings.pop("claude_profile_b", None)
                settings.pop("claude_profile_b_mirror", None)
        raise
    if previous != str(home):
        _forget_plan_value()
    actions.write_hooks_settings()
    actions.DIALOGS.bump()
    return status()
