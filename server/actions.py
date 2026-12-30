"""Simmer actions: the hook channel (dialogs waiting for the user), background jobs, resume / stop, uploads."""
from pathlib import Path
import fcntl
import functools
import hashlib
import json
import math
import os
from pathlib import Path
import glob
import re
import secrets
import shlex
import stat
import subprocess
import sys
import threading
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from urllib.parse import urlsplit

import claude_profiles
import driver
import share_claude_work

CLAUDE_HOME = os.path.expanduser(os.environ.get("SESS_CLAUDE_HOME", "~/.claude"))
SESS = os.path.expanduser(os.environ.get("SESS_DIR") or os.path.join(CLAUDE_HOME, "sess"))
UPLOADS = os.path.join(SESS, "uploads")
LAUNCHED = os.path.join(SESS, "launched.json")     # sessions sess turned into bg jobs (with its hooks)
HOOKS_SETTINGS = os.path.join(SESS, "hooks-settings.json")
CLAUDE_SETTINGS = os.path.join(CLAUDE_HOME, "settings.json")
HERE = os.path.dirname(os.path.realpath(__file__))
IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}
UPLOAD_QUOTA = 512 * 1024 * 1024
UPLOAD_TTL = 7 * 86400
UPLOAD_LEASES = os.path.join(SESS, "retained-uploads.json")


def atomic_json(path, data, *, mode=None, indent=None):
    with tempfile.NamedTemporaryFile(mode="w", dir=os.path.dirname(path), delete=False) as f:
        try:
            if mode is not None:
                os.fchmod(f.fileno(), mode)
            json.dump(data, f, ensure_ascii=False, indent=indent)
            if indent:
                f.write("\n")
            f.close()
            os.replace(f.name, path)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)


@contextmanager
def edit_json(path, default):
    """Lock the transaction across HTTP threads and standalone processes such as namer.py."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path) as f:
                data = json.load(f)
        except (FileNotFoundError, ValueError):
            data = default
        before = json.dumps(data)
        yield data
        if json.dumps(data) != before:
            atomic_json(path, data)


def changing_over(step):
    """A step that stops, copies or starts a session: a restart of the server in the middle leaves it stopped. While any
    runs, a shared lock is held on a file; whoever wants to restart asks for it alone (.scratch/busy.py, the updater).
    The system drops it when this process ends, however that happens."""
    @functools.wraps(step)
    def run(*args, **kwargs):
        os.makedirs(SESS, exist_ok=True)
        with open(os.path.join(SESS, "changing-over.lock"), "a") as f:
            fcntl.flock(f, fcntl.LOCK_SH)
            return step(*args, **kwargs)
    return run


@contextmanager
def session_lock(sid, *, blocking=True):
    """Serialize lifecycle and delivery for a session, including across sess listeners."""
    if not isinstance(sid, str):
        raise ValueError("invalid session ID")
    key = hashlib.sha256(sid.encode()).hexdigest()
    root = os.path.join(SESS, "session-locks")
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, key), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
        else:
            yield True


def read_claude_settings(path):
    try:
        with open(path) as f:
            settings = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(settings, dict):
        raise ValueError("Claude settings must be a JSON object")
    return settings


# These keys can change the login or redirect writes into another profile.
_LOCAL_SETTINGS = {"apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh",
                   "extraKnownMarketplaces", "autoMemoryDirectory", "env"}


def _local_env(key):
    return key.startswith(("ANTHROPIC_", "AWS_", "GOOGLE_", "AZURE_", "CLAUDE_CODE_USE_")) or key in {
        "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR",
        "CLAUDE_CODE_PLUGIN_CACHE_DIR", "CLAUDE_CODE_PLUGIN_DIRS", "CLAUDE_CODE_PLUGIN_SEED_DIR",
        "CLAUDE_CODE_REMOTE_MEMORY_DIR", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "CLAUDE_JOB_DIR",
        "SESS_DIR", "SESS_CLAUDE_HOME", "HOME"}


def sync_skill_links(a, b):
    """Own only exact same-name links. Never traverse or modify the account sync store."""
    source, target = a.home / "skills", b.home / "skills"
    if target.is_symlink() or source.is_symlink():
        raise ValueError("Claude skills directories must be separate local directories")
    if not source.is_dir() and not target.exists():
        return
    target.mkdir(exist_ok=True)
    desired = {}
    if source.is_dir():
        for item in source.iterdir():
            if item.name.casefold() == "synced" or item.name.startswith(".") or not item.is_dir():
                continue
            if not item.resolve().is_relative_to((source / "synced").resolve()):
                desired[item.name] = item
    for item in target.iterdir():
        if item.name.casefold() == "synced" or item.name.startswith("."):
            continue
        if item.name not in desired and item.is_symlink() and Path(os.readlink(item)) == source / item.name:
            item.unlink()
    for name, item in desired.items():
        dest = target / name
        if not os.path.lexists(dest):
            dest.symlink_to(item)


def keep_conversations(settings, first):
    """These settings of a further account, changed so that it keeps the conversations at least as long as the first."""
    if share_claude_work.kept_days(settings) >= share_claude_work.kept_days(first):
        return settings
    return {**settings, "cleanupPeriodDays": share_claude_work.kept_days(first)}


def protect_conversations(first, home, account):
    """Before a folder is linked to the first account's conversations: its own settings must not delete them."""
    with session_lock("claude-user-settings:a"), session_lock("claude-user-settings:" + account):
        settings = read_claude_settings(home / "settings.json")
        safe = keep_conversations(settings, read_claude_settings(first / "settings.json"))
        if safe != settings:
            atomic_json(home / "settings.json", safe, indent=2)


def settings_mirror(account):
    """Which settings Simmer copied to this account. The name without a letter is from when there was only B."""
    return Path(SESS) / ("claude-settings-mirror" + ("" if account == "b" else "-" + account) + ".json")


def sync_settings(previous=None):
    """Bring every further account's settings up to date, at the start and when the first one's change. One account
    with a problem doesn't hold up the others."""
    done, problems = {}, []
    for profile in claude_profiles.configured()[1:]:
        try:
            done[profile.id] = _sync_account(profile, (previous or {}).get(profile.id))
        except (OSError, ValueError) as error:
            problems.append(f"{claude_profiles.label(profile.id)}: {error}")
    if problems:
        raise ValueError("; ".join(problems))
    return done or None


