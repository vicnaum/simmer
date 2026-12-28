"""Further Claude accounts (for example a work login next to a personal one): B, C and so on.

Claude Code keeps a login in a config folder. The first account uses the usual one; each further one gets its own
folder, chosen by the user, and logs in there with `CLAUDE_CONFIG_DIR=<folder> claude auth login`. Simmer saves the
folder as `claude_profile_b` (or _c ...) in its settings.json, where claude_profiles reads it.

From the command line: accounts.py add c ~/.claude-c, accounts.py remove c, accounts.py status c. With --follow, a
folder with settings of its own follows the first account's from then on.

A new, empty folder is set up to share conversations with the first account: its projects, history, plans, tasks and
similar folders are links to the first account's. Then a session can continue on any of them. A folder that
already holds its own work is used as it is (its sessions show, but they can't move to another account); moving
existing work over is share_claude_work.py's job and is not done from the page.

A folder without settings of its own follows the first account's settings (actions.sync_settings). One that
already has its own keeps them; Simmer only turns Remote Control, push notifications and non-essential traffic off.

Claude deletes conversations older than cleanupPeriodDays when it starts, also through a link. So a folder is linked
only after its settings.json keeps them at least as long as the first account's."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import string
import subprocess
import sys
import tempfile
import time
import unicodedata

import actions
import claude_profiles
import plan_value
import security_program
import share_claude_work
import usage_ledger


def _settings_path():
    return claude_profiles.state_home() / "settings.json"


def _settings():
    try:
        settings = json.loads(_settings_path().read_text())
    except (OSError, ValueError):
        return {}
    return settings if isinstance(settings, dict) else {}


def _folder(account):
    value = _settings().get(claude_profiles.setting(account))
    return value if isinstance(value, str) and value else None


def _former():
    """letter -> folder of the accounts taken out of Simmer. A letter stays with its folder: the owner records of its
    sessions name only the letter, and would point to the wrong login."""
    former = _settings().get("claude_profiles_former")
    return former if isinstance(former, dict) else {}


def proposal(folder=None):
    """The letter and folder for one more account. A folder that was one before gets its letter back."""
    former = _former()
    if folder:
        home = str(Path(unicodedata.normalize("NFC", os.path.expanduser(folder))).resolve())
        if known := next((letter for letter, path in former.items() if path == home), None):
            return known
    letter = next((c for c in string.ascii_lowercase[1:] if not _folder(c) and c not in former), None)
    if not letter:
        raise ValueError("No letter is left for one more account.")
    return letter


_refused = {}        # account -> why Claude refused the last question, although the login is valid (a plan that ended)


def card(profile):
    """What the settings page shows of one account. Asks Claude about the login, so this takes a moment."""
    account = profile.id
    status = actions.login_status(profile)
    plan, price = plan_value.reported(status), plan_value.chosen_price(account)
    expires = usage_ledger.timestamp(status.get("loginExpiresAt"))
    out = {"account": account, "home": str(profile.home), "logged_in": bool(status.get("loggedIn")),
           "expired": bool(expires and expires < time.time()), "email": status.get("email"),
           "plan": {"name": plan[0], "price": plan[1]} if plan else None, "price": price,
           "security": {"member": security_program.member(profile), "detected": security_program.detected(profile)},
           "same_as": claude_profiles.same_login(profile) if account != "a" else None,
           "problem": (actions.account_unavailable(profile, status) if account != "a" or not status else None)
           or _refused.get(account),
           # Changes with every login, so the page sees when one that was started is done.
           "stamp": hashlib.sha256(repr((status.get("loggedIn"), status.get("loginExpiresAt"),
                                         claude_profiles.identity(profile))).encode()).hexdigest()[:16]}
    if account != "a":
        out.update(shared=claude_profiles.shares(profile), own_settings=not claude_profiles.mirrors_settings(account))
    return out


def overview():
    try:
        profiles = claude_profiles.configured()
    except ValueError as error:
        return {"accounts": [], "error": str(error), "next": None}
    with ThreadPoolExecutor(8) as pool:
        cards = list(pool.map(card, profiles))
    letter = proposal()
    return {"accounts": cards, "next": {"account": letter, "folder": f"~/.claude-{letter}"}}


def recheck(account):
    """Check again: first what an open session of the account held up, turning Remote Control off. Then a real question:
    a login stays valid when its plan has ended, and only an answer shows that."""
    problem = status(account, retry=True).get("problem") if account != "a" else None
    profile = claude_profiles.get(account)
    if not problem:
        try:
            read_usage(profile)
        except ValueError as error:
            problem = str(error)
    now = card(profile)
    return {**now, "problem": problem or now["problem"]}


def login_command(profile, claude):
    """`claude auth login` for this account, for the user's terminal. Claude can ask for a code there, so Simmer
    doesn't run it by itself: it never sees what is typed or printed."""
    env = profile.env(launching=False)
    names = ["CLAUDE_CONFIG_DIR", *(claude_profiles.AUTH_OVERRIDES if profile.id != "a" else ())]
    return ["/usr/bin/env", *(arg for name in names if name not in env for arg in ("-u", name)),
            *(f"{name}={env[name]}" for name in names if name in env), claude, "auth", "login"]


