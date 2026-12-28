"""Per-session outbox (docs/messaging.md).

A message for a busy session (or one with a dialog open) waits here, where the user can edit or cancel it,
and is delivered in order when the turn ends. "Send now" skips
the wait and hands it to the agent's own queue (Claude) or steers the running turn (Codex).

State lives in ~/.claude/sess/outbox.json so a sess restart loses nothing:
  {sid: [{id, text, images, files, created, state, error, receipt, finished_at}]}
Browser sends are stored before submission and retain a receipt across process restarts.
Old receipts and cancelled browser IDs are kept in compact form to prevent late replays.
"""
import json
import os
import time
import uuid

import actions

OUTBOX = os.path.join(actions.SESS, "outbox.json")
RECEIPT_TTL = 86400
FINISHED = ("delivered", "handed")
SETTLED = (*FINISHED, "cancelled")
CHECK_SECONDS = 30
UNCONFIRMED = "Delivery could not be confirmed. Check the conversation before retrying."


def _prune(data):
    cutoff = time.time() - RECEIPT_TTL
    for sid, items in list(data.items()):
        data[sid] = []
        for i in items:
            if i.get("finished_at", cutoff) >= cutoff:
                data[sid].append(i)
            elif i.get("optimistic"):
                compact = {k: i[k] for k in ("id", "state", "finished_at", "origin", "optimistic") if k in i}
                if receipt := i.get("receipt"):
                    compact["receipt"] = {k: v for k, v in receipt.items()
                                          if k not in ("attempted_text", "batch_text", "batch_images", "codex_before")}
                data[sid].append(compact)
        if not data[sid]:
            del data[sid]
    return data


def load():
    try:
        with open(OUTBOX) as f:
            data = json.load(f)
        return _prune(data) if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def old_notice(item):
    """Simmer's own note after a slim that didn't get through. The session went on without it, so it is no message
    that still has to be dealt with: it must not hold up the next slim or a change of account."""
    return item["state"] == "failed" and (item.get("text") or "").startswith("[sess slim] You were slimmed by ")


def for_session(sid):
    return [i for i in load().get(sid, []) if i["state"] not in SETTLED and not old_notice(i)]


def visible_items(sid, data=None):
    return [i for i in (load() if data is None else data).get(sid, [])
            if i["state"] != "cancelled" and "text" in i]


def find(sid, iid):
    return next((i for i in load().get(sid, []) if i["id"] == iid), None) if iid else None


def find_request(sid, iid):
    if iid:
        for owner, items in load().items():
            for item in items:
                if item["id"] == iid and (owner == sid or item.get("origin") == sid):
                    return owner, item
    return sid, None


def add(sid, text, images=(), *, files=(), client_id=None, state="queued", error=None, receipt=None):
    item = {"id": client_id or uuid.uuid4().hex[:12], "text": text, "images": list(images),
            "files": list(files), "created": time.time(), "state": state, "error": error}
    if client_id:
        item["optimistic"] = True
    if receipt is not None:
        item["receipt"] = receipt
    if state in FINISHED:
        item["finished_at"] = time.time()
    with actions.edit_json(OUTBOX, {}) as d:
        _prune(d)
        if client_id:
            for existing in d.get(sid, []):
                if existing["id"] == client_id:
                    return existing
        if state == "unconfirmed":
            item["check_until"] = time.time() + CHECK_SECONDS
        d.setdefault(sid, []).append(item)
    return item


def relocate(sid, iid, target, receipt):
    with actions.edit_json(OUTBOX, {}) as d:
        item = _find(d, sid, iid)
        item["receipt"] = receipt
        if sid != target:
            item.setdefault("origin", sid)
            d[sid].remove(item)
            if not d[sid]:
                del d[sid]
            d.setdefault(target, []).append(item)


def carry(sid, target):
    """Move a session's unsent messages (queued, failed, ...) to the id it continues under, so they stay visible."""
    if sid == target:
        return 0
    with actions.edit_json(OUTBOX, {}) as d:
        moving = [i for i in d.get(sid, []) if i["state"] not in SETTLED and i["state"] != "sending" and not old_notice(i)]
        for item in moving:
            item.setdefault("origin", sid)
            d[sid].remove(item)
            d.setdefault(target, []).append(item)
        if sid in d and not d[sid]:
            del d[sid]
    return len(moving)


def checkpoint(sid, ids, receipt):
    with actions.edit_json(OUTBOX, {}) as d:
        for item in d.get(sid, []):
            if item["id"] in ids and item["state"] == "sending":
                item.setdefault("receipt", {}).update(receipt)


def _find(d, sid, iid):
    for i in d.get(sid, []):
        if i["id"] == iid:
            return i
    raise ValueError("that queued message is gone (already sent or cancelled)")


BOX_SAVED = os.path.join(actions.SESS, "box-saved.json")


def set_aside(sid, text):
    """Keep a draft that was sitting in Claude's input box before sess cleared it."""
    if not text.strip():
        return
    with actions.edit_json(BOX_SAVED, {}) as d:
        d.setdefault(sid, []).append({"text": text, "at": time.time()})
        d[sid] = d[sid][-5:]


def box_saved():
    try:
        with open(BOX_SAVED) as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        kept = {sid: [x for x in rows if (x.get("text") or "").strip()] for sid, rows in data.items()}
        return {sid: rows for sid, rows in kept.items() if rows}
    except (FileNotFoundError, ValueError):
        return {}


