"""Find question, decision, report and todo blocks outside code. See hooks/sess_hook.py."""
import re

# A fence may be indented (in a list) and may still be open. Four spaces or a tab make code too.
_CODE = re.compile(r"^[ \t]*(?P<f>`{3,}(?=[^`\n]*$)|~{3,}).*?(?:^[ \t]*(?P=f)[`~]*[ \t]*$|\Z)"
                   r"|^(?: {4}| {0,3}\t)[^\n]*"
                   r"|(?<!`)(?P<t>`+)(?!`)[^\n]*?(?<!`)(?P=t)(?!`)", re.M | re.S)
_KINDS = r"ask|todo|decision|report"
# A normal block must start a line. A done tag may instead end one.
_TAG = re.compile(
    rf"""(?P<start>^[ \t]*)?<(?P<kind>{_KINDS})[ \t]+id[ \t]*=[ \t]*["']?(?P<id>[A-Za-z0-9][\w.-]{{0,63}})["']?[ \t]*"""
    r"""(?:state[ \t]*=[ \t]*(?:["'](?P<state>[^"'\n>]*)["']|(?P<bare>[^ \t>]+))[ \t]*)?"""
    rf"(?:(?(start)>(?P<body>(?:(?!<(?:{_KINDS})\b).)*?)</(?P=kind)>|(?!))"
    r"|done[ \t]*(?:/>|>[ \t]*</(?P=kind)>)(?(start)|(?=[ \t]*$)))", re.M | re.S)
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
    if not any(tag in text for tag in ("<ask", "<todo", "<decision", "<report")):
        return None
    # Code is blanked at the same length, so a block found in the rest keeps its place in the real text.
    plain = _CODE.sub(lambda m: re.sub(r"[^\n]", "\0", m[0]), text)
    out, at = [], 0
    for m in _TAG.finditer(plain):
        iid, kind = m["id"], m["kind"]
        state = m["state"] if m["state"] is not None else m["bare"]
        if iid == EXAMPLE or (kind != "report" and state is not None) or (kind == "report" and m["body"] is None):
            continue
        if m["body"] is None:
            part = {"id": iid, "done": True}
        else:
            body = text[m.start("body"):m.end("body")]
            # Steps and reasons are ordinary Markdown, not selectable answers.
            question, options = _question(body) if kind == "ask" else (body.strip(), [])
            if not re.search(r"\w", question):
                continue
            part = {"id": iid, "question": question, "options": options}
        if kind == "report":
            part["state"] = state if state in ("finished", "blocked") else "changed"
        if kind != "ask":  # missing kind is a legacy question
            part["kind"] = kind
        if text[at:m.start()].strip():
            out.append(text[at:m.start()])
        out.append(part)
        at = m.end()
    if not out:
        return None
    if text[at:].strip():
        out.append(text[at:])
    return out
