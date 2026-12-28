"""Slims that agents ask for (`sess slim`): one queued request per session, run by sess once the session is ready.

An entry: id, sid, mode, keep, by (who asked, for the message and the divider), self (the session slims itself),
created, state (waiting | running | done | failed | cancelled), reason (why it still waits), error, and on success
fork, before and after (context in tokens; after is the estimate made before slimming).
"""
import json
import os
import time
import uuid

import actions

EXPIRE = 12 * 3600          # a request still waiting after this gives up
KEEP_FINISHED = 24 * 3600   # finished entries stay readable for status checks this long
REDIRECT = 600              # a message to the old session within this time goes to its copy
OPEN = ("waiting", "running")


def queue_path():
    return os.path.join(actions.SESS, "agent-slims.json")


def _prune(data, now):
    for key in [k for k, e in data.items()
                if e.get("state") not in OPEN and now - e.get("finished_at", e.get("created", 0)) > KEEP_FINISHED]:
        del data[key]


def request(sid, mode, keep, by, *, self_slim=False, auto=False):
    """Queue a slim of sid. A request for a session that already has one open replaces its settings and keeps its id.
    auto: sess queued it itself (an agent session at 90% of its window), not an agent's `sess slim`."""
    now = time.time()
    with actions.edit_json(queue_path(), {}) as data:
        _prune(data, now)
        for entry in data.values():
            if entry["sid"] == sid and entry["state"] in OPEN:
                if entry["state"] == "running":
                    return dict(entry)
                entry.update(mode=mode, keep=keep, by=by, self=self_slim or entry.get("self", False))
                return dict(entry)
        entry = dict(id=uuid.uuid4().hex[:12], sid=sid, mode=mode, keep=keep, by=by, self=self_slim,
                     created=now, state="waiting", reason="", error="", auto=auto)
        data[entry["id"]] = entry
        return dict(entry)


def _load():
    try:
        with open(queue_path()) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def get(iid):
    return _load().get(iid)


def waiting():
    return sorted((e for e in _load().values() if e.get("state") == "waiting"), key=lambda e: e["created"])


def successor(sid):
    """The copy that replaced sid in a slim just now: a message written to sid meanwhile belongs there."""
    now = time.time()
    done = [e for e in _load().values() if e.get("sid") == sid and e.get("fork") and e.get("state") in ("running", "done")
            and now - e.get("finished_at", now) < REDIRECT]
    return max(done, key=lambda e: e["created"])["fork"] if done else None


def supersede(sid, fork):
    """sid was slimmed another way and goes on as fork: a request still waiting for it would make a second copy."""
    for entry in waiting():
        if entry["sid"] == sid != fork:
            update(entry["id"], expect="waiting", state="failed", fork=fork, reason="",
                   error=f"already slimmed another way: it goes on as {fork[:8]}")


def known_sids():
    """Sessions with any entry still on file (open, or finished within KEEP_FINISHED)."""
    return {e.get("sid") for e in _load().values()}


def open_by_sid():
    """Open requests by session (for the page)."""
    return {e["sid"]: e for e in _load().values() if e.get("state") in OPEN}


def update(iid, expect=None, **fields):
    """Change an entry; with expect, only while it is in that state. Returns the entry or None."""
    with actions.edit_json(queue_path(), {}) as data:
        entry = data.get(iid)
        if not entry or (expect and entry["state"] != expect):
            return None
        entry.update(fields)
        if fields.get("state") and fields["state"] not in OPEN and "finished_at" not in fields:
            entry["finished_at"] = time.time()
        return dict(entry)


def cancel(iid):
    entry = update(iid, expect="waiting", state="cancelled", reason="")
    if entry:
        return entry
    current = get(iid)
    if not current:
        raise ValueError("no such slim request")
    if current["state"] == "running":
        raise ValueError("the slim is already running")
    return current


def message(by, before, after, source, ended=()):
    lost = ("\n\nIt was full, so the slim did not wait any longer for its background work. Ended: " + "; ".join(ended)
            + ". Check what is still needed and start it again.") if ended else ""
    return (f"[sess slim] You were slimmed by {by} ({before // 1000}k → ~{after // 1000}k). Tool output and thinking "
            f"were cut; the dialogue stays, and the full original is session {source}. Continue where you were." + lost)


def reset_running():
    """At sess start: a slim that was running when sess stopped did not finish. Say so instead of retrying it."""
    with actions.edit_json(queue_path(), {}) as data:
        for entry in data.values():
            if entry.get("state") == "running":
                entry.update(state="failed", finished_at=time.time(),
                             error="Simmer restarted during the slim: check the session in Simmer before retrying")