def drop_box_saved(sid, at):
    with actions.edit_json(BOX_SAVED, {}) as d:
        d[sid] = [x for x in d.get(sid, []) if x.get("at") != at]
        if not d[sid]:
            del d[sid]


def allow_replace(sid, iid):
    with actions.edit_json(OUTBOX, {}) as d:
        i = _find(d, sid, iid)
        if i["state"] != "failed":
            raise ValueError("this message is already being delivered or has been handed over")
        i["replace"] = True


def hold(sid, iid):
    """The user edits it: out of the queue at once, so the unedited text can't go out meanwhile. It stays out until
    they save it, send it as it was or cancel it, however long that takes and also when the page is closed."""
    with actions.edit_json(OUTBOX, {}) as d:
        i = _find(d, sid, iid)
        if i["state"] == "queued":
            i["state"] = "editing"
        elif i["state"] not in ("editing", "failed"):       # a failed one isn't sent by itself anyway
            raise ValueError("Too late to edit: this message is already being delivered.")
        return dict(i)


def release(sid, iid):
    with actions.edit_json(OUTBOX, {}) as d:
        i = _find(d, sid, iid)
        if i["state"] == "editing":
            i["state"] = "queued"
        return dict(i)


def edit(sid, iid, text):
    with actions.edit_json(OUTBOX, {}) as d:
        i = _find(d, sid, iid)
        if i["state"] not in ("queued", "failed", "editing"):
            raise ValueError("this message is already being delivered or has been handed over")
        if not (text.strip() or i.get("images") or i.get("files")):
            raise ValueError("enter a message or attach a file")
        if i.get("receipt", {}).get("sent_at") and i["text"] != text:
            # Keep matching the attempted text while showing the edited text for a manual retry.
            i["receipt"].setdefault("attempted_text", i["text"])
        i["text"] = text
        if not i.get("optimistic") or i["state"] == "editing":
            i.update(state="queued", error=None)
        return dict(i)


def cancel(sid, iid):
    with actions.edit_json(OUTBOX, {}) as d:
        i = _find(d, sid, iid)
        if i["state"] == "cancelled":
            return
        if i["state"] not in ("queued", "failed", "editing"):
            raise ValueError("this message is already being delivered or has been handed over")
        d[sid].remove(i)
        if i.get("optimistic"):
            d[sid].append({k: i[k] for k in ("id", "origin", "optimistic") if k in i}
                          | {"state": "cancelled", "finished_at": time.time()})
        if not d[sid]:
            del d[sid]


def withdraw(sid, iid):
    """Discard a reservation which returned a confirmation or wait-for-idle response."""
    with actions.edit_json(OUTBOX, {}) as d:
        if sid in d:
            d[sid] = [i for i in d[sid] if i["id"] != iid]
            if not d[sid]:
                del d[sid]


def claim(sid, ids=None):
    """Claim the first browser message, or the existing batch of older outbox items."""
    with actions.edit_json(OUTBOX, {}) as d:
        out = []
        for i in d.get(sid, []):
            if i["state"] in ("queued", "failed" if ids else "queued") and (ids is None or i["id"] in ids):
                if ids is None and out and i.get("optimistic"):
                    break
                i["state"], i["error"] = "sending", None
                i.pop("http_status", None)
                i.pop("check_until", None)
                i.pop("receipt", None)
                out.append(dict(i))
                if ids is None and i.get("optimistic"):
                    break
        return out


def finish(sid, ids, error=None, *, state="delivered", receipt=None, http_status=None):
    """Record the outcome and leave browser receipts available for reconciliation."""
    with actions.edit_json(OUTBOX, {}) as d:
        items = []
        for i in d.get(sid, []):
            if i["id"] in ids:
                if not i.get("optimistic") and error is None and state in FINISHED:
                    continue
                i.update(state="failed" if error is not None else state, error=str(error)[:300] if error else None)
                if receipt is not None:
                    i.setdefault("receipt", {}).update(receipt)
                if http_status is not None:
                    i["http_status"] = http_status
                elif state != "failed":
                    i.pop("http_status", None)
                if i["state"] == "unconfirmed":
                    i["check_until"] = time.time() + CHECK_SECONDS
                else:
                    i.pop("check_until", None)
                if i["state"] in FINISHED:
                    i["finished_at"] = time.time()
            items.append(i)
        if items:
            d[sid] = items
        elif sid in d:
            del d[sid]


def reset_sending():
    """Interrupted deliveries may already be submitted. Reconcile them before offering Retry."""
    with actions.edit_json(OUTBOX, {}) as d:
        for items in d.values():
            for i in items:
                if i["state"] == "sending":
                    i.update(state="unconfirmed", check_until=time.time() + CHECK_SECONDS)


def joined(items):
    """One prompt from several queued messages (the CLI also delivers queued prompts together)."""
    prompts = [message_text(i["text"], i.get("files", ())) for i in items]
    text = "\n\n".join(t for t in prompts if t.strip())
    images = [p for i in items for p in i.get("images", [])]
    return text, images


def message_text(text, files):
    refs = " ".join(f'"{p}"' if any(c.isspace() for c in p) else p for p in files)
    return "\n\n".join(part for part in (text, refs) if part)