def _sync_account(b, previous):
    """Mirror A. Serialize with temporary /model edits."""
    a = claude_profiles.get("a")
    source, target = a.home / "settings.json", b.home / "settings.json"
    if not b.home.is_dir():
        return None
    ensure_hooks(b)
    if not claude_profiles.mirrors_settings(b.id):
        return guard_settings(target, source, b.id)
    with session_lock("claude-user-settings:a"), session_lock("claude-user-settings:" + b.id):
        raw = source.read_bytes() if source.exists() else b"{}"
        stamp = (target, hashlib.sha256(raw).digest())
        if previous == stamp and target.is_file():
            settings = read_claude_settings(target)
            env = settings.get("env", {})
            if (settings.get("remoteControlAtStartup") is False and settings.get("agentPushNotifEnabled") is False
                    and isinstance(env, dict) and env.get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC") == "1"
                    and keep_conversations(settings, json.loads(raw)) == settings):
                sync_skill_links(a, b)
                return stamp
        incoming = json.loads(raw)
        if not isinstance(incoming, dict):
            raise ValueError("Claude A settings must be a JSON object")
        if source.resolve() == target.resolve() or target.is_symlink() or b not in claude_profiles.configured():
            raise ValueError(f"{claude_profiles.label(b.id)} must have independent settings")
        local = read_claude_settings(target)
        # Remember only key names so that deletions in A propagate after a restart.
        index = settings_mirror(b.id)
        prior = read_claude_settings(index)
        old = prior.get("keys", []) if prior.get("target") == str(target) else []
        merged = {key: value for key, value in local.items() if key not in old}
        # On first migration B may be a literal copy of A, including A's routing overrides.
        for key in _LOCAL_SETTINGS - {"env"}:
            if key in incoming and incoming[key] == merged.get(key):
                merged.pop(key, None)
        mirrored = {key: value for key, value in incoming.items() if key not in _LOCAL_SETTINGS}
        merged.update(mirrored, remoteControlAtStartup=False, agentPushNotifEnabled=False)
        old_env = prior.get("env", []) if prior.get("target") == str(target) else []
        if not isinstance(incoming.get("env", {}), dict) or not isinstance(local.get("env", {}), dict):
            raise ValueError("Claude settings env must be an object")
        local_env = {k: v for k, v in local.get("env", {}).items() if k not in old_env
                     and not (_local_env(k) and incoming.get("env", {}).get(k) == v)}
        shared_env = {k: v for k, v in incoming.get("env", {}).items() if not _local_env(k)}
        merged["env"] = {**local_env, **shared_env, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
        merged = keep_conversations(merged, incoming)
        if merged != local:
            atomic_json(target, merged, indent=2)
        current = {"target": str(target), "keys": sorted(mirrored), "env": sorted(shared_env)}
        if current != prior:
            atomic_json(index, current)
        sync_skill_links(a, b)
        return stamp


def guard_settings(target, source, account):
    """A further account with settings of its own: keep them, and only make sure Remote Control, push notifications
    and Claude's non-essential traffic stay off for it, and that it doesn't delete conversations it shares."""
    with session_lock("claude-user-settings:" + account):
        local = read_claude_settings(target) if target.exists() else {}
        env = local.get("env", {})
        if not isinstance(env, dict):
            raise ValueError("Claude settings env must be an object")
        wanted = {**local, "remoteControlAtStartup": False, "agentPushNotifEnabled": False,
                  "env": {**env, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}}
        if share_claude_work.links_work(target.parent):
            wanted = keep_conversations(wanted, read_claude_settings(source))
        if wanted != local:
            atomic_json(target, wanted, indent=2)
    return (target, b"own settings")


def watch_settings(previous):
    said = None
    while True:
        time.sleep(3)
        try:
            previous = sync_settings(previous)
            said = None
        except (OSError, ValueError) as error:
            if str(error) != said:      # once per problem, not every 3 seconds
                said = str(error)
                print(f"Claude account settings sync failed: {error}", file=sys.stderr, flush=True)


def _restore_key(target, before, key):
    if key in before:
        target[key] = before[key]
    else:
        target.pop(key, None)


def restore_claude_defaults(path, before, command):
    """Re-read settings and restore only the fields affected by the local command."""
    latest = read_claude_settings(path)
    restored = dict(latest)
    for key in ("model", "effortLevel"):
        _restore_key(restored, before, key)
    if command[0] == "/effort":
        previous = before.get("modelSettings") or {}
        current = latest.get("modelSettings") or {}
        missing = object()
        changed = []
        for model in current.keys() | previous.keys():
            old = (previous.get(model) or {}).get("effortLevel", missing)
            new = (current.get(model) or {}).get("effortLevel", missing)
            if old != new and (new == command[1] or (command[1] == "auto" and new is missing)):
                changed.append(model)
        if len(changed) > 1:
            raise ValueError("multiple per-model effort defaults changed together")
        for model in changed:
            models = dict(current)
            values = dict(models.get(model) or {})
            _restore_key(values, previous.get(model) or {}, "effortLevel")
            if values or model in previous:
                models[model] = values
            else:
                models.pop(model, None)
            if models or "modelSettings" in before:
                restored["modelSettings"] = models
            else:
                restored.pop("modelSettings", None)
    if restored != latest:
        atomic_json(path, restored, mode=os.stat(path).st_mode & 0o777, indent=2)   # keep it human-formatted


# ---------- dialogs: Claude hooks waiting for an answer ----------

ELICITATION_LEASE = 25  # longer than a long poll plus the hook's tolerated outage
ELICITATION_LIMIT = 600
ELICITATION_FORMATS = {"email", "uri", "date", "date-time"}


def _elicitation_choices(spec, alternatives):
    if not isinstance(spec, dict) or set(spec) - {"type", "enum", "enumNames", alternatives}:
        raise ValueError("unsupported choices")
    if alternatives in spec:
        if "enum" in spec or "enumNames" in spec:
            raise ValueError("ambiguous choices")
        choices = spec[alternatives]
        if not isinstance(choices, list) or not all(isinstance(c, dict) and "const" in c
                and not (set(c) - {"const", "title", "description"}) for c in choices):
            raise ValueError("unsupported alternatives")
        out = [{"value": c["const"], "title": c.get("title", str(c["const"]))} for c in choices]
    else:
        values = spec.get("enum")
        labels = spec.get("enumNames", values)
        if not isinstance(values, list) or not isinstance(labels, list) or len(values) != len(labels):
            raise ValueError("invalid enum")
        out = [{"value": v, "title": label if "enumNames" in spec else str(v)} for v, label in zip(values, labels)]
    if not out or not all(isinstance(c["title"], str) for c in out):
        raise ValueError("invalid choice labels")
    for i, choice in enumerate(out):
        value = choice["value"]
        kind = spec.get("type", "choice")
        if not _elicitation_type(kind, value) or any(_same_choice(value, c["value"]) for c in out[:i]):
            raise ValueError("invalid or duplicate choice")
    return out


def _same_choice(a, b):
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def _elicitation_type(kind, value):
    if not isinstance(kind, str):
        return False
    number = type(value) is int or (type(value) is float and math.isfinite(value))
    return {"string": isinstance(value, str), "boolean": type(value) is bool, "number": number,
            "integer": number and value % 1 == 0, "choice": number or isinstance(value, (str, bool))}.get(kind, False)


def _elicitation_field(key, spec, required):
    if not isinstance(spec, dict):
        raise ValueError("unsupported property")
    kind = spec.get("type", "choice")
    field = {"key": key, "type": kind, "required": required,
             "title": spec.get("title") or key, "description": spec.get("description", "")}
    if not all(isinstance(field[k], str) for k in ("title", "description")):
        raise ValueError("invalid property label")
    constraints = {"string": ("format", "minLength", "maxLength"), "number": ("minimum", "maximum"),
                   "integer": ("minimum", "maximum"), "array": ("minItems", "maxItems", "uniqueItems"),
                   "boolean": (), "choice": ()}
    if not isinstance(kind, str) or kind not in constraints:
        raise ValueError("unsupported property type")
    options = {k: spec[k] for k in ("type", "enum", "enumNames", "oneOf") if k in spec}
    if kind == "array":
        field["choices"] = _elicitation_choices(spec.get("items"), "anyOf")
        options = {"type", "items"}
    elif "enum" in options or "oneOf" in options:
        field["choices"] = _elicitation_choices(options, "oneOf")
    elif kind == "choice":
        raise ValueError("unknown property type")
    limits = constraints[kind]
    if set(spec) - set(options) - set(limits) - {"title", "description", "default"}:
        raise ValueError("unsupported property constraint")
    for limit in limits:
        if limit not in spec:
            continue
        v = spec[limit]
        if limit == "format":
            valid = isinstance(v, str) and v in ELICITATION_FORMATS
        elif limit == "uniqueItems":
            valid = type(v) is bool
        elif limit in ("minimum", "maximum"):
            valid = _elicitation_type("number", v)
        else:
            valid = type(v) is int and v >= 0
        if not valid:
            raise ValueError("invalid property constraint")
        field[limit] = v
    if "default" in spec:
        field["default"] = spec["default"]
    return field


def elicitation_input(server_name, message, mode, schema, url):
    fields = None
    if mode in ("form", "openai/form") and isinstance(schema, dict) and schema.get("type") == "object":
        props, required = schema.get("properties"), schema.get("required", [])
        if (isinstance(props, dict) and isinstance(required, list) and all(isinstance(k, str) and k in props for k in required)
                and type(schema.get("additionalProperties", False)) is bool
                and not set(schema) - {"type", "properties", "required", "title", "description", "additionalProperties", "$schema"}):
            try:
                fields = [_elicitation_field(key, spec, key in required) for key, spec in props.items()]
            except ValueError:
                pass  # leave unrecognized assertions to the native client
    return dict(server=server_name, message=message, mode=mode, schema=schema, fields=fields, url=url)


def _elicitation_format(fmt, value):
    try:
        if fmt == "email":
            return bool(re.fullmatch(r"[^\s@]+@[^\s@]+", value))
        if fmt == "uri":
            u = urlsplit(value)
            return bool(u.scheme and (u.scheme not in ("http", "https") or u.netloc)
                        and not re.search(r"[\s\x00-\x1f\x7f]|%(?![\da-fA-F]{2})", value))
        if fmt == "date":
            return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) and date.fromisoformat(value))
        if fmt == "date-time":
            return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})", value)
                        and datetime.fromisoformat(value.upper().replace("Z", "+00:00")))
    except ValueError:
        return False
    return True


