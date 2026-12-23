#!/usr/bin/env python3
"""sess hook for Claude Code sessions that sess launches (passed with --settings, see hooks-settings.json).

- PermissionRequest (permission prompts, AskUserQuestion, ExitPlanMode): tells the sess server and waits for
  The user's answer from the sess UI, then prints the decision. The terminal's own dialog stays up meanwhile,
  so whoever answers first wins.
- Elicitation: relays MCP requests before Claude opens its native dialog. A handoff to the terminal
  returns no output, so Claude opens its own dialog.
- ElicitationResult / Notification / Stop: tells the sess server, returns at once.

Safety: any error, a missing or unreachable server, or an answer given in the terminal -> exit 0 with NO
output, which leaves the decision to the terminal dialog (tested: crash / timeout / bad JSON never deny).
Stdlib only, no prints except one complete JSON decision.
"""
import json
import os
import sys
import time
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
from driver import registry_candidates
from claude_profiles import Profile

CLAUDE_HOME = os.environ.get("SESS_CLAUDE_HOME", "~/.claude")
SESS_DIR = os.path.expanduser(os.environ.get("SESS_DIR") or os.path.join(CLAUDE_HOME, "sess"))
CONFIG_DIR = os.environ.get("CLAUDE_CONFIG_DIR")
PROFILE = Profile("b" if CONFIG_DIR else "a", Path(CONFIG_DIR or CLAUDE_HOME).expanduser())
CONF = os.path.join(SESS_DIR, "web.json")
MAX_WAIT = 3500          # below the 3600 s hook timeout in hooks-settings.json
ELICITATION_WAIT = 585   # leave time for the last poll and cleanup before the 600 s hook timeout
MAX_OUTAGE = 15


def call(conf, path, payload, timeout):
    req = urllib.request.Request(
        f"http://127.0.0.1:{conf['port']}{path}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Sess-Token": conf["token"]}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # loopback only, never via a proxy
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def main():
    ev = json.load(sys.stdin)
    try:
        with open(CONF) as f:
            conf = json.load(f)
    except (OSError, ValueError):
        return
    name = ev.get("hook_event_name")
    if name not in ("PermissionRequest", "Elicitation"):
        if name == "ElicitationResult":
            ev.pop("content", None)  # dismissal only needs the request identity
        try:
            call(conf, "/hook/event", ev, timeout=1.5)
        except Exception:
            pass
        return
    elicitation = name == "Elicitation"
    post = {**ev, "request_id": uuid.uuid4().hex}
    if elicitation:
        post["hook_pid"] = os.getpid()
    out = wait_for_answer(post, elicitation=elicitation)
    if out is not None:
        sys.stdout.write(json.dumps({"hookSpecificOutput": out}))
        sys.stdout.flush()


def wait_for_answer(event, *, elicitation):
    sid = event.get("session_id")
    generation = None
    rid = None
    registered_conf = None
    waiting = set()
    outage = None
    end = time.monotonic() + (ELICITATION_WAIT if elicitation else MAX_WAIT)
    try:
        while time.monotonic() < end:
            if not elicitation:
                records = {r.get("pid"): r.get("status") for _, r in registry_candidates(sid, (PROFILE,))}
                if waiting and not any(records.get(pid) == "waiting" for pid in waiting):
                    return
                waiting.update(pid for pid, status in records.items() if pid and status == "waiting")
            try:
                with open(CONF) as f:
                    conf = json.load(f)
                if generation != conf["token"]:
                    rid = call(conf, "/hook/event", event, timeout=1.5).get("id")
                    if not rid:
                        return
                    registered_conf = conf
                    generation = conf["token"]
                    outage = None
                a = call(conf, "/hook/answer", {"id": rid}, timeout=10)
            except Exception:
                if not generation:
                    return
                now = time.monotonic()
                outage = outage or now
                if now - outage >= MAX_OUTAGE:
                    return
                time.sleep(0.5)
                continue
            outage = None
            if a.get("gone"):
                return
            out = a.get("hookSpecificOutput")
            if not isinstance(out, dict):
                continue
            if elicitation:
                action = out.get("action")
                if out.get("hookEventName") == "Elicitation" and (action in ("decline", "cancel") or (
                        action == "accept" and event.get("mode") != "url" and isinstance(out.get("content"), dict))):
                    return out
            else:
                live = {r.get("pid") for _, r in registry_candidates(sid, (PROFILE,))
                        if r.get("status") == "waiting" and r.get("pid")}
                if live and (not waiting or live.intersection(waiting)):
                    return out
            return
    finally:
        if elicitation and registered_conf and rid:
            try:
                call(registered_conf, "/hook/elicitation-closed", {"id": rid, "session_id": sid}, timeout=1.0)
            except Exception:
                pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
