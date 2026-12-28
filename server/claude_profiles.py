"""The Claude accounts of a single Simmer instance: the usual one, and any number of further ones.

An account is a letter and a config folder. "a" is Claude's usual folder; Simmer's settings.json names the others:
claude_profile_b, claude_profile_c and so on. Only this module knows how they are stored and named."""
from dataclasses import dataclass
import glob
import json
import os
from pathlib import Path
import re
import time
import unicodedata
import tempfile


AUTH_OVERRIDES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                  "ANTHROPIC_BASE_URL", "ANTHROPIC_PROFILE", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                  "CLAUDE_CODE_USE_FOUNDRY")


_previous = {}          # state folder -> every further account seen since the start, also those removed since
_SETTING = re.compile(r"claude_profile_([b-z])")


def valid(account):
    return isinstance(account, str) and re.fullmatch(r"[a-z]", account) is not None


def provider(account):
    """What the usage ledger and the meters call this account."""
    return "claude" if account == "a" else f"claude-{account}"


def account_of(provider):
    """The account behind a usage provider, None for Codex."""
    return "a" if provider == "claude" else provider[7:] if provider.startswith("claude-") else None


def label(account):
    return f"Claude {account.upper()}"


def setting(account):
    return f"claude_profile_{account}"


def default_home():
    return Path(os.environ.get("SESS_CLAUDE_HOME", "~/.claude")).expanduser().absolute()


def state_home():
    return Path(os.environ.get("SESS_DIR") or default_home() / "sess").expanduser().absolute()


@dataclass(frozen=True)
class Profile:
    id: str
    home: Path

    @property
    def uses_default_config(self):
        return self.id == "a" and self.home == Path.home() / ".claude"

    @property
    def config(self):
        if self.uses_default_config:
            return Path.home() / ".claude.json"
        legacy = self.home / ".config.json"
        return legacy if legacy.exists() else self.home / ".claude.json"

    def check_remote_control(self):
        if self.id == "a":
            return
        try:
            settings = json.loads(self.config.read_text())
            disabled = isinstance(settings, dict) and settings.get("remoteControlAtStartup") is False
        except (OSError, ValueError):
            disabled = False
        if not disabled:
            raise ValueError(f"{label(self.id)} requires Remote Control at startup to be off in its own Claude config.")

    def check_subscription(self):
        # A stale pre-migration copy may contain an old key that no longer matches A.
        try:
            settings = json.loads((self.home / "settings.json").read_text())
        except FileNotFoundError:
            return
        env = settings.get("env", {}) if isinstance(settings, dict) else None
        if (not isinstance(env, dict) or any(key in settings for key in
                ("apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh"))
                or any(key in AUTH_OVERRIDES or key.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_",
                        "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_PLUGIN_")) or key == "CLAUDE_CONFIG_DIR"
                       for key in env)):
            raise ValueError("Remove provider, credential or plugin directory overrides from "
                             f"{label(self.id)} settings.json before using the {self.id.upper()} subscription.")

    def env(self, *, launching=True):
        env = os.environ.copy()
        env.pop("CLAUDE_CONFIG_DIR", None)
        if not self.uses_default_config:
            env["CLAUDE_CONFIG_DIR"] = str(self.home)
        if self.id != "a":
            if launching:
                self.check_remote_control()
                self.check_subscription()
            # These credential and gateway overrides take precedence over Claude's profile login.
            env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
            for key in AUTH_OVERRIDES:
                env.pop(key, None)
        return env


_configured = {}


def _signature(path):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino
    except OSError:
        return None


def configured(*, home=None, state=None):
    """The accounts in use. Asked many times a second: checked again only when the settings or a folder it judges changed
    (a link made, removed or replaced inside a folder changes that folder)."""
    a_home, state = Path(home or default_home()), Path(state or state_home())
    key = str(a_home), str(state)
    known = _configured.get(key)
    if known and known[1] == [_signature(p) for p in known[0]] and time.monotonic() < known[2]:
        return known[3]
    judged = [state / "settings.json", a_home]
    before = [_signature(p) for p in judged]
    found = _read_configured(a_home, state)
    for profile in found[1:]:
        judged.append(profile.home)
        before.append(_signature(profile.home))
    _configured[key] = judged, before, time.monotonic() + 5, found      # 5 s: a folder further up may be replaced
    return found