def _elicitation_value(field, value):
    kind = field["type"]
    choices = field.get("choices")
    offered = lambda v: any(_same_choice(v, c["value"]) for c in choices)
    if kind == "array":
        return (isinstance(value, list) and field.get("minItems", 0) <= len(value) <= field.get("maxItems", math.inf)
                and all(offered(v) and not any(_same_choice(v, earlier) for earlier in value[:i])
                        for i, v in enumerate(value)))
    if not _elicitation_type(kind, value) or (choices is not None and not offered(value)):
        return False
    if kind == "string":
        return (field.get("minLength", 0) <= len(value) <= field.get("maxLength", math.inf)
                and _elicitation_format(field.get("format"), value))
    if kind in ("number", "integer"):
        return field.get("minimum", -math.inf) <= value <= field.get("maximum", math.inf)
    return True


def elicitation_answer(inp, answer, *, claude=False):
    action = answer.get("action")
    if action in ("decline", "cancel"):
        if action == "cancel" and inp["mode"] == "url":
            raise ValueError("use Decline to dismiss this URL request")
        return {"action": action, "content": None}
    if action == "defer" and claude:
        return None
    if action == "accept" and inp["mode"] == "url" and not claude:
        return {"action": "accept", "content": None}
    if action != "accept" or inp["fields"] is None:
        raise ValueError("this elicitation cannot be accepted in Simmer")
    fields = {f["key"]: f for f in inp["fields"]}
    content = answer.get("content")
    if not isinstance(content, dict) or content.keys() - fields.keys():
        raise ValueError("submit only the requested form fields")
    for key, field in fields.items():
        if key in content:
            if not _elicitation_value(field, content[key]):
                raise ValueError(f"check the value for {field['title']}")
        elif field["required"]:
            raise ValueError(f"fill in {field['title']}")
    return {"action": "accept", "content": content}


def _elicitation_hook_alive(pid):
    if type(pid) is int and 0 < pid < 2**31:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass  # the polling lease still expires if the process identity is unknown
    return True

class Dialogs:
    def __init__(self):
        self.lock = threading.Lock()
        self.rev_lock = threading.Lock()
        self.items = {}          # id -> dict(id, sid, created, event, state, out, cond)
        self.events = {}         # sid -> list of recent hook events (Stop, Notification)
        self.rev = 0             # bumps on every change, so the page can refresh
        self.urgent = lambda: None      # a new question to the user: the page must not wait for its next regular list

    def bump(self):
        with self.rev_lock:
            self.rev += 1

    def add(self, ev, rid=None):
        if rid is None:
            rid = uuid.uuid4().hex
        elif not isinstance(rid, str) or len(rid) != 32 or uuid.UUID(hex=rid).hex != rid:
            raise ValueError("invalid hook request ID")
        with self.lock:
            if rid in self.items:
                if self.items[rid]["event"] != ev:
                    raise ValueError("hook request ID already in use")
                return rid
            item = dict(id=rid, sid=ev.get("session_id"), created=time.time(), event=ev,
                        state="pending", out=None, cond=threading.Event(), holder=None)
            if ev.get("hook_event_name") == "Elicitation":
                now = time.monotonic()
                item.update(lease=now + ELICITATION_LEASE, deadline=now + ELICITATION_LIMIT,
                            elicitation=elicitation_input(ev.get("mcp_server_name"), ev.get("message"),
                                ev.get("mode") or "form", ev.get("requested_schema"), ev.get("url")))
            else:
                # Claude only opens one native PermissionRequest dialog at a time.
                for d in self.items.values():
                    if d["sid"] == item["sid"] and "elicitation" not in d and d["state"] in ("pending", "submitted"):
                        self._close(d)
            self.items[rid] = item
            self.bump()
        self.urgent()
        return rid

    def _close(self, d):
        d.update(state="gone", out=None)
        d["cond"].set()
        self.bump()

    def close_elicitation(self, rid, sid):
        with self.lock:
            d = self.items.get(rid)
            if d and d["sid"] == sid and "elicitation" in d and d["state"] != "gone":
                self._close(d)

    def note(self, ev):
        with self.lock:
            sid = ev.get("session_id")
            eid = ev.get("elicitation_id")
            if ev.get("hook_event_name") == "ElicitationResult" and eid:
                for d in self.items.values():
                    if (d["sid"] == sid and "elicitation" in d and d["state"] != "gone"
                            and d["event"].get("elicitation_id") == eid
                            and d["elicitation"]["server"] == ev.get("mcp_server_name")):
                        self._close(d)
            lst = self.events.setdefault(sid, [])
            lst.append({"t": time.time(), "name": ev.get("hook_event_name"),
                        "type": ev.get("notification_type"), "message": ev.get("message"),
                        "last": (ev.get("last_assistant_message") or "")[:300]})
            del lst[:-20]
            self.bump()

    def _sweep_one(self, d):
        """a pending dialog is gone once the session stops waiting (answered in the terminal) or dies"""
        if d["state"] not in ("pending", "submitted"):
            return False
        if "elicitation" in d:
            # Claude runs this hook before it opens a native dialog, so status need not be waiting.
            if (time.monotonic() < min(d["lease"], d["deadline"])
                    and _elicitation_hook_alive(d["event"].get("hook_pid"))):
                return True
            self._close(d)
            return False
        try:
            rec = driver.registry_record(d["sid"])
        except driver.DriverError:
            rec = None
        age = time.time() - d["created"]
        if rec is None:
            d["state"] = "gone"
        elif d["holder"] and d["holder"] != (rec.get("pid"), rec.get("_proc_start")):
            d["state"] = "gone"
        elif rec.get("status") == "waiting":
            d["holder"] = (rec.get("pid"), rec.get("_proc_start"))
            return True
        elif d["holder"] or age > 15:
            d["state"] = "gone"
        if d["state"] == "gone":
            d["cond"].set()
            self.bump()
        return False

    def wait(self, rid, secs=8):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            with self.lock:
                d = self.items.get(rid)
                if not d:
                    return {"gone": True}
                waiting = self._sweep_one(d)
                if waiting and "elicitation" in d:
                    d["lease"] = time.monotonic() + ELICITATION_LEASE
                if waiting and d["state"] == "submitted":
                    return {"hookSpecificOutput": d["out"]}
                if d["state"] == "gone":
                    return {"gone": True}
                cond = d["cond"]
            cond.wait(1.0)
        return {}

    def answer(self, rid, a):
        """a = {action: allow|deny, message?, answers?{question: label}} -> hookSpecificOutput for the hook"""
        with self.lock:
            d = self.items.get(rid)
            if not d or d["state"] != "pending":
                raise ValueError("that dialog is no longer open")
            waiting = self._sweep_one(d)
            if d["state"] == "gone":
                raise ValueError("that dialog is no longer open")
            if not waiting:
                raise ValueError("the session is still opening that dialog, try again")
            ev = d["event"]
            if "elicitation" in d:
                out = elicitation_answer(d["elicitation"], a, claude=True)
                if out is None:
                    self._close(d)
                else:
                    if out["content"] is None:
                        del out["content"]
                    d.update(out={"hookEventName": "Elicitation", **out}, state="submitted")
                    d["cond"].set()
                    self.bump()
                return {"ok": True}
            tool, inp = ev.get("tool_name"), dict(ev.get("tool_input") or {})
            action = a.get("action")
            if action == "allow":
                dec = {"behavior": "allow"}
                if tool == "AskUserQuestion":
                    answers = a.get("answers") or {}
                    qs = [q.get("question") for q in inp.get("questions") or []]
                    if not all(isinstance(answers.get(q), str) and answers.get(q).strip() for q in qs):
                        raise ValueError("answer every question")
                    inp["answers"] = {q: answers[q] for q in qs}
                    dec["updatedInput"] = inp
                elif tool == "ExitPlanMode":
                    dec["updatedInput"] = inp
            elif action == "deny":
                dec = {"behavior": "deny", "message": (a.get("message") or "The user declined this in Simmer.")[:4000]}
            else:
                raise ValueError("action must be allow or deny")
            d["out"] = {"hookEventName": "PermissionRequest", "decision": dec}
            d["state"] = "submitted"
            d["cond"].set()
            self.bump()
            return {"ok": True, "submitted": True, "confirmed": False}

    def pending(self):
        with self.lock:
            for d in list(self.items.values()):
                if ((d["state"] == "pending" and time.time() - d["created"] > 2)
                        or (d["state"] == "submitted" and "elicitation" in d)):
                    self._sweep_one(d)
            now = time.time()
            for rid in [k for k, d in self.items.items() if d["state"] != "pending" and now - d["created"] > 3600]:
                del self.items[rid]
            return [dict(id=d["id"], sid=d["sid"], created=d["created"],
                         tool="elicitation" if "elicitation" in d else d["event"].get("tool_name"),
                         input=d["elicitation"] if "elicitation" in d else d["event"].get("tool_input"),
                         mode=d["event"].get("permission_mode"))
                    for d in self.items.values() if d["state"] == "pending"]


