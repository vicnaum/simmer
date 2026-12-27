"""Claude's safeguards moved a session to a weaker model: end that turn at a safe moment, go back to the model the
user chose, and carry on. Flagged again before it could answer, or a fourth time in a short time, it stays stopped.

Nothing here touches the conversation file, the flag's record or the request that was flagged."""
import mmap
import os
import re
import time

import actions
import fastjson
import transcript

PATH = os.path.join(actions.SESS, "model-returns.json")
WINDOW = 30 * 60            # flags within this time of a return count as the same trouble
FRESH = 30 * 60             # older switches are left to the user: the session may be long done
STOP_AGAIN = 5              # seconds before a stop that didn't work is tried again
HOLD_AT = 3                 # after this many returns over the same trouble, stop switching back: leave it stopped on
                            # the weaker model for the user (each return can be flagged again, and that risks a block)
CHOOSE_AGAIN = 30           # and a model change, which an open dialog or a draft can hold up
_FLAG = b'"subtype":"model_refusal_fallback"'


def _records(path, start, end=None):
    with open(path, "rb") as f:
        f.seek(start)
        for raw in f:
            if end is not None and f.tell() > end or not raw.endswith(b"\n"):
                return
            try:
                record = fastjson.loads(raw)
            except ValueError:
                continue
            if isinstance(record, dict) and not record.get("isSidechain"):
                yield record


def _flag_at(path, at):
    """Where the record of the switch made at this time starts and ends."""
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        found = data.rfind(_FLAG)
        while found >= 0:
            start = data.rfind(b"\n", 0, found) + 1
            end = data.find(b"\n", found) + 1 or len(data)
            try:
                record = fastjson.loads(data[start:end])
            except ValueError:
                record = None
            if isinstance(record, dict) and record.get("type") == "system" and record.get("timestamp") == at:
                return start, end
            found = data.rfind(_FLAG, 0, start)
    return None


def _blocks(record, kind):
    content = (record.get("message") or {}).get("content")
    return [b for b in content if isinstance(b, dict) and b.get("type") == kind] if isinstance(content, list) else []


def _name(tool):
    given = tool.get("input") or {}
    text = given.get("description") or given.get("file_path") or given.get("command") or given.get("pattern") or ""
    return (tool.get("name", "tool") + (": " + " ".join(str(text).split())[:100] if text else "")).replace("`", "'")


def work_since(path, at, model):
    """What the weaker model did after the switch: {"steps", "commands", "files", "running"}. running: a tool of its
    last answer has no result yet, so stopping now could cut a command or an edit in half."""
    place = _flag_at(path, at)
    steps, commands, files, waiting = set(), 0, [], set()
    for record in _records(path, place[1]) if place else ():
        if record.get("type") == "assistant" and (record.get("message") or {}).get("model") == model:
            steps.add(record["message"].get("id"))
            for tool in _blocks(record, "tool_use"):
                waiting.add(tool.get("id"))
                commands += tool.get("name") == "Bash"
                file = (tool.get("input") or {}).get("file_path") or (tool.get("input") or {}).get("notebook_path")
                if tool.get("name") in ("Edit", "Write", "NotebookEdit") and file and file not in files:
                    files.append(file)
        for result in _blocks(record, "tool_result"):
            waiting.discard(result.get("tool_use_id"))
    return {"steps": len(steps), "commands": commands, "files": files, "running": bool(waiting)}


def read_before(path, at):
    """The tools whose results were the last thing the session read before the flag."""
    place = _flag_at(path, at)
    if not place:
        return []
    tools, read = {}, []
    start = max(0, place[0] - 4_000_000)
    for record in _records(path, start, place[0]):
        if used := _blocks(record, "tool_use"):
            if read:
                tools, read = {}, []
            tools.update((t.get("id"), _name(t)) for t in used)
        read += [tools[r["tool_use_id"]] for r in _blocks(record, "tool_result") if r.get("tool_use_id") in tools]
    return read


def label(model):
    m = re.match(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2})(?!\d))?", model or "")
    return f"{m[1].capitalize()} {m[2]}{'.' + m[3] if m[3] else ''}" if m else model or "another model"


