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


def event(r):
    if not isinstance(r, dict) or r.get("isSidechain"):
        return None
    kind = r.get("type")
    if kind == "attachment":
        a = r.get("attachment") or {}
        if a.get("type") == "queued_command":
            if transcript.spoken_text(r):
                return "human"
        return _rule(a)
    if kind == "user":
        if transcript._has_human_prompt(r, False):
            return "human"
        if r.get("turnOrigin") == "human" and (inp := transcript.human_input(r)):
            if not transcript._automated_prompt(inp[0], False):
                return "human"
        if transcript.text_of((r.get("message") or {}).get("content")).startswith("[Request interrupted"):
            return "cancel"
    if kind == "assistant":
        message = r.get("message") or {}
        if r.get("isApiErrorMessage"):
            return "cancel"
        if message.get("model") != "<synthetic>" and message.get("stop_reason") in ENDS:
            return "end"
    return None


def preceding_prompt(path, end):
    """The first prompt can precede its SessionStart attachment, even in an earlier scan."""
    with open(path, "rb") as f:
        while end:
            start = transcript._line_boundary(f, max(0, end - 65536))
            for pos, record in reversed(transcript._parse(f, start, end)):
                kind = event(record)
                if kind in ("end", "cancel"):
                    return []
                if kind == "human":
                    return [[pos, transcript._epoch(record.get("timestamp")) or 0, kind]]
            end = start
    return []


def summary(turns, dead):
    # A peer or a task can inject work while the user's answer is in progress.
    # Only an actual turn boundary consumes that prompt. Keep the last answer
    # even if a dozen unrelated turns have since completed.
    rule = answer = work = 0
    pending = False
    for pos, ts, kind in turns:
        if pos in dead:
            continue
        if kind == "rule":
            rule = ts
        elif kind == "legacy":
            rule = 0
        elif kind == "human":
            pending = True
        elif kind == "cancel":
            pending = False
        elif kind == "end":
            if pending:
                answer = ts
            work = ts
            pending = False
    return dict(rule=rule, answer=answer, work=work)