DIALOGS = Dialogs()


# ---------- background jobs ----------

_jobs = {}


def jobs(fresh=False, *, profile=None):
    """Read each daemon independently. A failed poll preserves its last inventory."""
    result, unclear = {}, set()
    for account in (profile,) if profile else claude_profiles.configured():
        cache = _jobs.setdefault(account, {"at": 0, "by_sid": {}})
        if fresh or time.time() - cache["at"] > 10:
            try:
                ret = subprocess.run(["claude", "agents", "--json", "--all"], capture_output=True, text=True,
                                     timeout=20, check=True, env=account.env(launching=False))
                recs = json.loads(ret.stdout)
                if not isinstance(recs, list) or not all(isinstance(r, dict) for r in recs):
                    raise ValueError("expected an array of job records")
            except (OSError, ValueError, subprocess.SubprocessError) as e:
                if fresh:
                    raise RuntimeError(f"couldn't look up Claude {account.id.upper()} background jobs: {e}") from e
                cache["at"] = time.time()
            else:
                # Finished turns and stale jobs both remain in --all. Only trust a live holder.
                for row in recs:
                    if row.get("kind") == "background" and row.get("pid") and row.get("sessionId"):
                        holder = driver.registry_record(row["sessionId"])
                        if holder and holder.get("account") == account.id and holder.get("jobId") == row.get("id"):
                            claude_profiles.remember(row["sessionId"], account.id)
                cache.update(at=time.time(), by_sid={r["sessionId"]: {**r, "account": account.id} for r in recs
                                                    if r.get("kind") == "background" and r.get("sessionId")})
                reconcile_permissions(account.home, cache["by_sid"])
        for sid, row in cache["by_sid"].items():
            if sid in unclear:
                continue
            if sid in result:
                # A same-ID transfer leaves a stopped job in both daemons. Only
                # shared transcripts with a known owner can resolve that collision.
                owner = claude_profiles.saved(sid)
                if not owner or not claude_profiles.shared(claude_profiles.configured()):
                    # Leave out only this session (it can't be routed safely), not every session's list.
                    print(f"jobs: several Claude accounts list {sid[:8]} and its owner is unknown: left out", flush=True)
                    unclear.add(sid)
                    result.pop(sid, None)
                    continue
                if owner != row["account"]:
                    continue
            result[sid] = row
    return result


def launched():
    try:
        with open(LAUNCHED) as stream:
            data = json.load(stream)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember_launch(sid, job, cwd, *, distiller=False, profile=None):
    claude_profiles.remember(sid, (profile or claude_profiles.get()).id)
    with edit_json(LAUNCHED, {}) as d:
        previous = d.get(sid, {}).get("account_history", [])
        d[sid] = {"job": job, "at": time.time(), "cwd": cwd, "folder": workspace_identity(cwd),
                  "account": (profile or claude_profiles.get()).id}
        if previous:
            d[sid]["account_history"] = previous
        if distiller:
            d[sid]["distiller"] = True


def remember_distiller(sid, cwd, source):
    """A distiller copy sess made before it runs (Recover): hidden from the session list from the start."""
    profile = claude_profiles.for_session(source)
    claude_profiles.remember(sid, profile.id)
    with edit_json(LAUNCHED, {}) as d:
        d[sid] = {"job": None, "at": time.time(), "cwd": os.path.realpath(cwd), "folder": workspace_identity(cwd),
                  "account": profile.id, "distiller": True}


def remember_resume_quote(sid, quote, now):
    with edit_json(os.path.join(SESS, "resume-quotes.json"), {}) as quotes:
        for stale in [key for key, entry in quotes.items() if entry.get("expires", 0) <= now]:
            quotes.pop(stale)
        quotes[sid] = quote


def take_resume_quote(sid):
    path = os.path.join(SESS, "resume-quotes.json")
    if os.path.isfile(path):
        with edit_json(path, {}) as quotes:
            return quotes.pop(sid, None)


def install_hooks():
    """Copy the hooks to a place that outlives app updates and moves: sessions keep their command until they end, and
    some jobs save it. `run` finds Python: a Mac without developer tools has no working python3, so it uses the one
    Simmer runs on."""
    folder = os.path.join(SESS, "hooks")
    os.makedirs(folder, exist_ok=True)
    files = {name: Path(HERE, "hooks", name).read_text() for name in ("sess_hook.py", "status_line.py")}
    files["claude_profiles.py"] = Path(HERE, "claude_profiles.py").read_text()
    files["run"] = f"""# Written by Simmer at every start: run <hook> [arguments]
for python in {shlex.quote(sys.executable)} /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  [ -x "$python" ] && hook=$1 && shift && exec "$python" -B "$(dirname "$0")/$hook" "$@"
done
"""
    for name, text in files.items():
        path = os.path.join(folder, name)
        try:
            if Path(path).read_text() == text:
                continue
        except (OSError, ValueError):
            pass
        Path(path + ".new").write_text(text)
        os.replace(path + ".new", path)


def hook_command(name, *args):
    command = shlex.join(["/bin/sh", os.path.join(SESS, "hooks", "run"), name, *args])
    # Claude runs hooks in its own environment, which doesn't know about Simmer's state folder (a second
    # account's sessions also have their own Claude folder), so always say where it is.
    return f"SESS_DIR={shlex.quote(SESS)} {command}"


def write_hooks_settings():
    from hooks.sess_hook import ASK_RULE
    install_hooks()
    # Agent-chat can start Codex independently of the running server.
    atomic_json(os.path.join(SESS, "hooks", "card-rule.json"), ASK_RULE)
    hook = hook_command
    cmd = hook("sess_hook.py")
    settings = {"statusLine": {"type": "command", "command": hook("status_line.py")}, "hooks": {
        "PermissionRequest": [{"matcher": "*", "hooks": [{"type": "command", "command": cmd, "timeout": 3600}]}],
        "Elicitation": [{"matcher": "*", "hooks": [{"type": "command", "command": cmd, "timeout": ELICITATION_LIMIT}]}],
        "ElicitationResult": [{"matcher": "*", "hooks": [{"type": "command", "command": cmd, "timeout": 5}]}],
        "Notification": [{"hooks": [{"type": "command", "command": cmd, "timeout": 5}]}],
        "Stop": [{"hooks": [{"type": "command", "command": cmd, "timeout": 5}]}],
        "SessionStart": [{"hooks": [{"type": "command", "command": cmd, "timeout": 5}]}],
    }}
    for event, entry in chat_hooks().items():
        settings["hooks"].setdefault(event, []).append(entry)
    import mod_bridge

    # Every session Simmer starts loads this file, also when Claude's own service restarts it with the options it
    # saved (after a Claude update). --plugin-dir doesn't survive that; this setting does, so the mod stays.
    if os.path.isfile(os.path.join(mod_bridge.HERE, "mod", "hooks", "register.ts")):
        settings["env"] = {"CLAUDE_CODE_PLUGIN_DIRS": mod_bridge.MOD}
    os.makedirs(SESS, exist_ok=True)
    atomic_json(HOOKS_SETTINGS, settings, indent=1)
    for profile in claude_profiles.configured()[1:]:
        # A further account's sessions: the same hooks, and a status line that marks its snapshots as that account's.
        atomic_json(hooks_settings(profile), {
            **settings, "statusLine": {"type": "command", "command": hook("status_line.py", profile.id)},
        }, indent=1)


def chat_hooks():
    """agent-chat's delivery hooks for sessions sess starts, when the user allowed helpers on the setup page.
    Their own settings.json may already have them: twice would deliver every message twice."""
    try:
        with open(os.path.join(SESS, "settings.json")) as f:
            allowed = json.load(f).get("helpers")
    except (OSError, ValueError, AttributeError):
        allowed = False
    try:
        with open(os.path.join(CLAUDE_HOME, "settings.json")) as f:
            own = "agent-chat hook" in json.dumps(json.load(f).get("hooks"))
    except (OSError, ValueError, AttributeError):
        own = False
    tool = os.path.join(CLAUDE_HOME, "agent-chat", "agent-chat")
    if not allowed or own or not os.path.exists(tool):
        return {}
    matchers = {"SessionStart": "startup|resume", "UserPromptSubmit": None, "PostToolUse": "*", "Stop": None,
                "PermissionRequest": None}
    return {event: {**({"matcher": matcher} if matcher else {}),
                    "hooks": [{"type": "command", "command": f"{shlex.quote(tool)} hook {event}", "timeout": 10}]}
            for event, matcher in matchers.items()}