def message(entry, work, read, number):
    """What the session is told when it is back. number: how many returns this makes within WINDOW."""
    weak, strong = label(entry["to"]), label(entry["from"])
    if work["steps"]:
        did = [f"{work['steps']} step" + "s" * (work["steps"] != 1)]
        if work["commands"]:
            did.append(f"{work['commands']} command" + "s" * (work["commands"] != 1))
        text = f"[Simmer] You are back on {strong}. {weak} did {', '.join(did)}"
        text += (f" and changed {', '.join(work['files'][:10])}" + (" and more" if len(work["files"]) > 10 else "")
                 if work["files"] else "")
        text += (" in between. Check that work, and anything it told the user or other agents, before you build on it. "
                 "Then carry on where you were.")
    else:
        text = f"[Simmer] You are back on {strong}. Carry on where you were."
    if number == 2 and read:
        text += (" Just before the change you read: " + "; ".join(read[:6]) + ". Open it again only if the work needs it.")
    if number > 2:
        text += (" The model has now changed several times over the same subject. Give that part, described as it is, to "
                 "another agent, for example a Codex worker, and do the rest yourself. Tell the user in one sentence.")
    return text


def answered_between(path, entry):
    """Whether the stronger model got an answer out after this switch (one the safeguards withdrew doesn't count)."""
    place = _flag_at(path, entry["at"])
    answers, withdrawn = set(), set()
    for record in _records(path, place[1]) if place else ():
        if record.get("subtype") == "model_refusal_fallback":
            withdrawn.update(record.get("retractedMessageUuids") or [])
        elif record.get("type") == "assistant" and (record.get("message") or {}).get("model") == entry["from"].split("[")[0]:
            answers.add(record.get("uuid"))
    return bool(answers - withdrawn)


_SENDER = re.compile(r"\] (\S+) → you\b")


def failed_since(path, at, model):
    """The message at which the stronger model stopped getting answers out: {"uuid", "from": [agents]}. None if
    anything was done after it, or the user wrote one of the messages: then going back would lose something."""
    place = _flag_at(path, at)
    if not place:
        return None
    records = list(_records(path, max(0, place[0] - 4_000_000)))
    withdrawn = {u for r in records for u in r.get("retractedMessageUuids") or []}
    first, senders = None, []
    for record in records:
        if record.get("uuid") in withdrawn:
            continue
        message = record.get("message") or {}
        if record.get("type") == "assistant":
            if message.get("model") == model.split("[")[0]:
                first, senders = None, []
            elif _blocks(record, "tool_use"):
                first, senders = False, []      # the weaker model did something: keep the record of it
        elif record.get("type") == "user" and first is not False and not _blocks(record, "tool_result"):
            text = transcript.text_of(message.get("content"))
            if text.startswith("[Simmer] ") or transcript.command_output(record) is not None or "<command-name>" in text \
                    or "<local-command-caveat>" in text or "stopped by a safety classifier" in text:
                continue
            if transcript.human_input(record):
                first = False
                continue
            first = first or record.get("uuid")
            senders += [s for s in _SENDER.findall(text) if s not in senders]
    return {"uuid": first, "from": senders} if first else None


def chosen_since(path, at):
    """The text of the last "Set model to ..." after the switch."""
    place = _flag_at(path, at)
    chosen = None
    for record in _records(path, place[1]) if place else ():
        out = str(transcript.command_output(record) or "")
        if "Set model to" in out:
            chosen = out
    return chosen


def users_model(path):
    """The model to wake a session on when its last answer came from the one the safeguards chose: the user's.
    None if the last switch is over or the user picked another model since."""
    try:
        return _users_model(path)
    except OSError:     # waking a session never fails over this
        return None


def _users_model(path):
    with open(path, "rb") as f:
        try:
            data = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:      # an empty file
            return None
        with data:
            found = data.rfind(_FLAG)
            while found >= 0:
                start = data.rfind(b"\n", 0, found) + 1
                try:
                    flag = fastjson.loads(data[start:data.find(b"\n", found) + 1 or len(data)])
                except ValueError:
                    flag = None
                if isinstance(flag, dict) and flag.get("type") == "system" and not flag.get("isSidechain"):
                    break
                found = data.rfind(_FLAG, 0, start)
            else:
                return None
    strong, weak = flag.get("originalModel"), flag.get("fallbackModel")
    chosen = None
    for record in _records(path, start):
        model = (record.get("message") or {}).get("model") or "" if record.get("type") == "assistant" else ""
        if model.startswith("claude-") and model != weak:
            return None
        out = str(transcript.command_output(record) or "")
        if "Set model to" in out:
            chosen = out
    return strong if strong and (chosen is None or label(strong) in chosen) else None