def _read_configured(home, state):
    a = Profile("a", home)
    try:
        settings = json.loads((state / "settings.json").read_text())
    except FileNotFoundError:
        return (a,)
    if not isinstance(settings, dict):
        raise ValueError("Simmer's settings.json must be a JSON object")
    found = [a]
    for key in sorted(settings):
        match = _SETTING.fullmatch(key)
        if match and settings[key] is not None:
            found.append(Profile(match[1], _separate_home(key, settings[key], [p.home.resolve() for p in found])))
    _previous.setdefault(state, set()).update(found[1:])
    return tuple(found)


def _separate_home(key, value, others):
    """The folder of a further account, apart from those of the accounts before it (the first one's comes first)."""
    if not isinstance(value, str) or not value or any(c in value for c in "\0\r\n"):
        raise ValueError(f"{key} must be an absolute Claude config path")
    home = Path(unicodedata.normalize("NFC", os.path.expanduser(value)))
    if not home.is_absolute():
        raise ValueError(f"{key} must be an absolute Claude config path")
    home = home.absolute()
    root = home.resolve()
    if (home != root or any(root == other or root in other.parents or other in root.parents for other in others)
            or any((root / name).is_symlink() and (root / name).resolve() != (others[0] / name).resolve()
                   for name in ("projects", "history.jsonl"))
            or any((root / name).is_symlink() for name in
                   ("sessions", "jobs", "daemon", ".claude.json", ".config.json", "settings.json"))):
        raise ValueError(f"{label(key[-1])} must use a separate config directory with its own local state")
    return root


def mirrors_settings(account, state=None):
    """Whether this account's settings.json follows the first one's. Simmer turns it off for a folder that already
    had settings of its own when it was chosen: those are never replaced."""
    try:
        settings = json.loads((Path(state or state_home()) / "settings.json").read_text())
    except (OSError, ValueError):
        return True
    return not isinstance(settings, dict) or settings.get(setting(account) + "_mirror") is not False


def get(account="a"):
    if account == "a":
        return Profile("a", default_home())
    for profile in configured()[1:]:
        if profile.id == account:
            return profile
    raise ValueError("That Claude account is not set up in Simmer's settings.")


_records = {}


def records(profile):
    """The status files of running sessions. Every lookup of one session goes through all of them, so a file is parsed
    again only after it changed."""
    folder = str(profile.home / "sessions")
    try:
        with os.scandir(folder) as entries:
            paths = [e.path for e in entries if e.name.endswith(".json") and not e.name.startswith(".")]
    except OSError:
        paths = []
    old, new = _records.get(folder, {}), {}
    for path in paths:
        mark = _signature(path)
        if mark is None:
            continue
        known = old.get(path)
        if not known or known[0] != mark:
            try:
                with open(path) as f:
                    row = json.load(f)
            except (OSError, ValueError):
                continue
            known = mark, row
        new[path] = known
    _records[folder] = new
    for path, (_, row) in new.items():
        if isinstance(row, dict):
            yield path, dict(row)


def owns_path(profile, path):
    path = Path(path).absolute()
    root = profile.home / "projects"
    if not path.is_relative_to(root):
        return False
    if profile.id != "a" and not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"This {label(profile.id)} transcript resolves outside its own projects directory.")
    return True


def owns_job(profile, sid):
    for path in (profile.home / "jobs").glob("*/state.json"):
        try:
            row = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(row, dict) and row.get("sessionId") == sid:
            return True
    return False


def shares(profile):
    """Whether this account works in the first one's projects folder: the first one itself, or one that links to it."""
    return profile.id == "a" or (profile.home / "projects").is_symlink()


def separate(profiles):
    """The further accounts with a projects folder of their own."""
    return [p for p in profiles if not shares(p)]


def shared(profiles):
    """Whether several accounts work in the first one's projects folder: then only the owner record tells them apart."""
    return any(shares(p) for p in profiles[1:])


_saved = {}          # asked for every row of the list; each file is replaced as a whole when it changes


def owner_folder(account):
    """Where the owner records are: one file per session, holding the letter. A Simmer from before there could be more
    than two accounts can't list any session when it finds another letter than a or b, so those are kept apart. A record
    there counts before one in the first folder."""
    return "claude-accounts" if account in ("a", "b") else "claude-accounts-more"