def hooks_settings(profile=None):
    if profile and profile.id != "a":
        return os.path.join(SESS, f"hooks-settings-{profile.id}.json")
    return HOOKS_SETTINGS


def with_session_hooks(flags, profile):
    """Install hooks on the saved job. Adding arguments to --resume can create a copy."""
    ensure_hooks(profile)
    path = hooks_settings(profile)
    options = flags[:flags.index("--")] if "--" in flags else flags
    positions = [i for i, arg in enumerate(options) if arg.split("=", 1)[0] == "--settings"]
    if not positions:
        return ["--settings", path, *flags]
    i = positions[0]
    end = i + (2 if options[i] == "--settings" else 1)
    if end > len(options):
        raise ValueError("Missing Claude settings")
    value = options[i].partition("=")[2] if end == i + 1 else options[i + 1]
    if len(positions) == 1 and value == path:
        return flags
    if not value.lstrip().startswith("{"):
        raise ValueError(f"Simmer cannot safely replace the custom settings file {value}.")
    if len(positions) != 1:
        raise ValueError("Simmer cannot safely combine multiple --settings options.")
    settings = json.loads(value)
    ours = json.loads(Path(path).read_text())
    if settings.get("disableAllHooks") or not isinstance(settings.setdefault("hooks", {}), dict):
        raise ValueError("This job disables Simmer’s features.")
    for event, groups in ours["hooks"].items():
        existing = settings["hooks"].setdefault(event, [])
        if not isinstance(existing, list):
            raise ValueError("Invalid saved Claude settings")
        existing.extend(group for group in groups if group not in existing)
    settings.setdefault("statusLine", ours["statusLine"])
    return [*flags[:i], "--settings", json.dumps(settings, separators=(",", ":")), *flags[end:]]


def ensure_hooks(profile):
    if profile and profile.id != "a" and not os.path.isfile(hooks_settings(profile)):
        write_hooks_settings()
        if not os.path.isfile(hooks_settings(profile)):
            raise ValueError(f"{claude_profiles.label(profile.id)} settings are unavailable. Check the account configuration.")


def pending_permission_key(home, job):
    return f"pending:{Path(home).resolve()}:{job}"


def reconcile_permissions(home, rows):
    """Late New launches must match both the daemon inventory and its on-disk job."""
    path = os.path.join(SESS, "claude-permissions.json")
    if not os.path.exists(path):
        return
    with open(path) as stream:
        pending = {key for key in json.load(stream) if key.startswith("pending:")}
    if not pending:
        return
    for sid, row in rows.items():
        job = row.get("id")
        key = pending_permission_key(home, job)
        if key not in pending or not isinstance(job, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", job):
            continue
        state = Path(home) / "jobs" / job / "state.json"
        if state.resolve() != Path(home).resolve() / "jobs" / job / "state.json":
            continue
        try:
            saved = json.loads(state.read_text())
            if saved.get("sessionId") != sid or saved.get("id", job) != job:
                continue
            mode = permission_flags(saved.get("respawnFlags"))[0]
        except (OSError, ValueError):
            continue
        with edit_json(path, {}) as choices:
            if key in choices and choices[key] == mode:
                choices.setdefault(sid, choices.pop(key))


def session_permission(sid):
    """Only explicit session choices survive a wake. Transcript modes can come from an old lead."""
    try:
        with open(os.path.join(SESS, "claude-permissions.json")) as stream:
            mode = json.load(stream).get(sid)
    except FileNotFoundError:
        mode = None
    if mode is not None:
        if mode not in RESTART_MODES:
            raise ValueError("Invalid saved Claude permission mode")
        return mode
    import defaults
    return defaults.load()["new_session_permission"]


def remember_permission(sid, mode):
    if mode in RESTART_MODES:
        with edit_json(os.path.join(SESS, "claude-permissions.json"), {}) as choices:
            choices[sid] = mode


def prepare_permission(sid, job, profile=None, *, convert=False):
    """Only rewrite the stopped job. Extra CLI options on a bare resume can create another SID."""
    path, saved = restart_state(profile, job, sid)
    if saved.get("state") in ("starting", "working", "queued") or driver.registry_record(sid):
        raise ValueError("Claude is starting or running")
    reconcile_permissions(profile.home, {sid: {"id": job}})
    flags = saved["respawnFlags"]
    updated = permission_flags(flags, session_permission(sid))[1]
    if convert:
        updated = with_session_hooks(updated, profile)
    if flags != updated:
        if restart_state(profile, job, sid)[1] != saved:
            raise ValueError("Claude job changed before wake")
        atomic_json(path, {**saved, "respawnFlags": updated})


@functools.lru_cache(maxsize=1024)
def _job_hooks(home, job, pid):
    saved = json.loads((Path(home) / "jobs" / job / "state.json").read_text())
    flags = saved["respawnFlags"]
    named = [b for a, b in zip(flags, flags[1:]) if a == "--settings"] + [
        a.partition("=")[2] for a in flags if a.startswith("--settings=")]
    ours = os.path.join(SESS, "hooks") + os.sep     # agent-chat writes the settings into the command itself for B and beyond
    return any(ours in json.dumps(json.loads(x).get("hooks", {}).get("PermissionRequest")) if x.lstrip().startswith("{")
               else os.path.dirname(x) == SESS and os.path.basename(x).startswith("hooks-settings") for x in named)


def job_hooks(account, job, pid):
    """Was this running job started with our hooks? Claude records its options, whoever started it. None: not known."""
    if not job or not re.fullmatch(r"[a-zA-Z0-9_-]+", job):
        return None
    try:
        return _job_hooks(str(claude_profiles.get(account or "a").home), job, pid)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _launch_flags(perm_mode, name, model, *, profile=None):
    import mod_bridge

    ensure_hooks(profile)
    flags = ["--settings", hooks_settings(profile), *mod_bridge.flags()]
    if perm_mode == "bypassPermissions":
        flags.append("--dangerously-skip-permissions")
    elif perm_mode in ("acceptEdits", "plan", "default", "auto", "dontAsk"):
        flags += ["--permission-mode", perm_mode]
    if name:
        flags += ["-n", name[:80]]
    if model and model.startswith("claude-"):
        flags += ["--model", model]
    return flags


def _job_of(out):
    return out.split("backgrounded · ", 1)[1].split()[0] if "backgrounded · " in out else None


class MissingSessionFolder(ValueError):
    pass


class WorkspaceNotTrusted(ValueError):
    def __init__(self, cwd, message=None, *, account="a", profile=None):
        super().__init__(message or f"Workspace not trusted: {cwd}")
        self.cwd = cwd
        self.account = profile.id if profile else account
        self.profile = profile


def launch_error(out, cwd, code, job=None, *, profile=None):
    trust_error = f"Workspace not trusted. Run `claude` in {cwd} once and accept the trust prompt, then retry."
    if not job and trust_error.lower() in out.lower().splitlines():
        return WorkspaceNotTrusted(cwd, "Claude hasn't worked in this folder yet. Trust it only if you know what is in it: "
                                        "files there can run code.", profile=profile)
    return ValueError(out[:500] or f"claude exited {code}")


def _folder_id(folder):
    return [folder.st_dev, folder.st_ino, getattr(folder, "st_birthtime", None)]


def workspace_identity(cwd):
    try:
        if not cwd or not os.path.isabs(cwd) or os.path.realpath(cwd) != cwd:
            return None
        folder = os.lstat(cwd)
        if stat.S_ISDIR(folder.st_mode):
            return _folder_id(folder)
    except (OSError, ValueError):
        pass
    return None


def known_workspace(cwd, identity, *, account="a"):
    if not identity:
        return False
    try:
        with open(os.path.join(SESS, "created-workspaces.json")) as stream:
            created = json.load(stream)
            bucket = created if account == "a" else created.get(claude_profiles.provider(account), {})
            if bucket.get(cwd) == identity:
                return True
    except (OSError, ValueError, AttributeError):
        pass
    if any(isinstance(row, dict) and row.get("cwd") == cwd and row.get("folder") == identity
           and row.get("account", "a") == account
           for row in launched().values()):
        return True
    # Claude keeps trust per account, but it is about what is in the folder: the user already said yes on another one.
    return any(driver.workspace_trusted(cwd, other) for other in claude_profiles.configured() if other.id != account)


def trust_workspace(cwd, identity, *, empty=False, account="a", profile=None):
    with session_lock("workspace:" + cwd):
        if not identity or workspace_identity(cwd) != identity:
            raise ValueError(f"The workspace changed before Claude could trust it: {cwd}")
        try:
            expected = os.lstat(cwd)
            if _folder_id(expected) != identity:
                raise ValueError(f"The workspace changed before Claude could trust it: {cwd}")
            driver.trust_workspace(cwd, expected=expected, empty=empty, profile=profile or claude_profiles.get(account))
        except (driver.DriverError, OSError) as error:
            raise ValueError(f"Couldn't trust {cwd}: {error}") from error
    home = os.path.expanduser("~")
    return "trusted " + ("~" + cwd[len(home):] if cwd.startswith(home + "/") else cwd)


@contextmanager
def new_session_folder(cwd, create_folder, *, account="a"):
    if not isinstance(create_folder, bool):
        raise ValueError("create_folder must be true or false")
    if not isinstance(cwd, str) or not cwd.strip() or any(ch in cwd for ch in "\0\r\n\t"):
        raise ValueError("Enter a folder path on one line.")
    path = os.path.expanduser(cwd)
    cwd = os.path.realpath(path)
    if os.path.isdir(cwd):
        yield cwd, None
        return

    parent = os.path.abspath(path)
    while not os.path.lexists(parent):
        parent = os.path.dirname(parent)
    if not os.path.isdir(parent):
        if os.path.islink(parent):
            target = os.path.join(os.path.dirname(parent), os.readlink(parent))
            if target.startswith("/Volumes/"):
                drive = target.split("/")[2]
                raise ValueError(f"{parent} points to the drive {drive}, which isn't connected right now: {target}")
            raise ValueError(f"{parent} is a link to {target}, which doesn't exist")
        raise ValueError(f"A file is in the way of this folder path: {parent}")
    home = os.path.realpath(os.path.expanduser("~"))
    library = os.path.join(home, "Library")
    protected = (library.casefold(), os.path.realpath(library).casefold())
    if (os.path.commonpath((home, cwd)) != home or cwd == home
            or any(os.path.commonpath((cwd.casefold(), p)) == p for p in protected)):
        raise ValueError("New folders must be inside your home folder and outside ~/Library.")
    if not create_folder:
        raise MissingSessionFolder(f"Folder doesn't exist: {cwd}")
    try:
        os.makedirs(cwd, exist_ok=False)
    except OSError as e:
        raise ValueError(f"Couldn't create folder {cwd}: {e.strerror or e}") from e
    try:
        folder = os.lstat(cwd)
        if not stat.S_ISDIR(folder.st_mode) or os.path.realpath(cwd) != cwd:
            raise ValueError("The new folder changed before launch.")
        with edit_json(os.path.join(SESS, "created-workspaces.json"), {}) as created:
            bucket = created if account == "a" else created.setdefault(claude_profiles.provider(account), {})
            bucket[cwd] = _folder_id(folder)
        yield cwd, folder
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, driver.DriverError) as e:
        raise ValueError(f"Created folder {cwd}. Couldn't start the session: {e}") from e