class Returner:
    """One per server. The actions come from server.py: turn_running(sid), choose_model(sid, model),
    stop(sid), tell(sid, text) and go_back(sid, uuid): take that message and what follows out of the conversation."""

    def __init__(self, turn_running, choose_model, stop, tell, go_back, path=PATH):
        self.turn_running, self.choose_model, self.stop, self.tell = turn_running, choose_model, stop, tell
        self.path, self.stopped, self.chosen = path, {}, {}
        self.go_back = go_back

    def entry(self, sid):
        try:
            with open(self.path) as f:
                return (fastjson.loads(f.read()) or {}).get(sid)
        except (OSError, ValueError):
            return None

    def save(self, sid, entry, now):
        with actions.edit_json(self.path, {}) as saved:
            saved[sid] = entry
            for old in [k for k, v in saved.items() if now - v.get("seen", now) > 86400]:
                del saved[old]

    def step(self, sid, path, now=None):
        now = time.time() if now is None else now
        switch = transcript.model_fallback(path)
        entry = self.entry(sid)
        if switch:
            if not entry or entry["at"] != switch["at"]:
                if not switch["from"] or now - _seconds(switch["at"]) > FRESH:
                    return
                recent = [t for t in (entry or {}).get("returns", []) if now - t < WINDOW]
                # Flagged again before it could answer: another "carry on" would only be flagged too.
                stuck = bool(recent) and not answered_between(path, entry)
                # After HOLD_AT returns over the same trouble, don't switch back again: leave it stopped on the
                # weaker model for the user. Sticky, so later flags on the same session stay held.
                held = (entry or {}).get("state") == "held" or len(recent) >= HOLD_AT
                entry = {**switch, "returns": recent, "state": "held" if held else "leaving", "stuck": stuck,
                         "seen": now, "went_back": stuck and bool((self.entry(sid) or {}).get("went_back"))}
                self.save(sid, entry, now)
            if entry["state"] == "held":
                self._stop_once(sid, path, switch, now)      # don't work on the weaker model, and don't switch back
                return
            if entry["state"] != "leaving":
                return
            if now - self.chosen.get(sid, (None, 0))[1] >= CHOOSE_AGAIN or self.chosen[sid][0] != switch["at"]:
                self.chosen[sid] = switch["at"], now
                self.choose_model(sid, switch["from"])      # waits for the prompt, then goes before queued messages
            self._stop_once(sid, path, switch, now)
        elif entry and entry["state"] == "leaving":
            chosen = chosen_since(path, entry["at"])
            back = chosen is None or label(entry["from"]) in chosen     # None: the stronger model answered already
            returns = entry["returns"] + [now] if back else entry["returns"]
            state = "stopped" if back and (entry.get("stuck") or len(returns) > 3) else "back" if back else "left"
            self.save(sid, {**entry, "returns": returns, "state": state, "seen": now}, now)
            if state == "back":
                work = work_since(path, entry["at"], entry["to"])
                self.tell(sid, message(entry, work, read_before(path, entry["at"]), len(returns)))

        elif entry and entry["state"] == "stopped" and not entry.get("went_back") and now - entry["seen"] < FRESH:
            if self.turn_running(sid) or answered_between(path, entry):
                return
            self.save(sid, {**entry, "went_back": True}, now)       # once, whatever comes of it
            found = failed_since(path, entry["at"], entry["from"])
            if found and self.go_back(sid, found["uuid"]):
                self.save(sid, {**entry, "went_back": True, "state": "back"}, now)
                who = " from " + ", ".join(found["from"]) if found["from"] else ""
                self.tell(sid, f"[Simmer] You are back on {label(entry['from'])}. You couldn't answer the last messages{who}, "
                               "so they were taken out of this conversation, and nothing else was. If you need what was "
                               "in them, ask for the result only. Carry on where you were.")

    def _stop_once(self, sid, path, switch, now):
        """Stop the running turn on the weaker model, but never while one of its tool calls is still going."""
        if self.turn_running(sid) and now - self.stopped.get(sid, 0) >= STOP_AGAIN:
            if not work_since(path, switch["at"], switch["to"])["running"]:
                self.stopped[sid] = now
                self.stop(sid)

    def held(self, sid, path):
        """Flagged past the cap: stopped on the weaker model, waiting for the user until the stronger model answers."""
        entry = self.entry(sid)
        if not entry or entry.get("state") != "held":
            return False
        return not answered_between(path, entry)

    def gave_up(self, sid, path):
        """The session went back, but stays stopped: it kept being flagged and nothing answered since."""
        entry = self.entry(sid)
        if not entry or entry["state"] != "stopped":
            return False
        return not answered_between(path, entry)


def _seconds(at):
    from datetime import datetime
    try:
        return datetime.fromisoformat((at or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0