def saved(sid, state=None):
    if not isinstance(sid, str) or not re.fullmatch(r"[a-f0-9-]{36}", sid):
        return None
    state = state or state_home()
    return _saved_in(os.path.join(state, owner_folder("c"), sid)) or _saved_in(os.path.join(state, owner_folder("a"), sid))


def _saved_in(path):
    mark = _signature(path)
    if mark is None:
        _saved.pop(path, None)
        return None
    known = _saved.get(path)
    if known and known[0] == mark:
        return known[1]
    try:
        with open(path) as f:
            account = f.read().strip()
    except FileNotFoundError:
        return None
    if not valid(account):
        raise ValueError("Invalid saved Claude account.")
    _saved[path] = mark, account
    return account


def account_at(moves, ts):
    account = moves[0]["account"]
    for move in moves:
        if ts < move["at"]:
            break
        account = move["target"]
    return account


_marked = {}


def _marked_snapshots(state):
    """session ID -> account, for the status files that Simmer's own status line marked as a further account's."""
    folder = os.path.join(state, "status")
    mark = _signature(folder)
    known = _marked.get(folder)
    if not known or known[0] != mark:
        names = os.listdir(folder) if mark else ()
        known = _marked[folder] = mark, {name[2:-5]: name[0] for name in names
                                         if re.fullmatch(r"[b-z]-[0-9a-fA-F-]{36}\.json", name)}
    return known[1]


def snapshot_account(key, snap, launches, state=None):
    if valid(snap.get("account")):
        return snap["account"]
    sid = snap.get("sid") or re.sub(r"^[b-z]-", "", str(key))
    moves = launches.get(sid, {}).get("account_history", [])
    if moves and type(snap.get("ts")) in (float, int):
        return account_at(moves, snap["ts"])
    try:
        account = saved(sid, state)
    except ValueError:
        return "a"
    # The user's own status line can save snapshots here too, without an account. Simmer's marked one beside it says
    # whose session it is.
    return account or _marked_snapshots(state or state_home()).get(sid, "a")


def transfer_file(sid):
    if not isinstance(sid, str) or not re.fullmatch(r"[a-f0-9-]{36}", sid):
        raise ValueError("Invalid Claude transfer ID.")
    return state_home() / "claude-transfers" / sid


def transferring(sid):
    return bool(isinstance(sid, str) and re.fullmatch(r"[a-f0-9-]{36}", sid) and transfer_file(sid).exists())


def remember(sid, account, *, commit=False):
    """One atomic file per SID, also written by agent-chat and the sess CLI."""
    if not isinstance(sid, str) or not re.fullmatch(r"[a-f0-9-]{36}", sid):
        return
    if not valid(account):
        raise ValueError("Invalid Claude account.")
    # Registry polls see the destination before it can show an ownership question.
    if not commit and transferring(sid):
        return
    if saved(sid) == account:
        return
    root = state_home() / owner_folder(account)
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False) as out:
        out.write(account)
    os.replace(out.name, root / sid)
    # One record per session. Until this is gone, the one in the second folder counts.
    (state_home() / owner_folder("c" if account in ("a", "b") else "a") / sid).unlink(missing_ok=True)


def inherit(source, child, path=None):
    remember(child, for_session(source, path).id)


def _holds(profile, sid):
    """Whether this account's own folder has the session: its transcript or its running process."""
    return isinstance(sid, str) and re.fullmatch(r"[a-f0-9-]{36}", sid) is not None and (
        any(owns_path(profile, path) for path in glob.glob(str(profile.home / "projects" / "*" / (sid + ".jsonl"))))
        or any(r.get("sessionId") == sid for _, r in records(profile)))