def login_status(profile):
    """What Claude says about this account's login. {} when that can't be found out."""
    try:
        result = subprocess.run(["claude", "auth", "status"], cwd=profile.home, env=profile.env(launching=False),
                                capture_output=True, text=True, timeout=10)
        status = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    known = isinstance(status, dict) and (status.get("loggedIn") is False
                                          or status.get("loggedIn") is True and result.returncode == 0)
    return status if known else {}


def account_unavailable(profile, status=None):
    """Why no session can start on this account, None when it can. status: a login_status just read."""
    if profile is None:
        return "Not configured in Simmer's settings."
    label = profile.id.upper()
    if not profile.config.is_file():
        return f"Not logged in. Sign in to Claude {label}."
    try:
        profile.env()
    except ValueError as error:
        return str(error)
    if other := claude_profiles.same_login(profile):
        return (f"Claude {label} has the same login as Claude {other.upper()}. Log in to Claude {label} with "
                "another account.")
    status = login_status(profile) if status is None else status
    if not status:
        return f"Could not check the Claude {label} login."
    return None if status["loggedIn"] else f"Not logged in. Sign in to Claude {label}."


def new_session(cwd, prompt="", perm_mode="default", name=None, model=None, *, create_folder=False, account="a"):
    """Start a brand-new background session (with sess hooks) in cwd, optionally with a first prompt."""
    profile = claude_profiles.get(account)
    driver.validate_profile_input(profile, prompt)
    if account != "a" and (reason := account_unavailable(profile)):
        raise ValueError(reason)
    env = profile.env()
    cmd = ["claude", "--bg"] + _launch_flags(perm_mode, name, model, profile=profile)
    if prompt.strip():
        cmd += ["--", driver.sanitize(prompt).strip()]      # never parsed as a CLI option
    with new_session_folder(cwd, create_folder, account=account) as (cwd, folder):
        notice = None
        if folder is not None:
            notice = trust_workspace(cwd, _folder_id(folder), empty=True, account=account, profile=profile)

        def launch():
            r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=60, env=env)
            out = (r.stdout + r.stderr).strip()
            job = _job_of(out)
            if r.returncode != 0 or not job:
                raise launch_error(out, cwd, r.returncode, job, profile=profile)
            return out, job

        try:
            out, job = launch()
        except WorkspaceNotTrusted:
            identity = workspace_identity(cwd)
            if not known_workspace(cwd, identity, account=account):      # only the user can vouch for what is in it
                raise
            notice = trust_workspace(cwd, identity, account=account, profile=profile)     # a folder the user created here, or used from here before
            out, job = launch()
        sid = None
        for _ in range(20):
            try:
                rec = next((x for x in jobs(fresh=True, profile=profile).values() if x.get("id") == job), None)
            except RuntimeError:
                break   # the CLI already reported the new job ID
            if rec:
                sid = rec.get("sessionId")
                break
            time.sleep(0.5)
        for _ in range(20 if not sid else 0):
            # `claude agents` can fail or lag; the live session record carries the same job id
            sid = next((r.get("sessionId") for _, r in claude_profiles.records(profile) if r.get("jobId") == job and r.get("sessionId")),
                       None)
            if sid:
                break
            time.sleep(0.5)
        if sid:
            remember_permission(sid, perm_mode)
            _remember_launch(sid, job, cwd, profile=profile)
        else:
            remember_permission(pending_permission_key(profile.home, job), perm_mode)
        result = {"ok": True, "job": job, "sid": sid, "output": out[:300], "account": account}
        if folder is not None:
            result.update(created_folder=cwd, trust_status=notice)
        return result




def session_folder(sid, cwd):
    """The folder to resume a session in. When its last folder was deleted (a session can cd into a subfolder
    and later remove it), fall back to the nearest parent that is the project its transcript is stored under."""
    if cwd and os.path.isdir(cwd):
        return cwd
    projects = {os.path.basename(os.path.dirname(p))
                for p in glob.glob(os.path.join(claude_profiles.for_session(sid).home / "projects", "*", f"{sid}.jsonl"))}
    folder = cwd or ""
    while folder and folder != os.path.dirname(folder):
        folder = os.path.dirname(folder)
        if re.sub(r"[^A-Za-z0-9]", "-", folder) in projects and os.path.isdir(folder):
            return folder
    return cwd


def _verified_launch(job, profile):
    """Resolve the daemon's exact SID and verify that the job still holds it."""
    _jobs.pop(profile, None)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        actual = next((s for s, row in jobs(fresh=True, profile=profile).items() if row.get("id") == job), None)
        if actual and (holder := driver.registry_record(actual)) and holder.get("jobId") == job and holder.get("account", "a") == profile.id:
            return actual
        time.sleep(0.25)
    raise ValueError(f"Claude launched job {job}, but its session ID could not be verified")


