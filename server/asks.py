"""Questions, decisions, reports and todos (see ask_blocks), kept per branch in ~/.claude/sess/asks.json.

The conversation file says what was asked; this store says what became of it, so it survives a slim, a distill and an
account move: {since, branches: {branch key: {lineage, asks: {id: record}}}}. A record holds the question, where it
stands (sid, pos, ts), and status open | done | notneeded | hidden | answered since `at`.

An answer is a message on its way: `message` is its outbox id until it is delivered. While that message is missing,
failed or cancelled the question counts as open again, with the answer still in the record, so no answer is lost."""
import json
import os
import re
import threading
import time
from contextlib import contextmanager

import actions
import ask_blocks
import attention
import fastjson
import outbox
import transcript

PATH = os.path.join(actions.SESS, "asks.json")
SEEN = os.path.join(actions.SESS, "asks-seen.json")
STATUSES = ("open", "done", "notneeded", "hidden")
BLOCK = re.compile(rb"<(?:ask|decision|todo|report)(?: |\\t)")
TURN = re.compile(rb'SessionStart|"promptSource"|"turnOrigin"|"origin"|"queued_command"|"isApiErrorMessage"|'
                  rb'<task-notification>|\[Request interrupted|"stop_reason"\s*:\s*"(?:end_turn|stop_sequence|max_tokens)"')
SEEN_VERSION = 4  # earlier offsets skipped task and agent mail events
INFO_LIFETIME = 3 * 86400
CHUNK = 8 * 1024 * 1024
SETTLED_SHOWN = 30

_files = {}             # path -> what was read from it so far (see _read)
_merged = {}            # branch key -> the file state its records were last compared with
_store = (None, {})     # (mtime, parsed asks.json)
_files_lock = threading.Lock()


def load():
    global _store
    try:
        stamp = os.stat(PATH).st_mtime_ns
        if _store[0] != stamp:
            with open(PATH) as f:
                _store = stamp, json.load(f)
    except (OSError, ValueError):
        return {}
    return _store[1]


@contextmanager
def _edit():
    with actions.edit_json(PATH, {}) as data:
        data.setdefault("since", time.time())   # conversations older than this can't hold questions
        data.setdefault("branches", {})
        yield data