def read_usage(profile):
    """The account's present limits, from one very short question to the smallest model. Only when the user asks for
    it or right after a login: it uses a little of the limit itself."""
    if reason := actions.account_unavailable(profile):
        raise ValueError(reason)
    with tempfile.TemporaryDirectory() as folder:
        try:
            result = subprocess.run(["claude", "-p", "Answer only: ok", "--model", "claude-haiku-5-5",
                                     "--no-session-persistence", "--setting-sources", "", "--output-format",
                                     "stream-json", "--verbose"], cwd=folder, env=profile.env(), capture_output=True,
                                    text=True, timeout=90, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError(f"Claude didn't answer: {type(error).__name__}") from error
    now, windows, refused = time.time(), {}, None
    for line in result.stdout.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("type") == "result" and row.get("is_error"):
            refused = " ".join(str(row.get("result") or "").split())[:300]
        if isinstance(row, dict) and row.get("type") == "rate_limit_event":
            limits = usage_ledger.limits_of(row)
            # The event itself is about one limit; all of them are inside (seen with 2.1.356).
            limits = limits.get("unifiedWindows") or limits
            for _, window, _, _, used, resets in usage_ledger.meter_rows("claude", now, limits):
                windows[{"5-hour": "five_hour", "weekly": "seven_day"}[window]] = {
                    "used_percentage": round(used, 2), "resets_at": resets}
    # A used-up limit is an error too, but it comes with the usage and passes by itself.
    if refused and not windows:
        _refused[profile.id] = refused
        actions.DIALOGS.bump()
        raise ValueError(refused)
    _refused.pop(profile.id, None)
    if not windows:
        raise ValueError("Claude's answer had no usage in it.")
    name = f"usage-{profile.id}"
    status_folder = claude_profiles.state_home() / "status"
    status_folder.mkdir(parents=True, exist_ok=True)
    actions.atomic_json(status_folder / f"{name}.json", {
        "sid": name, "account": profile.id, "ts": now, "rate_limits": windows})
    actions.DIALOGS.bump()


def status(account="b", *, retry=False):
    """What the settings page shows. The login check runs Claude, so this takes a moment. With retry (Check again)
    it first tries again to turn Remote Control off, which an open session of the account can hold up."""
    folder = _folder(account)
    if not folder:
        return {"folder": None}
    try:
        profiles = claude_profiles.configured()
    except ValueError as error:
        return {"folder": folder, "error": str(error)}
    profile = next((p for p in profiles if p.id == account), None)
    if not profile:
        return {"folder": folder}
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
    return {"folder": folder, "home": str(profile.home), "shared": claude_profiles.shares(profile),
            "own_settings": not claude_profiles.mirrors_settings(account),
            "logged_in": profile.config.is_file() and _logged_in(profile), "problem": problem}


def _logged_in(profile):
    try:
        login = json.loads(profile.config.read_text()).get("oauthAccount")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(login, dict) and bool(login.get("accountUuid"))


_LINKED = (*share_claude_work.DIRECTORIES, share_claude_work.HISTORY)
# The user's own instructions and the server that searches the shared conversations: they go with the conversations.
_INSTRUCTIONS, _SERVERS = "CLAUDE.md", ("episodic-memory",)


def _fresh(home):
    """No work of its own yet: nothing a link would hide. A login alone can leave empty folders."""
    return not any((home / name).is_symlink() or (any((home / name).iterdir()) if (home / name).is_dir()
                   else (home / name).exists() and (home / name).stat().st_size) for name in _LINKED)


# What Claude (or Simmer) writes into a settings.json by itself, before the user chose anything there.
_NOT_CHOSEN = {"$schema", "theme", "remoteControlAtStartup", "agentPushNotifEnabled", "env"}


def _own_settings(home, account):
    """Whether the folder has settings the user made. They are kept as they are; any other folder follows the first
    account's. A settings.json alone proves nothing: Claude writes one at its first start."""
    settings = actions.read_claude_settings(home / "settings.json")
    if actions.read_claude_settings(actions.settings_mirror(account)).get("target") == str(home / "settings.json"):
        return False        # it followed the first account's before
    return bool(settings.keys() - _NOT_CHOSEN
                or settings.get("env", {}) not in ({}, {"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}))


def _share(a, b, account):
    """Link the shared folders of a new account to the first account's. Its settings come first: see above."""
    actions.protect_conversations(a, b, account)
    for name in share_claude_work.DIRECTORIES:
        (a / name).mkdir(parents=True, exist_ok=True)
    (a / share_claude_work.HISTORY).touch(exist_ok=True)
    for name in _LINKED:
        if (b / name).is_dir():
            (b / name).rmdir()          # empty, or this fails
        elif (b / name).exists():
            (b / name).unlink()         # an empty history
        (b / name).symlink_to(a / name)
    if (a / _INSTRUCTIONS).exists() and not os.path.lexists(b / _INSTRUCTIONS):
        (b / _INSTRUCTIONS).symlink_to(a / _INSTRUCTIONS)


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


def _shared_servers():
    try:
        servers = json.loads(claude_profiles.get("a").config.read_text()).get("mcpServers") or {}
        return {name: servers[name] for name in _SERVERS if name in servers}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def _remote_control_off(profile, servers=None):
    """A further account starts without Remote Control (claude_profiles refuses to launch it otherwise). Claude
    rewrites its config file while it runs, so only change it when no session of this account is open.
    Returns False when an open session held it up. servers: MCP servers to add if it doesn't have them."""
    path = profile.config
    try:
        config = json.loads(path.read_text())
    except FileNotFoundError:
        config = {}
    if not isinstance(config, dict):
        raise ValueError(f"{path} is not a Claude config file")
    wanted = {**config, "remoteControlAtStartup": False}
    if servers:
        wanted["mcpServers"] = {**servers, **(config.get("mcpServers") or {})}
    if wanted == config:
        return True
    if _open_sessions(profile):
        return False
    actions.atomic_json(path, wanted, indent=2)
    return True


def _forget_plan_value(account):
    """The measured plan value belongs to the login that was measured: a new folder starts over."""
    try:
        os.unlink(claude_profiles.state_home() / f"plan-value-{account}.json")
    except FileNotFoundError:
        pass


def choose(folder, account="b", *, follow=False):
    """Use this folder for the account, or stop using it (an empty folder name)."""
    if not claude_profiles.valid(account) or account == "a":
        raise ValueError("Choose a letter from b to z for the account.")
    name = claude_profiles.label(account)
    if not isinstance(folder, str) or any(c in folder for c in "\0\r\n"):
        raise ValueError(f"Choose a folder for {name}.")
    folder = folder.strip()
    path, setting = _settings_path(), claude_profiles.setting(account)
    previous = _folder(account)
    before = previous or _former().get(account)
    if not folder:
        with actions.edit_json(str(path), {}) as settings:
            settings.pop(setting, None)
            settings.pop(setting + "_mirror", None)
            if previous:
                settings["claude_profiles_former"] = {**(settings.get("claude_profiles_former") or {}), account: previous}
        plan_value.choose_price(account, None)
        _forget_plan_value(account)
        actions.write_hooks_settings()
        actions.DIALOGS.bump()
        return status(account)
    home = Path(unicodedata.normalize("NFC", os.path.expanduser(folder)))
    if not home.is_absolute():
        raise ValueError("Give the folder as a full path, for example ~/.claude-work.")
    a = claude_profiles.default_home().resolve()
    if home.exists() and not home.is_dir():
        raise ValueError(f"{home} is a file, not a folder.")
    home = home.resolve()
    for other in (a, *(p.home for p in claude_profiles.configured()[1:] if p.id != account)):
        if home == other or other in home.parents or home in other.parents:
            raise ValueError(f"{name} needs its own folder, apart from "
                             + ("Claude's usual one." if other == a else f"{other}, which another account uses."))
    if before and before != str(home):
        raise ValueError(f"{name} is the folder {before}. Its sessions would get the wrong account: add {home} as "
                         "another one.")
    created = not home.exists()
    own_settings = not created and not follow and _own_settings(home, account)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = _fresh(home)
    if fresh:
        _share(a, home, account)
    with actions.edit_json(str(path), {}) as settings:
        old_mirror = settings.get(setting + "_mirror")
        settings[setting] = str(home)
        settings[setting + "_mirror"] = not own_settings
        former = {k: v for k, v in (settings.pop("claude_profiles_former", None) or {}).items() if k != account}
        if former:
            settings["claude_profiles_former"] = former
    try:
        _remote_control_off(claude_profiles.get(account), _shared_servers() if fresh else None)
        actions.sync_settings()
    except (ValueError, OSError):
        with actions.edit_json(str(path), {}) as settings:
            if previous:
                settings[setting] = previous
                settings[setting + "_mirror"] = old_mirror if old_mirror is not None else True
            else:
                settings.pop(setting, None)
                settings.pop(setting + "_mirror", None)
        raise
    actions.write_hooks_settings()
    actions.DIALOGS.bump()
    return status(account)


def main(args):
    follow = "--follow" in args
    args = [a for a in args if a != "--follow"]
    if len(args) < 2 or args[0] not in ("add", "remove", "status") or len(args) != (3 if args[0] == "add" else 2):
        sys.exit("usage: accounts.py add <letter> <folder> [--follow] | remove <letter> | status <letter>")
    try:
        result = status(args[1]) if args[0] == "status" else choose(
            args[2] if args[0] == "add" else "", args[1], follow=follow)
    except (OSError, ValueError) as error:
        sys.exit(str(error))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