def launch_distiller(sid, cwd, perm_mode, name, model, prompt, *, fresh=False, resume=None):
    """Launch a separate distiller without changing the source job or branch binding.
    resume: continue that transcript (a stripped copy sess made of a distiller) as the distiller itself."""
    profile = claude_profiles.for_session(sid)
    if not os.path.isfile(hooks_settings(profile)):
        write_hooks_settings()
    cmd = ["claude", "--bg"]
    if resume:
        cmd += ["--resume", resume]
    elif not fresh:
        cmd += ["--resume", sid, "--fork-session"]
    cmd += _launch_flags(perm_mode, name, model, profile=profile)
    cmd += ["--", driver.sanitize(prompt)]
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=60, env=profile.env())
    out = (r.stdout + r.stderr).strip()
    job = _job_of(out)
    if r.returncode or not job:
        raise ValueError(out[:500] or f"claude exited {r.returncode}")
    try:
        actual = _verified_launch(job, profile)
        if actual == sid:
            raise ValueError("Claude returned the original session instead of a separate distiller.")
        if resume and actual != resume:
            raise ValueError("Claude did not continue the slimmed distiller as the same session.")
        remember_permission(actual, perm_mode)
        _remember_launch(actual, job, os.path.realpath(cwd), distiller=True, profile=profile)
    except Exception:
        # A reported job is ours. Never stop the source's live job.
        source = driver.registry_record(sid) or {}
        if source.get("jobId") != job:
            stop(job, profile=profile)
        raise
    return {"job": job, "sid": actual}


def verify_job(existing, profile, *, sid=None):
    job, name = existing.get("id") or "", claude_profiles.label(profile.id)
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", job):
        raise ValueError(f"couldn't identify the saved {name} job")
    try:
        saved = json.loads((profile.home / "jobs" / job / "state.json").read_text())
        flags = saved["respawnFlags"]
        if (saved["sessionId"] != (sid or existing["sessionId"]) or not isinstance(flags, list)
                or not all(isinstance(flag, str) for flag in flags)):
            raise ValueError("unexpected background job options")
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise ValueError(f"couldn't verify the saved {name} job options") from error
    if any(flag.split("=", 1)[0] in ("--remote-control", "--rc", "--remote-control-session-name-prefix",
                                     "--cloud", "--teleport", "--environment", "--allow-account-switch") for flag in flags):
        raise ValueError(f"The saved {name} job has options for Remote Control or an account switch.")


def _own_command(command):
    """The present form of a hook command Simmer itself wrote, from any place it ran. None for every other command."""
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    ours = words[:1] == ["SESS_DIR=" + SESS]        # every form but the oldest status line names this state folder
    words = words[ours:]
    if len(words) < 2 or not os.path.basename(words[0]).startswith("python"):
        return None
    script, args = (words[2], words[3:]) if words[1] == "-B" and len(words) > 2 else (words[1], words[2:])
    if not os.path.isabs(script) or os.path.basename(os.path.dirname(script)) != "hooks":
        return None
    form = os.path.basename(script), args
    if ours and form == ("sess_hook.py", []):
        return hook_command("sess_hook.py")
    if ours and form[0] == "status_line.py" and (not args or len(args) == 1 and claude_profiles.valid(args[0])):
        return hook_command("status_line.py", *args)
    if not ours and form == ("claude_status.py", [SESS]):
        return hook_command("status_line.py", "b")
    return None


def refresh_hooks(options):
    """Workers of a further account are started with the hook settings written out in full. Older ones
    name the place Simmer ran from at that time: point them to the installed copy. Everything else stays."""
    options = list(options)
    for i, option in enumerate(options[1:], 1):
        if options[i - 1] != "--settings" or not isinstance(option, str) or not option.lstrip().startswith("{"):
            continue
        settings = json.loads(option)
        entries = [hook for groups in (settings.get("hooks") or {}).values() for group in groups
                   for hook in group.get("hooks", [])] + [settings.get("statusLine") or {}]
        changed = False
        for entry in entries:
            command = entry.get("command")
            if isinstance(command, str) and (now := _own_command(command)):
                entry["command"], changed = now, True
        if changed:
            options[i] = json.dumps(settings, separators=(",", ":"))
    return options


def _add_mod(existing, profile=None):
    """A closed session keeps the options it was started with. Add sess's mod to them before it wakes up, and bring
    hook commands written out in them up to date."""
    import mod_bridge

    job = existing.get("id") or ""
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", job):
        return
    path = (profile.home if profile else Path(CLAUDE_HOME)) / "jobs" / job / "state.json"
    try:
        with open(path) as f:
            saved = json.load(f)
        options = saved["respawnFlags"]
        if saved["sessionId"] == existing["sessionId"] and isinstance(options, list):
            updated = refresh_hooks(options)
            if mod_bridge.MOD not in updated:
                updated += mod_bridge.flags()
            if updated != options:
                saved["respawnFlags"] = updated
                atomic_json(path, saved)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as e:
        print(f"sess: the mod couldn't be added to job {existing.get('id')}, typing instead: {e}", file=sys.stderr)


def transfer_options(profile, sid, job):
    if not job:
        return {}
    _, saved = restart_state(profile, job.get("id"), sid)
    return dict(job=job["id"], cwd=saved.get("cwd"), flags=saved["respawnFlags"])


class ResumeNotStarted(ValueError):
    """The transfer failed before the launch command was invoked."""


def _prepare_resume(sid, cwd, perm_mode, name, model, same_session, profile, required_job, transfer, convert=False):
    profile = profile or claude_profiles.for_session(sid)
    if transfer is None and claude_profiles.transferring(sid):
        raise ValueError("Resolve the pending Claude account change before waking this session.")
    if driver.registry_record(sid):
        raise ValueError("the session is already running")
    cwd = session_folder(sid, cwd)
    if not cwd or not os.path.isdir(cwd):
        raise ValueError(f"its folder {cwd!r} doesn't exist")
    existing = jobs(fresh=True, profile=profile).get(sid)
    if transfer is not None and transfer_options(profile, sid, existing) != transfer:
        raise ValueError("The destination job changed. Check its folder and model before switching.")
    if required_job and (existing or {}).get("id") != required_job:
        raise ValueError("The saved Claude job changed before restart")
    if existing and (existing.get("pid") or existing.get("state") in ("starting", "working", "queued")):
        raise ValueError("the background job is already running or starting")
    # Any option, even a repeated -n, makes Claude start a copy next to an existing job. So a job is always continued
    # as it was saved, also when its name in Claude's own list is an older one.
    if existing and profile.id != "a":
        ensure_hooks(profile)
        verify_job(existing, profile)
    if existing:
        _wait_for_end(existing.get("id"), profile=profile)
        if not required_job:  # Restart with has already installed the requested flags.
            prepare_permission(sid, existing["id"], profile, convert=convert)
        _add_mod(existing, profile)
    cmd = ["claude", "--bg", "--resume", sid]
    if not existing:
        cmd += _launch_flags(session_permission(sid), None if same_session else name, model, profile=profile)
    return profile, cwd, existing, cmd, profile.env()


def resume(sid, cwd, perm_mode=None, name=None, model=None, *, same_session=False, profile=None,
           required_job=None, transfer=None, convert=False):
    """Continue a closed session as a background job. Refuses when any process holds it."""
    try:
        profile, cwd, existing, cmd, env = _prepare_resume(
            sid, cwd, perm_mode, name, model, same_session, profile, required_job, transfer, convert)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, driver.DriverError) as error:
        if transfer is None:
            raise
        raise ResumeNotStarted(str(error)) from error
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=60, env=env)
    except FileNotFoundError as error:
        if transfer is None:
            raise
        raise ResumeNotStarted(str(error)) from error
    out = (r.stdout + r.stderr).strip()
    job = _job_of(out)
    if r.returncode != 0 or not job:
        raise launch_error(out, cwd, r.returncode, job, profile=profile)
    actual = _verified_launch(job, profile)
    if existing and actual != sid:
        # Rare and not understood yet (2026-12-17): keep what Claude says about it.
        print(f"sess: waking {sid[:8]} made a copy {actual[:8]}: {out[:600]!r}", file=sys.stderr, flush=True)
    if same_session and actual != sid:
        try:
            stop(job, profile=profile)
        except (ValueError, OSError, subprocess.SubprocessError) as e:
            raise ValueError(f"Claude could not resume the same session and started job {job}. "
                             f"Stop that continuation before retrying. {e}") from e
        raise ValueError("Claude could not resume the same session. Use Edit and resend from here to create a fork.")
    if actual != sid and driver.registry_record(sid):
        # Something else opened the session meanwhile, so Claude made a copy nobody asked for.
        try:
            stop(job, profile=profile)
        except (ValueError, OSError, subprocess.SubprocessError) as e:
            raise ValueError(f"The session is already running, and its extra copy {job} could not be closed: {e}") from e
        raise ValueError("the session is already running")
    if actual != sid:
        remember_permission(actual, session_permission(sid))
    hooks = not existing or sid in launched()
    if transfer is None:
        claude_profiles.remember(sid, profile.id)
        claude_profiles.remember(actual, profile.id)
        if hooks and (not existing or actual != sid):
            _remember_launch(actual, job, os.path.realpath(cwd), profile=profile)
    return {"ok": True, "job": job, "sid": actual, "output": out[:500], "hooks": hooks}