def _read(path, codex=False):
    """Every block in the main conversation: [pos, ts, part], read incrementally. `dead` are positions a rewind dropped."""
    st = os.stat(path)
    identity = [st.st_dev, st.st_ino, transcript._rewrites.get(path, 0)]
    state = [identity, st.st_size, st.st_mtime_ns]
    old = _files.get(path)
    if old and old["state"] == state:
        return old
    if codex and path.endswith(".zst"):
        # The catalog can keep the original .jsonl name after compression.
        if transcript.zstd is None:
            raise OSError("Compressed rollout is unavailable")
        found, offset = [], 0
        try:
            with transcript.zstd.open(path, "rb") as stream:
                for raw in stream:
                    if BLOCK.search(raw):
                        found.extend(_blocks(raw, offset, True))
                    offset += len(raw)
        except (transcript.zstd.ZstdError, EOFError) as error:
            raise OSError("Damaged compressed rollout") from error
        entry = {"state": state, "offset": offset, "found": found, "dead": [], "turns": [], "attention": {}}
        with _files_lock:
            _files[path] = entry
        return entry
    if old and old["state"][0] == identity and old["offset"] <= st.st_size:
        offset, found, turns = old["offset"], list(old["found"]), list(old["turns"])
    else:
        offset, found, turns = 0, [], []
    with open(path, "rb") as f:
        f.seek(offset)
        rest = b""
        while chunk := f.read(min(CHUNK, st.st_size - offset - len(rest))):
            data = rest + chunk
            end = data.rfind(b"\n") + 1         # only whole records
            stop = 0
            while match := BLOCK.search(data, stop, end):
                at = match.start()
                start, stop = data.rfind(b"\n", 0, at) + 1, data.find(b"\n", at) + 1
                found += _blocks(data[start:stop], offset + start, codex)
            # Before the first rule marker, old transcripts only need the cheap card scan.
            stop = -1 if codex else 0 if turns else data.find(attention.RULE.encode(), 0, end)
            if stop >= 0:
                stop = data.rfind(b"\n", 0, stop) + 1
                while match := TURN.search(data, stop, end):
                    start = data.rfind(b"\n", 0, match.start()) + 1
                    stop = data.find(b"\n", match.start()) + 1
                    try:
                        record = fastjson.loads(data[start:stop])
                    except ValueError:
                        continue
                    if event := attention.event(record):
                        if not turns:
                            if event != "rule":
                                continue
                            turns = attention.preceding_prompt(path, offset + start)
                        turns.append([offset + start, transcript._epoch(record.get("timestamp")) or 0, event])
            offset += end
            rest = data[end:]
    dead = ()
    if not codex and (found or turns):
        chain = transcript._active_chain(path, (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
        dead = [pos for pos, _, _ in found + turns if chain and pos in chain.dead]
    entry = {"state": state, "offset": offset, "found": found, "dead": dead, "turns": turns,
             "attention": attention.summary(turns, set(dead))}
    with _files_lock:
        _files[path] = entry
    return entry


def _blocks(raw, pos, codex=False):
    try:
        record = fastjson.loads(raw)
    except ValueError:
        return []
    if codex:
        # event_msg mirrors the same answer. Only use the canonical response item.
        if not isinstance(record, dict) or record.get("type") != "response_item":
            return []
        item = record.get("payload")
        if not isinstance(item, dict) or item.get("type") != "message" or item.get("role") != "assistant":
            return []
        content, kind = item.get("content"), "output_text"
    else:
        if not isinstance(record, dict) or record.get("type") != "assistant" or record.get("isSidechain") \
                or record.get("isApiErrorMessage"):
            return []
        content, kind = (record.get("message") or {}).get("content"), "text"
    if not isinstance(content, list):
        return []
    texts = [b["text"] for b in content if isinstance(b, dict) and b.get("type") == kind and isinstance(b.get("text"), str)]
    ts = transcript._epoch(record.get("timestamp")) or 0
    return [[pos, ts, part] for text in texts for part in ask_blocks.parts(text) or () if isinstance(part, dict)]


def save_seen():
    """What was read from each conversation, so a restart doesn't read gigabytes again."""
    with _files_lock:
        files = {path: entry for path, entry in _files.items() if entry["state"][0][2] == 0 and os.path.exists(path)}
    actions.atomic_json(SEEN, {"version": SEEN_VERSION, "files": files}, mode=0o600)


def load_seen():
    try:
        with open(SEEN) as f:
            cache = json.load(f)
            if isinstance(cache, dict) and cache.get("version") == SEEN_VERSION:
                _files.update(cache["files"])
    except (OSError, ValueError):
        pass


def collect(rows):
    """Bring the store up to date with the conversations. rows: (key, lineage, sid, path, rewound_from, own_since)."""
    data = load()
    if not data:
        with _edit():
            pass
        data = load()
    since, branches = data.get("since", 0), data.get("branches", {})
    changes, updates = [], {}
    for key, lineage, sid, path, rewound_from, own_since in rows:
        try:
            codex = sid.startswith("codex:")
            if codex:
                path = os.fspath(path)
                if path.endswith(".jsonl") and not os.path.exists(path):
                    path += ".zst"
            if path not in _files and os.stat(path).st_mtime < since:
                continue
            entry = _read(path, codex=codex)
        except OSError:
            continue
        info = entry["attention"]
        if info.get("rule") and info["rule"] >= own_since:
            updates[key] = info
        mark = path, entry["state"]
        if _merged.get(key) == mark:
            continue
        if entry["found"] or key in branches:
            changes.append((key, lineage, sid, entry, rewound_from, own_since, mark))
        else:
            _merged[key] = mark
    states = _message_states(branches)
    finished = [iid for iid, state in states.items() if state in outbox.FINISHED]
    if not changes and not finished:
        return updates
    with _edit() as data:
        for key, lineage, sid, entry, rewound_from, own_since, mark in changes:
            siblings = [b["asks"] for k, b in data["branches"].items() if k != key and b.get("lineage") == lineage]
            branch = data["branches"].get(key) or {"lineage": lineage, "asks": {}}
            branch["lineage"] = lineage
            _merge(branch["asks"], siblings, sid, entry, rewound_from, own_since)
            if branch["asks"]:
                data["branches"][key] = branch
            _merged[key] = mark
        for branch in data["branches"].values():
            for rec in branch["asks"].values():
                if rec.get("message") in finished:
                    del rec["message"]
                    rec["told"] = True
    return updates


def _merge(records, siblings, sid, entry, rewound_from, own_since):
    asked, closed, dropped = {}, {}, {}
    for pos, ts, part in entry["found"]:
        # A colon cannot occur in a block id. Keep existing ask keys unchanged.
        iid = part["kind"] + ":" + part["id"] if part.get("kind") else part["id"]
        if ts < own_since:
            continue
        if pos in entry["dead"]:
            dropped.setdefault(iid, []).append((ts, part))
        elif part.get("done"):
            closed[iid] = ts
        else:
            asked[iid] = pos, ts, part
            closed.pop(iid, None)
    for iid, (pos, ts, part) in asked.items():
        body = {k: v for k, v in part.items() if k != "id"}
        rec = records.get(iid)
        if rec is None:
            rec = records[iid] = {**body, "ts": ts, "status": "open", "at": ts}
            # A line that split off its original: what was settled there is settled here.
            for other in siblings:
                old = other.get(iid)
                if old and part.get("kind") == "report" and ts != old["ts"]:
                    continue
                if old and old["status"] != "open" and _same(old, body):
                    rec.update({k: v for k, v in old.items() if k not in ("sid", "pos", "message")})
        elif part.get("kind") == "report" and ts > rec["ts"]:
            # Even an identical update with the same id is a new report.
            _set(rec, "open", ts)
            rec.pop("answer", None)
            rec.update(body)
        elif not _same(rec, body):
            rewound = any(_same(rec, d) for _, d in dropped.get(iid, ()))
            if ts < rec["ts"] and not rewound:
                continue
            # The same time with other words: the message was corrected in Edit mode, which asks nothing new.
            if rec["status"] != "open" and (ts > max(rec["at"], rec["ts"]) or rewound):
                _set(rec, "open", ts)
                rec.pop("answer", None)
            rec.update(body)
        elif rec["status"] != "open" and ts > rec["at"] and any(
                at == rec["ts"] and not d.get("done") for at, d in dropped.get(iid, ())):
            # What the user settled was taken back by a rewind, and the agent asks again.
            _set(rec, "open", ts)
            rec.pop("answer", None)
        elif (rec["status"] == "done" and rec.get("by") == "agent" and iid not in closed
              and any(d.get("done") for _, d in dropped.get(iid, ()))):
            _set(rec, "open", ts)
        rec.update(sid=sid, pos=pos, ts=ts)
    for iid, ts in closed.items():
        rec = records.get(iid)
        if rec and rec["status"] == "open" and ts >= rec["at"]:
            _set(rec, "done", ts, by="agent")
    # An open question missing from the file was distilled away and stays, unless a rewind took it back.
    for iid in [i for i, r in records.items() if r["status"] == "open" and i not in asked]:
        if iid in dropped or (rewound_from and records[iid]["sid"] == rewound_from):
            del records[iid]


def _same(rec, part):
    return all(rec.get(k) == part.get(k) for k in ("question", "options", "state"))


def _set(rec, status, at, by=None):
    rec.update(status=status, at=at)
    for key in ("message", "told", "by"):
        rec.pop(key, None)
    if by:
        rec["by"] = by


def _message_states(branches):
    """Outbox state of the messages that carry answers and aren't known to have arrived."""
    wanted = {r["message"] for b in branches.values() for r in b["asks"].values() if r.get("message")}
    if not wanted:
        return {}
    return {i["id"]: i["state"] for items in outbox.load().values() for i in items if i["id"] in wanted}


def rows():
    """For the page: branch key -> its questions, open ones and the latest settled, oldest first."""
    branches = load().get("branches", {})
    states = _message_states(branches)
    out = {}
    now = time.time()
    for key, branch in branches.items():
        shown = []
        for iid, rec in branch["asks"].items():
            row = {k: rec[k] for k in ("kind", "state", "question", "options", "status", "answer", "sid", "pos", "ts", "message", "at")
                   if k in rec}
            if rec.get("kind") in ("decision", "report") and rec["status"] == "open":
                # Age on read, including quiet sessions. Reopen starts a fresh interval.
                expires = max(rec["ts"], rec["at"]) + INFO_LIFETIME
                if now > expires:
                    row.update(status="done", at=expires)
            on_its_way = states.get(rec.get("message")) not in (None, "failed", "cancelled")
            if rec["status"] == "answered" and rec.get("message") and not on_its_way:
                row["status"] = "open"
            if rec["status"] == "notneeded" and not rec.get("told") and not on_its_way:
                row["tell"] = True      # the agent hears it with the next answers
            shown.append({"id": iid, **row})
        shown.sort(key=lambda r: r["ts"])
        settled = [r for r in shown if r["status"] != "open" and not r.get("tell")]
        hide = {r["id"] for r in sorted(settled, key=lambda r: r["at"])[:-SETTLED_SHOWN]}
        out[key] = [{**r, "id": r["id"].split(":")[-1]} for r in shown if r["id"] not in hide]
    return out


def _records(data, key):
    branch = data["branches"].get(key) if isinstance(key, str) else None
    if not branch:
        raise ValueError("no questions for that session")
    return branch["asks"]


def set_status(key, iid, status, expected_ts=None):
    """The user's Done, Not needed, Hide or Reopen. Nothing is sent."""
    if status not in STATUSES:
        raise ValueError("unknown question status")
    with _edit() as data:
        rec = _records(data, key).get(iid)
        if not rec:
            raise ValueError("that question is gone")
        if expected_ts is not None and (expected_ts != rec["ts"] or rec["status"] != "open"):
            return  # the visible report was replaced or answered while the page was catching up
        _set(rec, status, time.time())


def answered(asks, message):
    """A message with answers is about to be sent: {key, answers: {id: {pick, text}}, notneeded: [id]}."""
    if not isinstance(asks, dict) or not isinstance(asks.get("answers"), dict):
        raise ValueError("invalid answers")
    with _edit() as data:
        records = _records(data, asks.get("key"))
        for iid, answer in asks["answers"].items():
            if rec := records.get(iid):
                if answer.get("report_ts", rec["ts"]) != rec["ts"]:
                    continue
                _set(rec, "answered", time.time())
                rec["answer"] = {k: str(answer[k]) for k in ("pick", "text") if answer.get(k)}
                if message:
                    rec["message"] = message
        for iid in asks.get("notneeded") or ():
            if (rec := records.get(iid)) and rec["status"] == "notneeded":
                rec.update({"message": message} if message else {"told": True})
