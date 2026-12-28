"""Which Claude accounts are in Anthropic's security program (Cyber Verification Program).

Approval counts for one account only. In the others, Claude's safeguards can still flag legitimate security work and move
the session to a weaker model. Claude Code reports no status, but it lists the Mythos models only for an approved account
(seen on 28 Dec 2026 with one approved and two other logins). The user can correct that in the settings."""
import json
import os

import actions
import claude_profiles

_seen = {}       # config path -> (mtime, size, detected)


def _settings():
    return os.path.join(actions.SESS, "settings.json")


def detected(profile):
    path = str(profile.config)
    try:
        mark = os.stat(path)
        known = _seen.get(path)
        if known and known[:2] == (mark.st_mtime_ns, mark.st_size):
            return known[2]
        with open(path) as f:
            models = json.load(f).get("additionalModelCostsCache") or {}
        found = any(name.startswith("claude-mythos") for name in models)
    except (OSError, ValueError, AttributeError, TypeError):
        return False
    _seen[path] = (mark.st_mtime_ns, mark.st_size, found)
    return found


def chosen(account):
    """What the user set for this account, None to go by what Claude shows."""
    try:
        with open(_settings()) as f:
            value = json.load(f)["claude_security"][account]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return value if isinstance(value, bool) else None


def choose(profile, member):
    if not isinstance(member, bool):
        raise ValueError("member must be true or false")
    with actions.edit_json(_settings(), {}) as settings:
        values = {k: v for k, v in (settings.get("claude_security") or {}).items() if k != profile.id}
        if member != detected(profile):
            values[profile.id] = member
        settings.pop("claude_security", None)
        if values:
            settings["claude_security"] = values


def member(profile):
    value = chosen(profile.id)
    return detected(profile) if value is None else value


def better_account(account):
    """For a session flagged as "cyber" on an account outside the program: an account that is in it, else None."""
    try:
        profiles = claude_profiles.configured()
    except ValueError:
        return None
    if any(p.id == account and member(p) for p in profiles):
        return None
    return next((p.id for p in profiles if p.id != account and member(p)), None)
