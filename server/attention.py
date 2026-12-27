"""Small main-thread events for the sidebar, collected alongside cards. Never store prompt text."""
import json

import transcript

RULE = "[sess reports v1]"
ENDS = ("end_turn", "stop_sequence", "max_tokens")


def _rule(attachment):
    """Only SessionStart context, never a quote of the rule in the conversation or tool output."""
    if attachment.get("hookEvent") != "SessionStart":
        return None
    kind = attachment.get("type")
    if kind == "hook_additional_context":
        content = attachment.get("content")
        texts = content if isinstance(content, list) else [content]
        if any(isinstance(t, str) and t.startswith(RULE) for t in texts):
            return "rule"
        if any(isinstance(t, str) and t.startswith(("sess shows questions", "How to ask the user")) for t in texts):
            return "legacy"
    if "sess_hook.py" in str(attachment.get("command", "")):
        if kind == "hook_success" and attachment.get("exitCode", 0) == 0:
            try:
                output = json.loads(attachment.get("stdout") or "{}")["hookSpecificOutput"]
                if output["hookEventName"] == "SessionStart" and output["additionalContext"].startswith(RULE):
                    return "rule"
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
        return "legacy"
    return None


def _source(record, content):
    text = transcript.PEER_PREFIX.sub("", transcript.text_of(content).lstrip())
    origin, turn = transcript.origin_kind(record), record.get("turnOrigin")
    # Keepalive uses the same peer transport as agent mail.
    if text.startswith(("[agent-chat keepalive]", "watchdog:")):
        return "maintenance"
    if origin == "peer" or turn == "peer":
        return "mail"
    if origin == "task-notification" or turn == "task_notification" or (
            not origin and record.get("promptSource") not in ("typed", "queued") and text.startswith("<task-notification>")):
        return "task"
    return None


def event(r):
    if not isinstance(r, dict) or r.get("isSidechain"):
        return None
    kind = r.get("type")
    if kind == "attachment":
        a = r.get("attachment") or {}
        if a.get("type") == "queued_command":
            # A queued attachment was absorbed into a running turn. It can
            # add mail or a human prompt, but cannot start a task turn.
            source = _source(a, a.get("prompt"))
            if source:
                return "mail" if source == "mail" else None
            if transcript.spoken_text(r):
                return "human"
        return _rule(a)
    if kind == "user":
        content = (r.get("message") or {}).get("content")
        if r.get("isCompactSummary") or (isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in content)):
            return None
        if source := _source(r, content):
            return source
        if transcript._has_human_prompt(r, False):
            return "human"
        if r.get("turnOrigin") == "human" and (inp := transcript.human_input(r)):
            if not transcript._automated_prompt(inp[0], False):
                return "human"
        if transcript.text_of(content).startswith("[Request interrupted"):
            return "cancel"
    if kind == "assistant":
        message = r.get("message") or {}
        if r.get("isApiErrorMessage"):
            return "cancel"
        if message.get("model") != "<synthetic>" and message.get("stop_reason") in ENDS:
            return "end"
    return None


def preceding_prompt(path, end):
    """Carry the open turn and any mail since the last human across the first rule marker."""
    pending = []
    ended = False
    with open(path, "rb") as f:
        while end:
            start = transcript._line_boundary(f, max(0, end - 65536))
            for pos, record in reversed(transcript._parse(f, start, end)):
                kind = event(record)
                if kind in ("end", "cancel"):
                    ended = True
                elif kind in ("human", "mail", "task", "maintenance"):
                    if not ended or kind == "mail":
                        pending.append([pos, transcript._epoch(record.get("timestamp")) or 0, kind])
                    if kind == "human" or (ended and kind == "mail"):
                        return pending[::-1]
            end = start
    return pending[::-1]


def summary(turns, dead):
    # A peer or a task can inject work while the user's answer is in progress.
    # Only an actual turn boundary consumes that prompt. Keep the last answer
    # even if a dozen unrelated turns have since completed.
    rule = answer = work = 0
    pending = None
    coordinating = False
    for pos, ts, kind in turns:
        if pos in dead:
            continue
        if kind == "rule":
            rule = ts
        elif kind == "legacy":
            rule = 0
        elif kind == "human":
            pending = "human"
            coordinating = False
        elif kind == "mail":
            coordinating = True
        elif kind in ("task", "maintenance"):
            pending = pending or kind
        elif kind == "cancel":
            pending = None
        elif kind == "end":
            if pending == "human" or (pending == "task" and not coordinating):
                answer = ts
            work = ts
            pending = None
    return dict(rule=rule, answer=answer, work=work)
