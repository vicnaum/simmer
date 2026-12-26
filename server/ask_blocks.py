"""Find the <ask> blocks an agent writes to put a question to the user (the rule is in hooks/sess_hook.py).

Conversations also talk about this tag, so a block counts only when it starts a line, is closed, holds a question
and is outside code."""
import re

# A fence may be indented (in a list) and may still be open. Four spaces or a tab make code too.
_CODE = re.compile(r"^[ \t]*(?P<f>`{3,}(?=[^`\n]*$)|~{3,}).*?(?:^[ \t]*(?P=f)[`~]*[ \t]*$|\Z)"
                   r"|^(?: {4}| {0,3}\t)[^\n]*"
                   r"|(?<!`)(?P<t>`+)(?!`)[^\n]*?(?<!`)(?P=t)(?!`)", re.M | re.S)
_OPEN = r"""<ask[ \t]+id[ \t]*=[ \t]*["']?([A-Za-z0-9][\w.-]{0,63})["']?[ \t]*"""
_DONE = _OPEN + r"done[ \t]*(?:/>|>[ \t]*</ask>)"
_TAG = re.compile(rf"^[ \t]*{_OPEN}>((?:(?!<ask\b).)*?)</ask>|^[ \t]*{_DONE}|{_DONE}(?=[ \t]*$)", re.M | re.S)
_ITEM = re.compile(r"[ \t]{0,3}(?:[-*•]|\d+[.)])[ \t]+(\S.*)")
EXAMPLE = "short-kebab-id"      # the rule's own example, when an agent quotes it


def _option(text):
    label, _, note = re.sub(r"\*\*(.+?):\*\*", r"**\1**:", text).partition(": ")
    return {"label": label.strip().rstrip(":").strip("*` "), "note": re.sub(r"`|\*\*", "", note).strip()}


def _question(body):
    question, options, inside = [], [], False
    for line in body.strip().splitlines():
        if item := _ITEM.match(line):
            options.append(item[1])
            inside = True
        elif inside and line.strip() and line[0] in " \t":
            options[-1] += " " + line.strip()
        else:
            inside = inside and not line.strip()
            question.append(line.rstrip())
    question = "\n".join(question).strip()
    if not question:            # a list with nothing above it is the question itself
        return body.strip(), []
    return question, [_option(o) for o in options]


def parts(text):
    """The text cut at its blocks: strings, {id, question, options} and {id, done}. None when it has no block."""
    if "<ask" not in text:
        return None
    # Code is blanked at the same length, so a block found in the rest keeps its place in the real text.
    plain = _CODE.sub(lambda m: re.sub(r"[^\n]", "\0", m[0]), text)
    out, at = [], 0
    for m in _TAG.finditer(plain):
        iid = m[1] or m[3] or m[4]
        if iid == EXAMPLE:
            continue
        if m[2] is None:
            part = {"id": iid, "done": True}
        else:
            question, options = _question(text[m.start(2):m.end(2)])
            if not re.search(r"\w", question):
                continue
            part = {"id": iid, "question": question, "options": options}
        if text[at:m.start()].strip():
            out.append(text[at:m.start()])
        out.append(part)
        at = m.end()
    if not out:
        return None
    if text[at:].strip():
        out.append(text[at:])
    return out
