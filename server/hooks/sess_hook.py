#!/usr/bin/env python3
"""sess hook for Claude Code sessions that sess launches (passed with --settings, see hooks-settings.json).

- PermissionRequest (permission prompts, AskUserQuestion, ExitPlanMode): tells the sess server and waits for
  The user's answer from the sess UI, then prints the decision. The terminal's own dialog stays up meanwhile,
  so whoever answers first wins.
- Elicitation: relays MCP requests before Claude opens its native dialog. A handoff to the terminal
  returns no output, so Claude opens its own dialog.
- SessionStart: gives Claude the rule for questions to the user (ASK_RULE). Needs no server.
- ElicitationResult / Notification / Stop: tells the sess server, returns at once.

Safety: any error, a missing or unreachable server, or an answer given in the terminal -> exit 0 with NO
output, which leaves the decision to the terminal dialog (tested: crash / timeout / bad JSON never deny).
Stdlib only, no prints except one complete JSON answer.
"""
import json
import os
import sys
import time
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
from claude_profiles import Profile, records       # beside this file in the installed copy (actions.install_hooks)

CLAUDE_HOME = os.environ.get("SESS_CLAUDE_HOME", "~/.claude")
SESS_DIR = os.path.expanduser(os.environ.get("SESS_DIR") or os.path.join(CLAUDE_HOME, "sess"))
CONFIG_DIR = os.environ.get("CLAUDE_CONFIG_DIR")
PROFILE = Profile("a", Path(CONFIG_DIR or CLAUDE_HOME).expanduser())     # only its folder is used here
CONF = os.path.join(SESS_DIR, "web.json")
MAX_WAIT = 3500          # below the 3600 s hook timeout in hooks-settings.json
ELICITATION_WAIT = 585   # leave time for the last poll and cleanup before the 600 s hook timeout
MAX_OUTAGE = 15
# The blocks are read by ask_blocks.py. Changing this text costs nothing in running sessions: they get it at a start.
ASK_RULE = """[sess reports v1] sess shows questions, decisions, reports and user actions as cards. Start each block on its own line.
When you need a decision or an answer from the user, put each question in its own block, in the message where you raise it:

<ask id="short-kebab-id">
The question in one or two plain sentences, understandable on its own.
- Option: what it means or costs
- Other option: what it means or costs
</ask>

- One question per block. Leave the options out when it is an open question.
- Ask for paths, files and values here too. Never leave a request only in surrounding text.
- Don't repeat an open question: the user keeps seeing its card until it is settled. To change it, send the block again with the same id.
- When a question is settled or no longer matters, and the user did not answer on its card, write <ask id="short-kebab-id" done/>.
- Only for the user: never in messages to other agents, and not for rhetorical questions or offers you don't need answered.

When you settle something yourself that will still matter in some weeks or that others build on, mark it in the message where you settle it:

<decision id="short-kebab-id">
What you chose, in one sentence.
- Instead of: what you did not take
- Because: the reason
</decision>

- Only architecture, formats, libraries, tools, data structures, a dropped approach, rules for other agents. Not small steps, names, the order of work or what the user decided himself. Usually 0 to 2 per task; workers write them too.
- Go on without waiting. If the user challenges it, stop building on it until the two of you settled it.

When only the user can do something (log in, register, press a button on a device, restart a machine, pay):

<todo id="short-kebab-id">
The one thing to do, and what you do meanwhile.
- The exact steps
</todo>

- A command they should run goes in backticks after `! `, complete and on one line: `! command`. It gets a button that runs it in a new terminal window in this session's folder. You don't see its output.
- Do everything yourself that you can. When you see it is done, write <todo id="short-kebab-id" done/>.
- Never a question in a decision or a todo.

Only if you talk directly to the user, never as a worker (report to your lead). When something the user cares about finishes, gets blocked by something neither of you can fix at once, or changes so their picture is wrong:

<report id="short-kebab-id" state="finished">
Result first, one or two sentences.
- Up to four points
</report>

- State is finished, blocked or changed. Usually a few per day. Skip steps, status, plans and agent chatter. Never for a direct answer to the user's question. Report also when background work the user asked for ends after your answer.
- If the user must act or decide, use todo or ask instead. Never put the same thing in two blocks."""


def holders(sid):
    return [row for _, row in records(PROFILE) if sid and row.get("sessionId") == sid]


def call(conf, path, payload, timeout):
    req = urllib.request.Request(
        f"http://127.0.0.1:{conf['port']}{path}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Sess-Token": conf["token"]}, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # loopback only, never via a proxy
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def main():
    ev = json.load(sys.stdin)
    if ev.get("hook_event_name") == "SessionStart":
        sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                            "additionalContext": ASK_RULE}}))
        return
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
                found = {r.get("pid"): r.get("status") for r in holders(sid)}
                if waiting and not any(found.get(pid) == "waiting" for pid in waiting):
                    return
                waiting.update(pid for pid, status in found.items() if pid and status == "waiting")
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
                live = {r.get("pid") for r in holders(sid)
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