def for_session(sid, path=None):
    profiles = configured()
    stored = saved(sid)
    retired = _previous.get(state_home(), set()).difference(profiles)
    path_owner = next((profile for profile in (*profiles, *retired)
                       if path and owns_path(profile, path)), None)
    gone = path_owner.id if path_owner in retired else stored
    if gone and (path_owner in retired or gone not in {p.id for p in profiles}):
        raise ValueError(f"This session's {label(gone)} profile is no longer configured.")
    if shared(profiles) and path_owner not in separate(profiles) and not any(
            _holds(p, sid) for p in separate(profiles)):
        # A stale session JSON file is not evidence that the process is alive.
        import driver
        holder = driver.registry_record(sid)
        if holder:
            remember(sid, holder["account"])
            return get(holder["account"])
        return get(stored or "a")
    if (retired or len(profiles) > 1) and isinstance(sid, str) and re.fullmatch(r"[a-f0-9-]{36}", sid):
        matches = [p for p in (*profiles, *retired) if p == path_owner or _holds(p, sid)]
        if not matches:
            matches = [p for p in (*profiles, *retired) if owns_job(p, sid)]
        if len(matches) > 1:
            raise ValueError("More than one Claude account holds this session ID.")
        if matches and matches[0] in retired:
            raise ValueError(f"This session's {label(matches[0].id)} profile is no longer configured.")
        if matches:
            if stored and stored != matches[0].id:
                raise ValueError("Claude transcript and saved account disagree.")
            return matches[0]
    return get(stored) if stored else path_owner or profiles[0]


# Claude writes who a conversation belongs to into its transcript ("session-owner" rows; the last one naming
# the session counts). A background session of another login opens normally and asks "This session belongs to
# another account" only at the first prompt, so no screen check can see it coming (measured on 2.1.356).

def identity(profile):
    """Whose login this account's folder holds, None without one. Read from Claude's config: no process, no secret."""
    try:
        login = json.loads(profile.config.read_text())["oauthAccount"]
        return (login["accountUuid"], login.get("organizationUuid")) if login["accountUuid"] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def same_login(profile):
    """The letter of an earlier account that uses the same login. Two letters for one login would share its limits
    and count its usage twice."""
    own = identity(profile)
    return next((p.id for p in configured() if p.id < profile.id and identity(p) == own), None) if own else None


def login_owner(profile):
    """The owner Claude records for sessions of this profile's subscription login."""
    try:
        login = json.loads(profile.config.read_text()).get("oauthAccount") or {}
        owner = {"accountUuid": login["accountUuid"], "organizationUuid": login["organizationUuid"]}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        owner = {}
    if not owner or not all(isinstance(value, str) and value for value in owner.values()):
        raise ValueError(f"{label(profile.id)}'s login has no account details. Open {label(profile.id)} once, "
                         "then try again.")
    return {**owner, "via": "login"}


def _owner_row(line):
    if b'"session-owner"' not in line:
        return None
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) and row.get("type") == "session-owner" else None


def transcript_owner(path, sid):
    """The last owner row of this session, or None. A "restricted" row marks an organization that limits where
    its conversations may go: Claude offers no plain copy then, and neither does sess."""
    owner = None
    with open(path, "rb") as stream:
        for line in stream:
            row = _owner_row(line)
            if not row:
                continue
            if row.get("restricted"):
                raise ValueError("This session's organization restricts moving its conversations. "
                                 "Continue it on the account that started it.")
            if row.get("sessionId") == sid and row.get("accountUuid"):
                owner = row
    return owner


def same_owner(row, owner):
    return all(str(row.get(key) or "").lower() == owner[key].lower() for key in ("accountUuid", "organizationUuid"))


def needs_copy(path, sid, profile, owner):
    """Whether this login can go on only in a copy. Refused when its organization turned copies off: Claude's
    server flag tengu_calm_fern is then "no_copy" (true: Claude asks and offers a copy)."""
    row = transcript_owner(path, sid)
    if not row or same_owner(row, owner):
        return False
    config = json.loads(profile.config.read_text())
    if any((config.get(cache) or {}).get("tengu_calm_fern") == "no_copy"
           for cache in ("cachedFeatureFlags", "cachedGrowthBookFeatures")):
        raise ValueError(f"{label(profile.id)}'s organization doesn't allow copying a session from another "
                         "account. Continue it on the account that started it.")
    return True


def claim_copy(path, sid, owner):
    """Give a copy sess just made (and nobody opened) its new owner the way Claude's own "Copy to <account> and
    continue" does: one owner row on top, none of the source's. Every other row stays as it is."""
    path = Path(path)
    row = {"type": "session-owner", **owner, "sessionId": sid}
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=sid, suffix=".owner", mode="wb", delete=False) as out:
        try:
            out.write(json.dumps(row, separators=(",", ":")).encode() + b"\n")
            with path.open("rb") as stream:
                out.writelines(line for line in stream if not _owner_row(line))
            out.flush()
            os.chmod(out.name, path.stat().st_mode & 0o777)
            os.replace(out.name, path)
        except BaseException:
            os.unlink(out.name)
            raise