def rebind_claude(source, target, job):
    try:
        subprocess.run(["agent-chat", "rebind-claude", source, target, job],
                       capture_output=True, timeout=8, check=True)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"sess: agent-chat rebind for {source[:8]} → {target[:8]}: {e}", file=sys.stderr)


def move_keepalive_hold(source, target, now):
    # The keepalive CLI resolves live holders and agent names. A fork's old SID
    # may have neither by the time the new background job is verified.
    chat = os.environ.get("AGENT_CHAT_HOME") or os.path.expanduser("~/.claude/agent-chat")
    path = os.path.join(chat, "keepalive-holds.json")
    if not os.path.isfile(path):
        return
    with edit_json(path, {}) as holds:
        until = holds.pop(source, 0)
        if until > now:
            holds[target] = max(until, holds.get(target, 0))


_ending = {}        # job -> process that was told to stop


def _worker(job, profile):
    for _, record in claude_profiles.records(profile):
        if record.get("jobId") == job and isinstance(record.get("pid"), int):
            return record["pid"]
    return None


def _wait_for_end(job, seconds=15, *, profile=None):
    """A closed session is off the list at once, but its process can take seconds to end. Woken before that, Claude says
    it is "already running" and starts a copy instead."""
    pid = _ending.pop((profile or claude_profiles.get(), job), None)
    end = time.monotonic() + seconds
    while pid and time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.05)


def stop(job, *, profile=None):
    profile = profile or claude_profiles.get()
    pid = _worker(job, profile)
    r = subprocess.run(["claude", "stop", job], capture_output=True, text=True, timeout=30, env=profile.env(launching=False))
    if r.returncode != 0:
        raise ValueError((r.stdout + r.stderr).strip()[:300])
    if pid:
        _ending[profile, job] = pid
    _jobs.pop(profile, None)
    return {"ok": True}


# ---------- uploads ----------

def save_upload(media, data, queued_paths=()):
    ext = IMAGE_TYPES.get(media)
    if not ext:
        raise ValueError("only png, jpeg, gif or webp images")
    if len(data) > 15 * 1024 * 1024:
        raise ValueError("image too large (15 MB max)")
    os.makedirs(UPLOADS, exist_ok=True)
    path = os.path.join(UPLOADS, "temp-" + uuid.uuid4().hex + ext)
    with edit_json(UPLOAD_LEASES, {}) as retained:
        drafts = {name for names in retained.get("drafts", {}).values() for name in names}
        before = time.time() - UPLOAD_TTL
        size = 0
        with os.scandir(UPLOADS) as entries:
            for entry in entries:
                if not entry.is_file(follow_symlinks=False):
                    continue
                st = entry.stat(follow_symlinks=False)
                if (entry.name.startswith("temp-") and st.st_mtime < before
                        and entry.name not in retained and entry.name not in drafts and entry.path not in queued_paths):
                    os.unlink(entry.path)
                else:
                    size += st.st_size
        if size + len(data) > UPLOAD_QUOTA:
            raise ValueError("Simmer upload quota reached (512 MiB)")
        with open(path, "xb") as f:
            f.write(data)
    return path


FILES = os.path.join(SESS, "files")
FILE_MAX = 100 * 1024 * 1024


def save_file(name, data):
    """A file the user dropped into a message: browsers never reveal a dropped file's real path, so sess keeps
    a copy under ~/.claude/sess/files/<id>/<original name> and the message refers to that path."""
    base = os.path.basename(str(name or "").replace("\\", "/")).strip()
    base = "".join(c for c in base if ord(c) >= 32 and c not in '/\x7f') or "file"
    if base in (".", ".."):
        base = "file"
    if len(data) > FILE_MAX:
        raise ValueError("file too large (100 MB max)")
    folder = os.path.join(FILES, uuid.uuid4().hex[:12])
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, base[:200])
    with open(path, "xb") as f:
        f.write(data)
    return path


def use_uploads(paths, *, retain=False):
    """Renew the lease, or keep a path permanently before Codex records it in a turn."""
    if not paths:
        return
    if not isinstance(paths, list):
        raise ValueError("invalid image attachments")
    with edit_json(UPLOAD_LEASES, {}) as retained:
        if not all(isinstance(p, str) and upload_path_ok(p) for p in paths):
            raise ValueError("images must be uploaded through Simmer and still available")
        for path in paths:
            name = os.path.basename(os.path.realpath(path))
            if name.startswith("temp-"):
                if retain:
                    retained[name] = True
                else:
                    os.utime(path, None)


def lease_draft_uploads(owner, paths):
    """Keep uploaded images through TTL expiry until this browser draft releases them."""
    if not isinstance(owner, str) or not re.fullmatch(r"[a-z0-9:-]{32,100}", owner):
        raise ValueError("invalid draft owner")
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise ValueError("invalid draft attachments")
    with edit_json(UPLOAD_LEASES, {}) as retained:
        drafts = retained.setdefault("drafts", {})
        names = []
        missing = []
        for path in dict.fromkeys(paths):
            if not upload_path_ok(path):
                missing.append(path)
                continue
            os.utime(path, None)
            names.append(os.path.basename(os.path.realpath(path)))
        if names:
            drafts[owner] = names
        else:
            drafts.pop(owner, None)
    return missing


def file_attachments(paths):
    """Validate references to files saved through the composer."""
    if not isinstance(paths, list):
        raise ValueError("invalid file attachments")
    root = os.path.realpath(FILES) + os.sep
    for path in paths:
        if (not isinstance(path, str) or not os.path.isabs(path) or driver.sanitize(path) != path
                or "\n" in path or "\t" in path or not os.path.realpath(path).startswith(root)
                or not os.path.isfile(path)):
            raise ValueError("attachments must be files uploaded through Simmer and still available")
    return paths


def upload_path_ok(p):
    if not os.path.isabs(p) or any(ord(c) < 32 or ord(c) == 127 for c in p):
        return False
    p = os.path.realpath(p)
    return p.startswith(os.path.realpath(UPLOADS) + os.sep) and os.path.isfile(p)


def new_token():
    return secrets.token_urlsafe(24)


RESTART_MODES = ("bypassPermissions", "auto", "acceptEdits", "plan", "default")


def permission_flags(flags, mode=None):
    """Return the saved mode and replace only its option, before any positional arguments."""
    if not isinstance(flags, list) or not all(isinstance(arg, str) for arg in flags):
        raise ValueError("Invalid Claude job flags")
    options, current = [], None
    i = 0
    while i < len(flags) and flags[i] != "--":
        arg = flags[i]
        i += 1
        if arg == "--dangerously-skip-permissions":
            current = "bypassPermissions"
        elif arg in ("--permission-mode", "--permission-prompts"):
            if i == len(flags) or flags[i].startswith("-"):
                raise ValueError("Missing permission mode in saved Claude job")
            if arg == "--permission-mode":
                current = flags[i]
            i += 1
        elif arg.startswith("--permission-prompts="):
            continue
        elif arg.startswith("--permission-mode="):
            current = arg.split("=", 1)[1]
        else:
            options.append(arg)
    if mode is not None:
        if mode not in RESTART_MODES:
            raise ValueError("Choose a supported permission mode")
        options += ["--dangerously-skip-permissions"] if mode == "bypassPermissions" else ["--permission-mode", mode]
    return current, options + flags[i:]


def restart_state(profile, job, sid):
    if not isinstance(job, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", job):
        raise ValueError("Missing Claude background job")
    path = profile.home / "jobs" / job / "state.json"
    if path.resolve() != profile.home.resolve() / "jobs" / job / "state.json":
        raise ValueError("Unexpected Claude job location")
    try:
        saved = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise ValueError("Could not read the saved Claude background job") from error
    if not isinstance(saved, dict) or saved.get("sessionId") != sid:
        raise ValueError("The saved job no longer matches this session")
    permission_flags(saved.get("respawnFlags"))
    if profile.id != "a":
        verify_job({"id": job}, profile, sid=sid)
    return path, saved
