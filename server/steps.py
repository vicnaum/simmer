"""Longer steps the user starts from the page (slim, wake, fork, move, change of account...), each under an ID the page
made up. A busy Mac can take minutes for one. A page that stopped waiting, lost the connection or was reloaded asks here
what became of it, instead of telling the user to find out."""
import json
import os
import re
import threading
import time

import actions

KEEP = 1800                 # seconds a finished step can still be asked for
_ID = re.compile(r"[0-9a-f-]{36}")
_steps = {}
_lock = threading.Lock()
_here = threading.local()   # the step this request thread is working on


def _path():
    return os.path.join(actions.SESS, "steps.json")


def _load():
    try:
        with open(_path()) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


_before = None              # steps a former server process had begun and never finished


def _former():
    global _before
    if _before is None:
        _before = _load()
    return _before


def _save():
    actions.atomic_json(_path(), {i: s["since"] for i, s in _steps.items() if s["state"] == "running"})


def begin(ident, action, body):
    """Remember that this request thread started a step. A step the page has given up on must not start any more."""
    _here.id = None
    if ident is None:
        return
    if not isinstance(ident, str) or not _ID.fullmatch(ident):
        raise ValueError("invalid step ID")
    now = time.time()
    with _lock:
        _former()
        for old in [i for i, s in _steps.items() if s["state"] != "running" and now - s["until"] > KEEP]:
            del _steps[old]
        if ident in _steps:
            raise ValueError("This was given up or started already.")
        _steps[ident] = {"id": ident, "state": "running", "action": action, "sid": body.get("sid"),
                         "slim": bool(body.get("slim")), "since": now, "phase": ""}
        _save()
    _here.id = ident


def phase(text):
    """What the step does now, for the page. Does nothing outside of a step."""
    step = _steps.get(getattr(_here, "id", None))
    if step:
        step["phase"] = text


def finish(code, body):
    ident, _here.id = getattr(_here, "id", None), None
    with _lock:
        step = _steps.get(ident)
        if step and step["state"] == "running":
            step.update(state="done", until=time.time(), status=code, result=body)
            _save()


def ask(ident):
    """What became of a step. One that never arrived is refused from now on, so the page can say for sure that nothing
    happened, also when the request is still on its way."""
    if not isinstance(ident, str) or not _ID.fullmatch(ident):
        raise ValueError("invalid step ID")
    with _lock:
        if ident in _former():
            return {"state": "interrupted"}
        if ident not in _steps:
            _steps[ident] = {"id": ident, "state": "void", "until": time.time()}
        return dict(_steps[ident])


def running(sid):
    with _lock:
        found = [s for s in _steps.values() if s["state"] == "running" and s["sid"] == sid]
        return dict(max(found, key=lambda s: s["since"])) if found else None
