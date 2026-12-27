"""Read a Claude Code transcript (JSONL) into display rows, a window at a time.

Rows (dicts with "k" = kind, "pos" = byte offset of the record, "ts"):
  prompt      your typed prompt: text, images [{pos, i, media}], source typed|queued
  peer        a message from another session (inbox / agent-chat)
  notify      a background task notification: summary, status
  command     a slash command: name, args;  command_out: its output
  text        assistant text (markdown); parts: the text cut at its <ask> blocks, when it has any
  thinking    assistant thinking (often empty: redacted)
  tool        a tool call: id, name, summary, input (truncated JSON)
  result      a tool result: id, text (truncated), error, images (count)
  compact     a compaction boundary / summary
  error       an API error message
Main-thread reads exclude sidechain records. A subagent file can be read explicitly.
Big payloads are truncated here; images are served separately.
"""
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import lru_cache
import hashlib
import json
import ask_blocks
import fastjson
import os
import re
from threading import Lock
from typing import Optional

try:
    from compression import zstd
except ImportError:  # Python before 3.14
    zstd = None

MAX_TEXT = 20_000
MAX_RESULT = 4_000
MAX_INPUT = 3_000
WINDOW = 8 * 1024 * 1024
ACTIVITY_TAIL = 4_000_000
NOTIF_SUMMARY = re.compile(r"<summary>(.*?)</summary>", re.S)
NOTIF_STATUS = re.compile(r"<status>(.*?)</status>", re.S)
NOTIF_FIELD = re.compile(r"<(task-id|tool-use-id|status)>\s*([\w:-]+)\s*</\1>")
MONITOR_EXPIRED = re.compile(r"<event>\s*\[?Monitor expired\b")
TERMINAL_TASK_STATUS = {"completed", "failed", "stopped", "killed", "error", "errored",
                        "cancelled", "canceled", "timeout", "timed_out"}
USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
CMD = re.compile(r"<command-name>(/[\w:-]+)</command-name>\s*"
                 r"<command-message>[^<]+</command-message>\s*"
                 r"<command-args>(.*?)</command-args>", re.S)
CMD_OUT = re.compile(r"<local-command-(stdout|stderr)>(.*?)</local-command-\1>", re.S)
PEER_PREFIX = re.compile(r"^Another Claude session sent a message:\s*", re.S)
PEER_SUFFIX = re.compile(r"\n*This came from another Claude session.*$", re.S)
PASTE_WRAPPER = re.compile(r'<pasted_content id="([^"]+)">(.*?)</pasted_content id="\1">', re.S)


SLIM_NOTE = re.compile(r"\A\[sess slim\] You were slimmed by (.{1,80}?) \((\d+)k → ~?(\d+)k\)")


def slim_note(text):
    """sess's message to a copy an agent slimmed (agent_slim.message) shows as a quiet divider."""
    m = SLIM_NOTE.match(text or "")
    return f"slimmed by {m.group(1)} · {m.group(2)}k → {m.group(3)}k" if m else None


def _cut(s, n):
    s = s or ""
    return s if len(s) <= n else s[:n] + f"\n… [{len(s) - n:,} more characters]"


def text_of(content):
    if isinstance(content, str):
        return content
    out = []
    for b in content or []:
        if isinstance(b, dict) and b.get("type") == "text":
            out.append(b.get("text", ""))
    return "\n".join(out)


def local_command(r):
    """Return the command and arguments from a Claude local-command record."""
    content = (r.get("message") or {}).get("content")
    if (r.get("type") == "user" and not r.get("isSidechain") and isinstance(content, str)
            and not r.get("promptSource") and not r.get("origin")):
        m = CMD.fullmatch(content.strip())
        if m:
            return m[1], m[2].strip()
    return None


def command_output(r):
    content = (r.get("message") or {}).get("content")
    if isinstance(content, str) and not r.get("promptSource") and not r.get("origin"):
        m = CMD_OUT.fullmatch(content.strip())
        if m:
            return m[2]
    return None


SESS_MODS = ("sess", "simmer")


def origin_kind(r):
    """Where a prompt came from. Claude records one that sess sent through its own mod as a plugin's, but marks it
    as the user's words (asUser): that is the user. Any other plugin's prompt is not."""
    origin = r.get("origin") or {}
    if origin.get("kind") == "plugin" and origin.get("asUser") is True and origin.get("name") in SESS_MODS:
        return "human"
    return origin.get("kind")


def to_subagent(r):
    """A message the user wrote to a subagent in sess. Claude frames it as the coordinator's."""
    origin = r.get("origin") or {}
    return origin.get("kind") == "coordinator" and origin.get("plugin") in SESS_MODS


def human_input(r):
    """Untruncated (text, image blocks) for a human turn, including older Claude records."""
    if r.get("type") != "user" or any(r.get(k) for k in ("isSidechain", "isMeta", "isCompactSummary")):
        return None
    origin = origin_kind(r)
    turn = r.get("turnOrigin")
    if origin not in (None, "human") or turn == "peer":
        return None
    content = (r.get("message") or {}).get("content")
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    if any(b.get("type") == "tool_result" for b in blocks):
        return None
    images = [b for b in blocks if b.get("type") == "image"]
    text = text_of(content).strip()
    if local_command(r) or command_output(r) is not None:
        return None
    if text.startswith(("[Request interrupted", "<task-notification>",
                        "<persisted-range", "<persisted-output", "<local-command-caveat>")):
        return None
    if not (origin == "human" or r.get("promptSource") in ("typed", "queued")):
        if PEER_PREFIX.match(text) or text.startswith(("[Context from", "[Prior context", "<system-reminder>")):
            return None
    return (text, images) if text or images else None


_AUTOMATED_PROMPT_PREFIXES = (
    "You are a fresh agent", "[respawn]", "📨 agent-chat", "[agent-chat]", "[agent-chat keepalive]",
    "Another Claude session sent a message:", "<agent-chat", "<agent-message", "<task-notification",
    "<command-name>", "<command-message>", "<command-args>", "<local-command-", "[Request interrupted",
    "[sess park]", "watchdog: retired idle worker ",
    "[Prior context", "[Context from", "<persisted-range", "<persisted-output", "<system-reminder>",
)
_FILE_KICKOFF = re.compile(r"Read ([^\n]+?) and do exactly that\.(?:\s|$)")
_FILE_EXTENSION = re.compile(r"""\.\w+[`"']?$""")
_DISTILL_TAG = re.compile(r"\[sess distill(?: [\da-f]+)?\]\s*")
_DISTILL_FEEDBACK = "Update only the current Smart distill plan. Record rules in its JSON reply. Feedback:\n"


def _automated_prompt(text, codex):
    if text.startswith(_AUTOMATED_PROMPT_PREFIXES):
        return True
    kickoff = _FILE_KICKOFF.match(text)
    if kickoff and ("/" in kickoff[1] or "\\" in kickoff[1] or _FILE_EXTENSION.search(kickoff[1])):
        return True
    distill = _DISTILL_TAG.match(text)
    if distill:
        # Sess frames the user's feedback with this prefix before sending it to the distiller.
        return not text[distill.end():].startswith(_DISTILL_FEEDBACK)
    if text.startswith("watchdog:") and "read: agent-chat read" in text:
        return True
    return codex and text.startswith(("# AGENTS.md instructions for ", "<environment_context>",
                                      "<user_instructions>", "<subagent_notification>"))


def _codex_input(record):
    payload = record.get("payload")
    if not isinstance(payload, dict) or record.get("isMeta") or record.get("isSidechain"):
        return "", False
    kind = record.get("type")
    if kind == "response_item" and payload.get("type") == "message" and payload.get("role") == "user":
        blocks = [b for b in payload.get("content") or [] if isinstance(b, dict)]
        text = "\n".join(b.get("text", "") for b in blocks if b.get("type") in ("text", "input_text")).strip()
        images = any(b.get("type") in ("input_image", "image", "localImage") for b in blocks)
    elif kind == "event_msg" and payload.get("type") == "user_message":
        text = (payload.get("message") or "").strip()
        images = payload.get("images") or payload.get("local_images")
    else:
        return "", False
    return text, bool(images)


def _has_human_prompt(record, codex):
    if codex:
        text, images = _codex_input(record)
        return bool((text or images) and not _automated_prompt(text, codex=True))
    origin = origin_kind(record)
    if origin != "human" and record.get("promptSource") not in ("typed", "queued"):
        return False
    inp = human_input(record)
    return bool(inp and not _automated_prompt(inp[0], codex=False))


_SEARCH_WRAPPERS = re.compile(
    r"<(system-reminder|local-command-caveat|persisted-output|persisted-range)\b[^>]*>.*?</\1>",
    re.S,
)
_SEARCH_BASE64 = re.compile(
    r"data:[\w.+/-]+;base64,[A-Za-z0-9+/]+=*|(?<!\w)[A-Za-z0-9+/]{128,}={0,2}(?!\w)"
)


def spoken_text(record, *, codex=False, legacy_human=False):
    """Untruncated spoken text from one main-conversation record, or None."""
    if record.get("isSidechain") or record.get("isMeta"):
        return None
    kind = record.get("type")
    if codex:
        # Modern rollouts include an extra event for some response items. The
        # response items also represent forked history, and supply its byte offsets.
        payload = record.get("payload") or {}
        if kind != "response_item" or payload.get("type") != "message":
            return None
        who = payload.get("role")
        if who == "user" and _has_human_prompt(record, True):
            text = _codex_input(record)[0]
        elif who == "assistant":
            text = "\n".join(b.get("text", "") for b in payload.get("content") or []
                             if isinstance(b, dict) and b.get("type") in ("output_text", "text"))
        else:
            return None
    elif kind == "user":
        inp = human_input(record)
        if not inp or _automated_prompt(inp[0], False) or not (
                legacy_human or _has_human_prompt(record, False)):
            return None
        who, text = "user", inp[0]
        if not text and inp[1] and legacy_human:
            text = "[Image]"
        distill = _DISTILL_TAG.match(text)
        if distill and legacy_human:
            text = text[distill.end():].removeprefix(_DISTILL_FEEDBACK)
        text = PASTE_WRAPPER.sub(r"\2", text)
    elif kind == "attachment":
        attachment = record.get("attachment") or {}
        origin = origin_kind(attachment)
        if attachment.get("type") != "queued_command" or origin not in (None, "human"):
            return None
        if origin != "human" and not attachment.get("humanTurn"):
            return None
        who, text = "user", text_of(attachment.get("prompt")).strip()
        if _automated_prompt(text, False):
            return None
        text = PASTE_WRAPPER.sub(r"\2", text)
    elif kind == "assistant":
        message = record.get("message") or {}
        if record.get("isApiErrorMessage") or message.get("model") == "<synthetic>":
            return None
        who, text = "assistant", text_of(message.get("content"))
    else:
        return None
    text = _SEARCH_BASE64.sub(" ", _SEARCH_WRAPPERS.sub(" ", text)).strip()
    return (who, text) if text else None


def _scan_agent_only(stream, codex):
    for raw in stream:
        if not raw.endswith(b"\n"):   # a writer may still be appending the last record
            continue
        if b'"user"' not in raw and not (codex and b'"user_message"' in raw):
            continue
        if not codex and not any(marker in raw for marker in (b'"human"', b'"typed"', b'"queued"')):
            continue
        try:
            record = fastjson.loads(raw)
        except ValueError:
            continue
        if isinstance(record, dict) and _has_human_prompt(record, codex):
            return False
    return True


# (path, codex) -> [device, inode, size, mtime, bytes read up to a complete row, result, the bytes before that place].
# Kept across restarts (facts_cache).
AGENT_ONLY = {}


def _bytes_before(stream, place):
    stream.seek(max(0, place - 64))
    return stream.read(min(64, place)).hex()


def _file_agent_only(path, codex, st):
    mark = [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]
    known = AGENT_ONLY.get((path, codex))
    if known and known[:4] == mark:
        return known[5]
    if path.endswith(".zst"):
        if zstd is None:
            return False
        try:
            with zstd.open(path, "rb") as stream:
                result, read, before = _scan_agent_only(stream, codex), 0, ""
        except zstd.ZstdError:
            return False
    else:
        # Transcripts grow at the end. When the bytes before the place read last are still the same, a prompt found once
        # stays found, and only the rows added since need reading.
        with open(path, "rb") as stream:
            start = known[4] if known and known[:2] == mark[:2] and st.st_size > known[2] else 0
            if start and _bytes_before(stream, start) != known[6]:
                start = 0
            if start and not known[5]:
                result, read = False, start
            else:
                stream.seek(max(0, st.st_size - 1))
                whole = stream.read(1) == b"\n"
                stream.seek(start)
                result = _scan_agent_only(stream, codex)
                read = st.st_size if whole else start       # with a half-written last row, read these rows again next time
            before = _bytes_before(stream, read)
    AGENT_ONLY[path, codex] = [*mark, read, result, before]
    return result


def agent_only(path, *, codex=False):
    """Scan persisted user messages. An unavailable transcript does not classify the session."""
    if not path:
        return False
    path = os.fspath(path)
    try:
        try:
            st = os.stat(path)
        except FileNotFoundError:
            if not codex or not path.endswith(".jsonl"):
                return False
            # Codex's catalog still reports the uncompressed name for older rollouts.
            path += ".zst"
            st = os.stat(path)
        return _file_agent_only(path, codex, st)
    except (OSError, EOFError):
        return False


def tool_summary(name, inp):
    inp = inp or {}
    for key in ("description", "command", "file_path", "pattern", "url", "query", "prompt", "path", "skill",
                "subject", "plan"):
        v = inp.get(key)
        if isinstance(v, str) and v.strip():
            v = " ".join(v.split())
            return v[:160]
    if name == "AskUserQuestion":
        qs = inp.get("questions") or []
        return (qs[0].get("question") if qs else "")[:160]
    return ""


def rows_from_record(r, pos, *, sidechain=False):
    if r.get("isSidechain") and not sidechain:
        return []
    kind = r.get("type")
    ts = r.get("timestamp")
    base = {"pos": pos, "ts": ts}
    msg = r.get("message") or {}
    content = msg.get("content")
    out = []
    if kind == "user":
        origin = origin_kind(r)
        if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            for bi, b in enumerate(content):
                if not isinstance(b, dict) or b.get("type") != "tool_result":
                    continue
                c = b.get("content")
                imgs, refs = 0, []
                if isinstance(c, list):
                    for j, x in enumerate(c):
                        if isinstance(x, dict) and x.get("type") == "image":
                            imgs += 1
                            if (x.get("source") or {}).get("type") == "base64":
                                refs.append({"pos": pos, "i": bi, "j": j,
                                             "media": (x.get("source") or {}).get("media_type")})
                    c = text_of(c)
                out.append({**base, "k": "result", "id": b.get("tool_use_id"), "text": _cut(c, MAX_RESULT),
                            "error": bool(b.get("is_error")), "images": imgs, "image_refs": refs})
            return out
        text = text_of(content)
        if r.get("isCompactSummary"):
            return [{**base, "k": "compact", "text": _cut(text, MAX_TEXT)}]
        command = local_command(r)
        if command:
            return [{**base, "k": "command", "name": command[0], "args": command[1]}]
        output = command_output(r)
        if output is not None:
            return [{**base, "k": "command_out", "text": _cut(output, MAX_RESULT)}]
        if origin == "task-notification" or text.lstrip().startswith("<task-notification>"):
            s, st = NOTIF_SUMMARY.search(text), NOTIF_STATUS.search(text)
            return [{**base, "k": "notify", "summary": (s.group(1).strip() if s else "background task"),
                     "status": (st.group(1).strip() if st else "")}]
        if origin == "peer" or r.get("turnOrigin") == "peer":
            t = PEER_SUFFIX.sub("", PEER_PREFIX.sub("", text))
            return [{**base, "k": "peer", "text": _cut(t, MAX_TEXT)}]
        if to_subagent(r):
            return [{**base, "k": "prompt", "text": _cut(text, MAX_TEXT), "images": [], "source": "typed"}]
        if r.get("isMeta"):
            return []
        if text.startswith("[Request interrupted"):
            return [{**base, "k": "notify", "summary": "interrupted", "status": ""}]
        if note := slim_note(text):
            return [{**base, "k": "step", "text": note}]
        images = []
        if isinstance(content, list):
            for i, b in enumerate(content):
                if isinstance(b, dict) and b.get("type") == "image":
                    images.append({"pos": pos, "i": i, "media": (b.get("source") or {}).get("media_type")})
        return [{**base, "k": "prompt", "text": _cut(PASTE_WRAPPER.sub(r"\2", text), MAX_TEXT), "images": images,
                 "source": "typed" if origin == "human" and r.get("promptSource") == "system"
                 else r.get("promptSource") or origin or ""}]
    if kind == "assistant":
        if msg.get("model") == "<synthetic>" and r.get("isApiErrorMessage"):
            return [{**base, "k": "error", "api_error": True, "text": _cut(text_of(content), MAX_RESULT)}]
        for b in content or []:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "text" and b.get("text", "").strip():
                out.append({**base, "k": "text", "text": _cut(b["text"], MAX_TEXT)})
                if not sidechain and (parts := ask_blocks.parts(b["text"])):
                    out[-1]["parts"] = parts
            elif t == "thinking":
                out.append({**base, "k": "thinking", "text": _cut(b.get("thinking", ""), MAX_TEXT)})
            elif t == "tool_use":
                inp = b.get("input") or {}
                out.append({**base, "k": "tool", "id": b.get("id"), "name": b.get("name"),
                            "summary": tool_summary(b.get("name"), inp),
                            "input": _cut(json.dumps(inp, ensure_ascii=False, indent=1), MAX_INPUT)})
        return out
    if kind == "attachment" and (r.get("attachment") or {}).get("type") == "queued_command":
        # A message sent while Claude was working, absorbed into the running turn (queue-operation remove,
        # reason absorbed_mid_turn). It never gets an ordinary user record, so show it here.
        a = r["attachment"]
        origin = origin_kind(a)
        text = text_of(a.get("prompt"))
        if origin == "human" or a.get("humanTurn") or to_subagent(a):
            prompt = a.get("prompt")
            images = [{"pos": pos, "i": i, "media": (b.get("source") or {}).get("media_type")}
                      for i, b in enumerate(prompt if isinstance(prompt, list) else [])
                      if isinstance(b, dict) and b.get("type") == "image"]
            return [{**base, "k": "prompt", "text": _cut(PASTE_WRAPPER.sub(r"\2", text), MAX_TEXT),
                     "images": images, "source": "mid-turn"}]
        if origin == "peer":
            return [{**base, "k": "peer", "text": _cut(PEER_SUFFIX.sub("", PEER_PREFIX.sub("", text)), MAX_TEXT)}]
        return []
    if kind == "system":
        st = r.get("subtype")
        if st == "compact_boundary":
            return [{**base, "k": "compact", "text": ""}]
        if r.get("level") == "error" and r.get("content") or st == "model_refusal_fallback":
            return [{**base, "k": "error", "text": _cut(str(r.get("content") or "Claude switched to another model."), MAX_RESULT)}]
    return []


def _parse(f, start, end):
    """complete lines in [start, end) -> list of (pos, record)"""
    out = []
    f.seek(start)
    data = f.read(end - start)
    pos = start
    lines = data.split(b"\n")
    for i, raw in enumerate(lines):
        p = pos
        pos += len(raw) + 1
        if i == len(lines) - 1 and not data.endswith(b"\n"):
            break   # partial last line (being written)
        if not raw.strip():
            continue
        try:
            out.append((p, fastjson.loads(raw)))
        except ValueError:
            continue
    return out


def _line_boundary(f, end):
    """Find the start of the line containing end, or end itself at a boundary."""
    while end > 0:
        start = max(0, end - 65536)
        f.seek(start)
        nl = f.read(end - start).rfind(b"\n")
        if nl >= 0:
            return start + nl + 1
        end = start
    return 0


@dataclass(frozen=True)
class ActiveChain:
    dead: frozenset
    signature: str


@dataclass
class ChainCache:
    generation: tuple
    offset: int
    mtime_ns: int
    leaf: Optional[str]
    chain: Optional[ActiveChain]


_active_chains = OrderedDict()
_active_chains_lock = Lock()


def _choose_leaf(last_uuid, last_idx, prompt_leaf, prompt_idx, parents):
    """The live branch ends at the newest main-thread record. A last-prompt leaf overrides that only when it
    was written AFTER that record and points at one of its ancestors: that is a rewind (Claude restored an
    earlier point and nothing new has been appended yet). Claude also writes last-prompt records with older
    leaves during normal work, so a stale one must never hide newer records."""
    if prompt_leaf and (last_uuid is None or (prompt_idx > last_idx and _extends(last_uuid, prompt_leaf, parents))):
        return prompt_leaf
    return last_uuid


def _build_active_chain(path, key, leaf_override=None):
    """Build positions of display records outside the current leaf's parent chain.

    Claude keeps rewound branches in its append-only JSONL. The latest last-prompt leaf identifies the
    branch it continued. Ordinary linear transcripts return None, preserving their historical read path.
    """
    dev, ino, size, mtime_ns = key
    parents = {}
    prompts = set()
    cuts = set()            # messages Claude names as taken back (Esc before an answer, a rewind)
    leaf = None
    with open(path, "rb") as f:
        st = os.fstat(f.fileno())
        if (st.st_dev, st.st_ino) != (dev, ino):
            return None
        last_uuid, last_idx, prompt_idx = None, -1, -1
        for idx, (_, record) in enumerate(_parse(f, 0, min(size, st.st_size))):
            if not isinstance(record, dict):
                continue
            uuid = record.get("uuid")
            if isinstance(uuid, str):
                parents[uuid] = record.get("parentUuid")
                if not record.get("isSidechain"):
                    last_uuid, last_idx = uuid, idx
                if any(r.get("k") == "prompt" for r in rows_from_record(record, 0, sidechain=True)):
                    prompts.add(uuid)
            if record.get("type") == "last-prompt" and isinstance(record.get("leafUuid"), str):
                leaf, prompt_idx = record["leafUuid"], idx
                if record.get("rewound") is True and isinstance(record.get("cutUuid"), str):
                    cuts.add(record["cutUuid"])
    leaf = leaf_override or _choose_leaf(last_uuid, last_idx, leaf, prompt_idx, parents)
    if leaf not in parents:
        return None, leaf

    active = set()
    cursor = leaf
    while isinstance(cursor, str) and cursor in parents and cursor not in active:
        active.add(cursor)
        cursor = parents[cursor]

    # A rewind drops the user's prompt and everything after it, so a branch is dropped only when the first
    # record off the live path is a human prompt. Side branches that start with a tool call or tool result
    # (parallel tool use) are part of the live conversation and stay visible.
    dropped, verdict = set(), {}
    for start in parents:
        if start in active or start in verdict:
            continue
        path_up, node = [], start
        while isinstance(node, str) and node in parents and node not in active and node not in verdict:
            path_up.append(node)
            node = parents[node]
        if isinstance(node, str) and node in verdict:
            is_dead = verdict[node]
        else:
            root = path_up[-1]
            is_dead = root in prompts and (node is None or node in active)
        for n in path_up:
            verdict[n] = is_dead
    dropped = {n for n, d in verdict.items() if d}
    # Claude names the message it took back. Its rewind leaf can be the previous answer, with its own bookkeeping
    # (stop hook, turn duration) between that answer and the message: that branch doesn't start with a prompt,
    # so the test above keeps it. The named message and everything after it are gone all the same.
    for start in parents if cuts - active else ():
        if start in active or start in dropped:
            continue
        path_up, node = [], start
        while isinstance(node, str) and node in parents and node not in active and node not in dropped:
            path_up.append(node)
            if node in cuts:
                dropped.update(path_up)
                break
            node = parents[node]
        else:
            if isinstance(node, str) and node in dropped:
                dropped.update(path_up)

    dead = set()
    owner = None
    with open(path, "rb") as f:
        st = os.fstat(f.fileno())
        if (st.st_dev, st.st_ino) != (dev, ino):
            return None
        for pos, record in _parse(f, 0, min(size, st.st_size)):
            if not isinstance(record, dict):
                continue
            uuid, parent = record.get("uuid"), record.get("parentUuid")
            if isinstance(uuid, str):
                owner = uuid
            elif isinstance(parent, str):
                owner = parent
            follows_active = owner is None or owner not in dropped
            if not follows_active and rows_from_record(record, pos, sidechain=True):
                dead.add(pos)
    if not dead:
        return None, leaf
    digest = hashlib.sha1(",".join(map(str, sorted(dead))).encode()).hexdigest()[:16]
    return ActiveChain(frozenset(dead), digest), leaf


def _extends(leaf, previous, parents):
    if not isinstance(leaf, str) or not isinstance(previous, str):
        return False
    seen = set()
    while isinstance(leaf, str) and leaf not in seen:
        if leaf == previous:
            return True
        seen.add(leaf)
        leaf = parents.get(leaf)
    return False


def _active_chain(path, key):
    """Cached chain index; ordinary appends inspect only new complete records."""
    dev, ino, size, mtime_ns = key
    generation = dev, ino
    with _active_chains_lock:
        prev = _active_chains.get(path)
        if prev and prev.generation == generation and prev.mtime_ns == mtime_ns and prev.offset == size:
            _active_chains.move_to_end(path)
            return prev.chain

        complete = size
        if prev and prev.generation == generation and prev.offset < size:
            with open(path, "rb") as f:
                st = os.fstat(f.fileno())
                if (st.st_dev, st.st_ino) == generation:
                    complete = _line_boundary(f, min(size, st.st_size))
                    records = _parse(f, prev.offset, complete)
                else:
                    records = []
            parents = {}
            latest_prompt_leaf = None
            last_uuid, last_idx, prompt_idx = None, -1, -1
            for idx, (_, record) in enumerate(records):
                if not isinstance(record, dict):
                    continue
                uuid = record.get("uuid")
                if isinstance(uuid, str):
                    parents[uuid] = record.get("parentUuid")
                    if not record.get("isSidechain"):
                        last_uuid, last_idx = uuid, idx
                if record.get("type") == "last-prompt" and isinstance(record.get("leafUuid"), str):
                    latest_prompt_leaf, prompt_idx = record["leafUuid"], idx
            candidate = _choose_leaf(last_uuid, last_idx, latest_prompt_leaf, prompt_idx, parents)
            if (latest_prompt_leaf and prompt_idx > last_idx
                    and latest_prompt_leaf not in (last_uuid, prev.leaf if last_uuid is None else last_uuid)):
                # possible rewind: this increment's parents can't prove ancestry, so rebuild with all records
                chain, leaf = _build_active_chain(path, key)
                state = ChainCache(generation, complete, mtime_ns, leaf, chain)
                _active_chains[path] = state
                _active_chains.move_to_end(path)
                return state.chain
            if candidate is None or _extends(candidate, prev.leaf, parents):
                state = ChainCache(generation, complete, mtime_ns, candidate or prev.leaf, prev.chain)
                _active_chains[path] = state
                _active_chains.move_to_end(path)
                return state.chain
            chain, leaf = _build_active_chain(path, key, leaf_override=candidate)
        else:
            with open(path, "rb") as f:
                st = os.fstat(f.fileno())
                if (st.st_dev, st.st_ino) != generation:
                    return None
                complete = _line_boundary(f, min(size, st.st_size))
            chain, leaf = _build_active_chain(path, key)

        state = ChainCache(generation, complete, mtime_ns, leaf, chain)
        _active_chains[path] = state
        _active_chains.move_to_end(path)
        while len(_active_chains) > 32:
            _active_chains.popitem(last=False)
        return chain


def window_before(f, size, before=None, limit=200, *, sidechain=False, dead=frozenset()):
    """rows that end before byte `before` (default: end of file). Returns (rows, start, end): `start` is where
    to continue for older rows (0 = beginning reached), `end` the offset to poll new rows from."""
    end = _line_boundary(f, size if before is None else min(before, size))
    start = _line_boundary(f, max(0, end - WINDOW))
    if dead:
        rows = []
        cursor = end
        while cursor > 0 and len(rows) < max(1, limit):
            start = _line_boundary(f, max(0, cursor - WINDOW))
            for pos, r in reversed(_parse(f, start, cursor)):
                if pos in dead:
                    continue
                if len(rows) >= max(1, limit):
                    break
                rows.extend(reversed(rows_from_record(r, pos, sidechain=sidechain)))
            cursor = start
        if rows and len(rows) >= max(1, limit):
            start = rows[-1]["pos"]
        else:
            start = cursor
        rows.reverse()
        return rows, start, end
    rows = []
    for pos, r in reversed(_parse(f, start, end)):
        if len(rows) >= max(1, limit):
            break
        rows.extend(reversed(rows_from_record(r, pos, sidechain=sidechain)))
    if rows and len(rows) >= max(1, limit):
        start = rows[-1]["pos"]
    rows.reverse()
    return rows, start, end


def window_after(f, size, after, cap=4 * 1024 * 1024, *, sidechain=False, dead=frozenset()):
    if after >= size:
        return [], after
    end = min(size, after + cap)
    recs = _parse(f, after, end)
    while not recs and end < size:          # one record bigger than the cap (a pasted image): read further
        cap *= 4
        end = min(size, after + cap)
        recs = _parse(f, after, end)
    rows = []
    last = after
    for pos, r in recs:
        if pos in dead:
            continue
        rows.extend(rows_from_record(r, pos, sidechain=sidechain))
    if recs:
        # resume after the last complete line we parsed
        f.seek(recs[-1][0])
        last = recs[-1][0] + len(f.readline())
    return rows, last


def read_window(path, before=None, after=None, limit=250, *, sidechain=False, through=None):
    """Bind the byte cursor to the open file so replacement and truncation reset the view."""
    with open(path, "rb") as f:
        st = os.fstat(f.fileno())
        generation = f"{st.st_dev}:{st.st_ino}:{getattr(st, 'st_birthtime', 0)}"
        if _rewrites.get(path):
            generation += f":edit-{_rewrites[path]}"
        chain = _active_chain(path, (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
        dead = chain.dead if chain else frozenset()
        if chain:
            generation += ":rewind-" + chain.signature
        end_of_file = min(st.st_size, through) if through is not None else st.st_size
        if through is not None:
            generation += f":distill-{end_of_file}"
        if after is not None:
            gen, _, pos = str(after).rpartition(":")
            if gen == generation and pos.isdecimal() and int(pos) <= end_of_file:
                rows, end = window_after(f, end_of_file, int(pos), sidechain=sidechain, dead=dead)
                return {"rows": rows, "end": f"{generation}:{end}"}
        rows, start, end = window_before(f, end_of_file, before if after is None else None, limit,
                                         sidechain=sidechain, dead=dead)
        result = {"rows": rows, "start": start, "end": f"{generation}:{end}"}
        if after is not None:
            result["replace"] = True
        return result


def _search_rows(record, pos, codex):
    if not isinstance(record, dict):
        return []
    if not codex:
        return rows_from_record(record, pos)
    spoken = spoken_text(record, codex=True)
    if not spoken:
        return []
    who, text = spoken
    row = {"pos": pos, "ts": record.get("timestamp"), "text": _cut(text, MAX_TEXT),
           "k": "prompt" if who == "user" else "text"}
    if who == "user":
        row.update(source="codex", images=[])
    return [row]


def _search_rows_before(stream, end, limit, codex):
    rows = []
    cursor = end
    while cursor > 0 and len(rows) < limit:
        start = _line_boundary(stream, max(0, cursor - WINDOW))
        for pos, record in reversed(_parse(stream, start, cursor)):
            if len(rows) >= limit:
                break
            rows.extend(reversed(_search_rows(record, pos, codex)))
        cursor = start
    return rows[::-1], rows[-1]["pos"] if rows and len(rows) >= limit else cursor


def _search_rows_after(stream, start, end, limit, codex):
    rows = []
    stream.seek(start)
    while start < end and len(rows) < limit:
        raw = stream.readline(end - start)
        if not raw.endswith(b"\n"):
            break
        try:
            record = fastjson.loads(raw)
        except ValueError:
            pass
        else:
            rows.extend(_search_rows(record, start, codex))
        start += len(raw)
    return rows, start


def _read_search_window(stream, generation, end, around, before, after, limit, codex):
    if before is not None:
        stop = _line_boundary(stream, min(max(0, before), end))
        rows, start = _search_rows_before(stream, stop, limit, codex)
        at_latest = stop == end
    elif after is not None:
        cursor, _, offset = after.rpartition(":")
        if cursor != generation or not offset.isdecimal() or int(offset) > end:
            result = _read_search_window(stream, generation, end, around, None, None, limit, codex)
            return {**result, "replace": True}
        start = int(offset)
        rows, stop = _search_rows_after(stream, start, end, limit, codex)
        at_latest = stop == end
    else:
        pivot = _line_boundary(stream, min(max(0, around), end))
        older, start = _search_rows_before(stream, pivot, limit // 2, codex)
        newer, stop = _search_rows_after(stream, pivot, end, max(1, limit - len(older)), codex)
        rows = older + newer
        at_latest = stop == end
    return {"rows": rows, "start": start, "end": f"{generation}:{stop}", "at_latest": at_latest}


def read_search_window(path, around, before=None, after=None, limit=250, *, codex=False, source=None):
    """Use physical record offsets for historical hits, including history left by a rewind."""
    with open(path, "rb") as raw:
        st = os.fstat(raw.fileno())
        birth = getattr(st, "st_birthtime", 0)
        compressed = os.fspath(path).endswith(".zst")
        if source and ((source["dev"], source["inode"], source["birth"]) != (st.st_dev, st.st_ino, birth)
                       or source["size"] > st.st_size
                       or (source["mtime"] != st.st_mtime_ns and (compressed or source["size"] == st.st_size))):
            raise OSError("the indexed transcript has changed")
        generation = f"search:{st.st_dev}:{st.st_ino}:{birth}"
        if compressed:
            if zstd is None or source is None:
                raise OSError("compressed transcript is unavailable")
            try:
                with zstd.ZstdFile(raw) as stream:
                    return _read_search_window(stream, generation, source["offset"], around, before, after, limit, codex)
            except zstd.ZstdError as error:
                raise OSError("compressed transcript is damaged") from error
        end = _line_boundary(raw, st.st_size)
        return _read_search_window(raw, generation, end, around, before, after, limit, codex)


def distill_snapshot(path, through=None):
    with open(path, "rb") as stream:
        st = os.fstat(stream.fileno())
        end = _line_boundary(stream, min(st.st_size, through) if through is not None else st.st_size)
    if through is not None:
        return end, None
    result = _build_active_chain(path, (st.st_dev, st.st_ino, end, st.st_mtime_ns))
    dead, leaf = result if result else (None, None)
    return end, leaf if dead else None


def went_on(path, start):
    """Whether the main conversation has messages written after this position (not just bookkeeping records)."""
    with open(path, "rb") as stream:
        end = _line_boundary(stream, os.fstat(stream.fileno()).st_size)
        return any(isinstance(r, dict) and r.get("type") in ("user", "assistant") and not r.get("isSidechain")
                   for _, r in _parse(stream, start, end))


_CONTEXT_ERROR = re.compile(
    r"\b(?:prompt is too long|request too large|context[_ ]length[_ ]exceeded|"
    r"context window (?:is full|exceeded)|exceed(?:s|ed) (?:the )?(?:maximum )?context"
    r"(?: window| length))\b", re.I
)


FAILED_WITHIN = 48 * 3600


@lru_cache(maxsize=2048)
def stopped_by_error(path, key):
    """What ended the main conversation's latest turn, if it was an error and nothing came after it:
    ("context" | "limit" | "login" | "error", message). key is the file's stat key, so a result lasts until it grows."""
    try:
        with open(path, "rb") as stream:
            cursor = _line_boundary(stream, os.fstat(stream.fileno()).st_size)
            for _ in range(4):      # an error is one of the last records; don't read a long tail for sessions without one
                lower = _line_boundary(stream, max(0, cursor - WINDOW))
                for _, record in reversed(_parse(stream, lower, cursor)):
                    if (not isinstance(record, dict) or record.get("isSidechain") or record.get("isMeta")
                            or record.get("type") not in ("assistant", "user")):
                        continue
                    message = record.get("message") or {}
                    text = text_of(message.get("content")).strip()
                    if record["type"] == "user":
                        if local_command(record) or command_output(record) is not None:
                            continue
                        return None
                    if not record.get("isApiErrorMessage"):
                        return None
                    kind = ("context" if _CONTEXT_ERROR.search(text) else "limit" if record.get("error") == "rate_limit"
                            else "login" if record.get("error") == "authentication_failed" else "error")
                    return kind, text[:200]
                if not lower:
                    return None
                cursor = lower
    except (OSError, ValueError):
        pass
    return None


_FALLBACK = b'"subtype":"model_refusal_fallback"'
_fallbacks = {}        # path -> [inode, position read so far, the switch still in force or None]


def model_fallback(path):
    """Claude's safeguards moved the session to another model and it is still there:
    {"from", "to", "category", "at"}, else None. Reads only what was added since the last call."""
    try:
        with open(path, "rb") as stream:
            st = os.fstat(stream.fileno())
            seen = _fallbacks.get(path)
            if not seen or seen[0] != st.st_ino or seen[1] > st.st_size:
                seen = _fallbacks[path] = [st.st_ino, 0, None]
            stream.seek(seen[1])
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                seen[1] += len(line)
                switched = _FALLBACK in line
                if not switched and not (seen[2] and (b'"model":"claude-' in line or b"Set model to" in line)):
                    continue
                try:
                    record = fastjson.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict) or record.get("isSidechain"):
                    continue
                if record.get("type") == "system" and record.get("subtype") == "model_refusal_fallback":
                    seen[2] = {"from": record.get("originalModel"), "to": record.get("fallbackModel"),
                               "category": record.get("apiRefusalCategory"), "at": record.get("timestamp")}
                elif seen[2] and record.get("type") == "assistant":
                    model = (record.get("message") or {}).get("model") or ""
                    if model.startswith("claude-") and model != seen[2]["to"]:
                        seen[2] = None
                elif seen[2] and "Set model to" in str(command_output(record) or ""):
                    seen[2] = None      # the user chose a model since
            return seen[2]
    except OSError:
        return None


@lru_cache(maxsize=256)
def distill_context_error(path, through, key, start=0):
    """Whether the latest turn stopped at Claude's context limit."""
    with open(path, "rb") as stream:
        cursor = _line_boundary(stream, min(key[1], through) if through is not None else key[1])
        while cursor > start:
            lower = _line_boundary(stream, max(start, cursor - WINDOW))
            for _, record in reversed(_parse(stream, lower, cursor)):
                if not isinstance(record, dict) or record.get("isSidechain"):
                    continue
                message = record.get("message") or {}
                if record.get("type") == "assistant":
                    text = text_of(message.get("content")).strip()
                    if record.get("isApiErrorMessage") or message.get("model") == "<synthetic>":
                        return bool(_CONTEXT_ERROR.search(text))
                    if _CONTEXT_ERROR.match(text) or (text.startswith("API Error:") and _CONTEXT_ERROR.search(text)):
                        return True
                    return False
                if human_input(record):
                    return False
                if (record.get("type") == "system" and record.get("level") == "error"
                        and _CONTEXT_ERROR.search(str(record.get("content", "")))):
                    return True
            cursor = lower
    return False


def distill_turn_texts(path, end, turns):
    """Render the snapshotted conversation at the size map's turn boundaries."""
    with open(path, "rb") as stream:
        st = os.fstat(stream.fileno())
        if st.st_size < end:
            raise ValueError("The transcript snapshot is incomplete.")
        records = {}
        cursor = 0
        while cursor < end:
            stop = _line_boundary(stream, min(end, cursor + WINDOW))
            if stop == cursor:
                stream.seek(cursor)
                stop = cursor + len(stream.readline(end - cursor))
            if stop == cursor:
                raise ValueError("The transcript snapshot is incomplete.")
            for _, record in _parse(stream, cursor, stop):
                if not isinstance(record, dict) or record.get("isSidechain"):
                    continue
                if uid := record.get("uuid"):
                    records[uid] = record.get("parentUuid"), _distill_spoken_lines(record)
            cursor = stop
    for turn in turns:
        if turn["noise_count"]:
            continue
        first = turn["first_uuid"]
        uid, messages = turn["last_uuid"], []
        # Follow parents from the mapped end, with the size map's length as
        # the bound. Physical neighbors can be records from a pruned branch.
        reached_first = False
        for _ in range(turn["end"] - turn["start"] + 1):
            if uid not in records:
                break
            parent, lines = records[uid]
            messages.append(lines)
            if uid == first:
                reached_first = True
                break
            uid = parent
        if not reached_first and first in records:
            messages.append(records[first][1])
        rendered = [f'{turn["id"]}  {turn.get("time") or ""}'.rstrip()]
        for lines in reversed(messages):
            rendered.extend(lines)
        yield turn["id"], turn["last_id"], "\n\n".join(rendered) + "\n\n"


def _distill_spoken_lines(record):
    lines = []
    if spoken := spoken_text(record, legacy_human=True):
        who, content = spoken
        speaker = "User" if who == "user" else "Claude"
        lines.append(f'{speaker} {record.get("timestamp") or ""}'.rstrip() + f"\n{content}")
    if record.get("type") == "assistant":
        for block in (record.get("message") or {}).get("content") or ():
            if isinstance(block, dict) and block.get("type") == "tool_use":
                name = block.get("name") or "tool"
                summary = tool_summary(name, block.get("input") or {})
                lines.append(f"Tool: {name} {summary}".rstrip())
    return lines


def distill_prompts(path, start):
    """Positions and full text of human messages written after the discussion started."""
    with open(path, "rb") as stream:
        end = _line_boundary(stream, os.fstat(stream.fileno()).st_size)
        if end < start:
            raise ValueError("the transcript was replaced during Smart distill")
        return [(pos, r["uuid"], inp[0]) for pos, r in _parse(stream, start, end)
                if r.get("uuid") and (inp := human_input(r)) is not None]


DISTILL_PLAN_BLOCK = re.compile(r"(?ms)^\x60{3}sess-distill-plan[ \t]*\n(.*?)^\x60{3}[ \t]*(?:\n|$)")


def distill_plan_messages(path, start):
    with open(path, "rb") as stream:
        end = _line_boundary(stream, os.fstat(stream.fileno()).st_size)
        for pos, r in _parse(stream, start, end):
            if r.get("type") == "assistant" and not r.get("isSidechain"):
                message = text_of((r.get("message") or {}).get("content"))
                for block in DISTILL_PLAN_BLOCK.finditer(message):
                    yield pos, block[1]


def _epoch(ts):
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def _tail(f, size, cap):
    start = max(0, size - cap)
    if start:
        f.seek(start - 1)
        f.readline(cap + 1)  # drop a partial first record without reading past the size snapshot
        start = f.tell()
    return (r for _, r in _parse(f, start, size) if isinstance(r, dict))


@lru_cache(maxsize=64)
def activity_tail(path, key):
    """Last parent turn, the clocks for pending task IDs, and scheduled wakeups."""
    turn = None
    launches, reasons, wakes = {}, {}, []
    with open(path, "rb") as f:
        for r in _tail(f, key[1], ACTIVITY_TAIL):
            if r.get("isSidechain"):
                continue
            kind = r.get("type")
            content = (r.get("message") or {}).get("content")
            if kind == "assistant" and isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "ScheduleWakeup":
                        reasons[b.get("id")] = str((b.get("input") or {}).get("reason") or "")[:160]
            if kind != "user":
                continue
            ts = _epoch(r.get("timestamp"))
            if not ts:
                continue
            # A subagent's handback is delivered as peer mail in the parent turn.
            if human_input(r) or (r.get("turnOrigin") == "peer" and not (r.get("origin") or {}).get("handback")):
                turn = ts
            result = r.get("toolUseResult")
            if not isinstance(result, dict):
                continue
            task_id = _task_launch(result, include_agents=True)
            if isinstance(task_id, str):
                launches[task_id] = ts
            scheduled = result.get("scheduledFor")
            if result.get("stopped") and "cancelledWakeups" in result:
                wakes.clear()
            elif isinstance(scheduled, (int, float)) and scheduled / 1000 > ts:
                tool_id = next((b.get("tool_use_id") for b in content or []
                                if isinstance(b, dict) and b.get("type") == "tool_result"), None)
                wakes.append(dict(name=reasons.get(tool_id) or "Scheduled wakeup",
                                  started=ts, due=scheduled / 1000))
    return turn, launches, wakes


@lru_cache(maxsize=512)
def subagent_meta(path, key):
    with open(path, "rb") as f:
        m = json.load(f)
    if not isinstance(m, dict):
        return None
    return dict(type=str(m.get("agentType") or "subagent"), model=str(m.get("model") or ""),
                description=str(m.get("description") or "")[:200], finished=m.get("finished") is True,
                tool_use_id=m.get("toolUseId") if isinstance(m.get("toolUseId"), str) else None,
                **({"phase": m["workflowPhase"][:100]} if isinstance(m.get("workflowPhase"), str) else {}))


WORKFLOW_ID = re.compile(r"wf_[a-z0-9][a-z0-9_-]{0,62}")
AGENT_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


@lru_cache(maxsize=64)
def workflow_journal(path, revision):
    """Cache the started agents and terminal results from the complete journal lines."""
    started_at = None
    agents, results = {}, set()
    with open(path, "rb") as stream:
        remaining = revision[1]
        while remaining:
            raw = stream.readline(remaining)
            if not raw.endswith(b"\n"):
                break
            remaining -= len(raw)
            try:
                event = fastjson.loads(raw)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            if kind == "launched" and started_at is None:
                ts = event.get("timestamp") or event.get("ts")
                started_at = _epoch(ts)
                if isinstance(ts, (int, float)):
                    started_at = ts / 1000 if ts >= 1e12 else ts
            agent = event.get("agentId")
            if not isinstance(agent, str) or not AGENT_ID.fullmatch(agent):
                continue
            if kind == "started":
                label, phase = event.get("label"), event.get("phase")
                agents[agent] = (label[:200] if isinstance(label, str) else "",
                                 phase[:100] if isinstance(phase, str) else "")
            elif kind == "result":
                results.add(agent)
    return started_at, agents, results


@dataclass
class TaskLog:
    generation: tuple
    revision: tuple
    offset: int = 0
    started: Optional[float] = None
    response_at: Optional[float] = None
    error: bool = False
    action: str = ""
    tokens: int = 0
    launches: dict = field(default_factory=dict)       # task id -> (tool use id, launch timestamp)
    workflows: dict = field(default_factory=dict)      # task id -> (run id, name)
    completions: dict = field(default_factory=dict)    # (task id, tool use id) -> timestamp
    stop_calls: dict = field(default_factory=dict)     # stop tool use id -> task id

    def completed(self, task_id, tool_id, started):
        # A fast shell can finish before the launch tool result is logged.
        return ((tool_id is not None and (task_id, tool_id) in self.completions)
                or self.completions.get((task_id, None), 0) >= started)

    def running(self, process_start):
        for task_id, (tool_id, started) in self.launches.items():
            if started >= process_start and not self.completed(task_id, tool_id, started):
                yield task_id, tool_id, started

    def record_completion(self, task_key, timestamp):
        self.completions[task_key] = max(self.completions.get(task_key, 0), timestamp)


_task_logs = OrderedDict()
_task_logs_lock = Lock()


def _task_launch(result, *, include_agents=False):
    task_id = result.get("backgroundTaskId")
    if "timeoutMs" in result:
        task_id = task_id or result.get("taskId")  # Monitor
    if include_agents:
        task_id = task_id or result.get("revivedAgentId") or result.get("resumedAgentId")
        if result.get("status") == "async_launched":
            task_id = task_id or result.get("agentId") or result.get("taskId")
    return task_id


def _stop_target(data):
    if isinstance(data, dict):
        for key in ("task_id", "taskId", "shell_id", "shellId"):
            if isinstance(data.get(key), str) and data[key]:
                return data[key]
    return None


def _task_notification(r):
    kind = r.get("type")
    if kind == "queue-operation" and r.get("operation") == "enqueue":
        # Claude queues some child-shell completions in the parent and never writes a child attachment.
        body = text_of(r.get("content"))
    elif kind == "attachment" and (r.get("attachment") or {}).get("type") == "queued_command":
        body = text_of(r["attachment"].get("prompt"))
    elif (kind == "attachment" and (r.get("attachment") or {}).get("type") == "plugin_note"
          and r["attachment"].get("plugin") in SESS_MODS):
        # sess's mod leaves this after stopping a background command: Claude itself records nothing then.
        body = "\n".join(c for c in r["attachment"].get("heldContent") or [] if isinstance(c, str))
    elif (kind == "user" and (r.get("origin") or {}).get("kind") in ("task-notification", None)
          and r.get("promptSource") not in ("typed", "queued")):
        body = text_of((r.get("message") or {}).get("content"))
    else:
        return None
    body = body.lstrip()
    if not body.startswith("<task-notification>"):
        return None
    body = body.split("</task-notification>", 1)[0].split("<result>", 1)[0]
    fields = dict(NOTIF_FIELD.findall(body.split("<summary>", 1)[0]))
    status = fields.get("status", "").lower()
    if fields.get("task-id") and (status in TERMINAL_TASK_STATUS or MONITOR_EXPIRED.search(body)):
        return fields["task-id"], fields.get("tool-use-id")
    return None


def _agent_response(log, message, api_error, ts):
    content = message.get("content")
    model = message.get("model")
    if log.error:
        log.action = ""
    log.response_at = ts
    log.error = bool(api_error or model == "<synthetic>" or re.match(
        r"^(?:API Error:\s*)?Prompt is too long\b", text_of(content).lstrip(), re.I))
    if log.error:
        log.action = " ".join(text_of(content).split())[:160] or "API error"
        return
    # Claude's footer reports the latest response's context and output usage.
    usage = message.get("usage")
    if isinstance(usage, dict) and usage:
        log.tokens = sum(usage[key] for key in USAGE_FIELDS if isinstance(usage.get(key), int))
    for block in reversed(content if isinstance(content, list) else []):
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use" and isinstance(block.get("name"), str):
            inp = block.get("input")
            summary = tool_summary(block["name"], inp) if isinstance(inp, dict) else ""
            log.action = f"{block['name']} {summary}".rstrip()
            return
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            text = " ".join(block["text"].split())
            if text:
                log.action = text[:160]
                return


def task_log(path, *, child=False):
    """Index the existing log once, then read only appended, complete JSONL records."""
    cache_id = path, child
    with _task_logs_lock, open(path, "rb") as f:
        st = os.fstat(f.fileno())
        generation = st.st_dev, st.st_ino, getattr(st, "st_birthtime", None)
        revision = st.st_mtime_ns, st.st_ctime_ns, st.st_size
        prev = _task_logs.get(cache_id)
        if prev and generation == prev.generation:
            if revision == prev.revision:
                _task_logs.move_to_end(cache_id)
                return prev
            if st.st_size > prev.revision[2]:
                log = replace(prev, revision=revision, launches=prev.launches.copy(),
                              workflows=prev.workflows.copy(), completions=prev.completions.copy(),
                              stop_calls=prev.stop_calls.copy())
            else:
                log = TaskLog(generation, revision)
        else:
            log = TaskLog(generation, revision)
        f.seek(log.offset)
        while log.offset < st.st_size:
            raw = f.readline(st.st_size - log.offset)
            if not raw.endswith(b"\n"):
                break
            log.offset += len(raw)
            notification = b"<task-notification>" in raw
            stop_call = b'"tool_use"' in raw and (b'"TaskStop"' in raw or b'"KillShell"' in raw)
            result = (log.stop_calls and b'"tool_result"' in raw) or (b'"toolUseResult"' in raw and any(
                field in raw for field in (b'"backgroundTaskId"', b'"timeoutMs"', b'"async_launched"',
                                           b'"revivedAgentId"', b'"resumedAgentId"', b'"task_id"',
                                           b'"taskId"', b'"shell_id"', b'"shellId"')))
            if not (notification or stop_call or result or
                    (child and (log.started is None or b'"assistant"' in raw))):
                continue
            try:
                r = fastjson.loads(raw)
            except ValueError:
                continue
            if not isinstance(r, dict) or (not child and r.get("isSidechain")):
                continue
            ts = _epoch(r.get("timestamp"))
            if child and log.started is None:
                log.started = ts
            if not ts:
                continue
            kind = r.get("type")
            message = r.get("message")
            message = message if isinstance(message, dict) else {}
            content = message.get("content")
            blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
            if kind == "assistant":
                if child:
                    _agent_response(log, message, r.get("isApiErrorMessage"), ts)
                if stop_call:
                    for block in blocks:
                        if block.get("type") == "tool_use" and block.get("name") in ("TaskStop", "KillShell"):
                            target = _stop_target(block.get("input"))
                            if target and isinstance(block.get("id"), str):
                                log.stop_calls[block["id"]] = target
            done = _task_notification(r) if notification else None
            if done:
                log.record_completion(done, ts)
            if kind != "user" or not result:
                continue
            tur = r.get("toolUseResult")
            results = [b for b in blocks if b.get("type") == "tool_result"]
            if isinstance(tur, dict) and not any(b.get("is_error") for b in results):
                task_id = _task_launch(tur, include_agents=not child)
                if isinstance(task_id, str) and task_id:
                    tool_id = results[0].get("tool_use_id") if results else None
                    log.launches[task_id] = (tool_id, ts)
                    run_id = tur.get("runId")
                    if (not child and tur.get("taskType") == "local_workflow"
                            and isinstance(run_id, str) and WORKFLOW_ID.fullmatch(run_id)):
                        name = tur.get("workflowName")
                        log.workflows[task_id] = (run_id, name[:200] if isinstance(name, str) and name else "Workflow")
                    else:
                        log.workflows.pop(task_id, None)
                stopped = _stop_target(tur)
                if stopped and re.match(r"(?:successfully )?(?:stopped|killed)\b",
                                        str(tur.get("message", "")), re.I):
                    log.record_completion((stopped, None), ts)
            for block in results:
                stopped = log.stop_calls.pop(block.get("tool_use_id"), None)
                if stopped and not block.get("is_error"):
                    log.record_completion((stopped, None), ts)
        _task_logs[cache_id] = log
        _task_logs.move_to_end(cache_id)
        if len(_task_logs) > 128:
            _task_logs.popitem(last=False)
        return log


@lru_cache(maxsize=1024)
def workflow_agent_tokens(path, revision):
    return task_log(path, child=True).tokens


def texts(path, pos):
    """The complete text blocks of the record at byte offset pos: rows carry at most MAX_TEXT characters."""
    with open(path, "rb") as f:
        f.seek(pos)
        record = fastjson.loads(f.readline())
    content = (record.get("message") or {}).get("content")
    queued = record.get("attachment") or {}
    if record.get("type") == "attachment" and queued.get("type") == "queued_command":
        content = queued.get("prompt")   # a message sent while Claude was working
    return [b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text"] if isinstance(
        content, list) else [content] if isinstance(content, str) else []


_rewrites = {}       # path -> how often sess rewrote it in place: open pages reload the whole conversation


def forget(path):
    """The file was rewritten, not appended to: drop what was read from it incrementally."""
    _rewrites[path] = _rewrites.get(path, 0) + 1
    with _active_chains_lock:
        _active_chains.pop(path, None)
    with _task_logs_lock:
        for cache_id in [c for c in _task_logs if path in (c if isinstance(c, tuple) else (c,))]:
            _task_logs.pop(cache_id, None)


def edited(data, edits):
    """The file's bytes with these texts replaced: [(pos, old, new)], pos a record's byte offset as rows give it,
    old the whole current text of one of its text parts (a prompt, or a text block of an answer). Only that text
    changes; every other byte stays. -> (new bytes, offset of the first change). Raises ValueError when a record
    isn't there or no longer says `old`."""
    out, cursor, first = [], 0, None
    for pos, old, new in sorted(edits, key=lambda e: e[0]):
        if pos < cursor or pos >= len(data) or (pos and data[pos - 1:pos] != b"\n"):
            raise ValueError("a message moved: refresh the conversation and edit again")
        end = data.find(b"\n", pos)
        end = len(data) if end < 0 else end
        record = fastjson.loads(data[pos:end])
        message = record.get("message") or {}
        key = "content"
        queued = record.get("attachment") or {}
        if record.get("type") == "attachment" and queued.get("type") == "queued_command" and not record.get(
                "isSidechain"):
            message, key = queued, "prompt"   # a message sent while Claude was working keeps its text here
        elif record.get("type") not in ("user", "assistant") or record.get("isSidechain"):
            raise ValueError("only your messages and Claude's answers can be edited")
        content = message.get(key)
        if isinstance(content, str) and content == old:
            message[key] = new
        else:
            block = next((b for b in content if isinstance(b, dict) and b.get("type") == "text"
                          and b.get("text") == old), None) if isinstance(content, list) else None
            if block is None:
                raise ValueError("a message changed since you opened it: refresh the conversation and edit again")
            block["text"] = new
        out += [data[cursor:pos], json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode()]
        cursor = end
        first = pos if first is None else first
    out.append(data[cursor:])
    return b"".join(out), first


def cache_point(path, pos):
    """Where the cache can still be read up to, for an edit at the record at pos: Claude saves a point at the end
    of each request it sends, that is after a prompt or a tool result. The first prompt of a conversation gets
    none of its own (only the system prompt before it). -> (offset of that record or None, tokens up to it,
    when it was written)."""
    point = None
    users = 0
    with open(path, "rb") as f:
        offset = 0
        for line in f:
            here, offset = offset, offset + len(line)
            if here >= pos:
                break
            try:
                record = fastjson.loads(line)
            except ValueError:
                continue
            if record.get("type") != "user" or record.get("isSidechain") or record.get("isMeta"):
                continue
            content = (record.get("message") or {}).get("content")
            if human_input(record) or (isinstance(content, list) and any(
                    isinstance(b, dict) and b.get("type") == "tool_result" for b in content)):
                users += 1
                point = here
        if point is None or users < 2 and human_input_at(path, point):
            return None, 0, None
        f.seek(point)
        when = None
        for line in f:
            try:
                record = fastjson.loads(line)
            except ValueError:
                continue
            when = when or record.get("timestamp")
            usage = (record.get("message") or {}).get("usage")
            if record.get("type") == "assistant" and not record.get("isSidechain") and usage:
                return point, sum(usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens",
                                                              "cache_creation_input_tokens")), when
    return None, 0, None


def human_input_at(path, pos):
    with open(path, "rb") as f:
        f.seek(pos)
        try:
            return bool(human_input(fastjson.loads(f.readline())))
        except ValueError:
            return False


def steps_after(path, pos):
    """About how many of the API's cache positions lie from the record at pos to the end. The cache looks back at
    most 20 of them for an earlier saved point; runs of tool calls, and of tool results, count as one."""
    steps, last = 0, None
    with open(path, "rb") as f:
        f.seek(pos)
        for line in f:
            try:
                record = fastjson.loads(line)
            except ValueError:
                continue
            if record.get("isSidechain") or record.get("type") not in ("user", "assistant", "attachment"):
                continue
            content = (record.get("message") or {}).get("content")
            blocks = content if isinstance(content, list) else [content]
            for block in blocks:
                kind = block.get("type") if isinstance(block, dict) else "text"
                if kind in ("tool_use", "tool_result") and kind == last:
                    continue
                steps, last = steps + 1, kind
    return steps


def image(path, pos, i, j=None):
    """-> (media_type, bytes) of the i-th content block (an image) of the record at byte offset pos;
    with j, the j-th block inside the i-th block (an image a tool returned, e.g. Read of a screenshot)"""
    import base64
    with open(path, "rb") as f:
        f.seek(pos)
        r = fastjson.loads(f.readline())
    # A message sent while Claude was working is a queued_command attachment: its blocks are in "prompt".
    blocks = (r.get("message") or {}).get("content")
    if not isinstance(blocks, list):
        blocks = (r.get("attachment") or {}).get("prompt")
    b = (blocks if isinstance(blocks, list) else [])[i]
    if j is not None:
        inner = b.get("content") if isinstance(b, dict) and b.get("type") == "tool_result" else None
        if not isinstance(inner, list):
            raise ValueError("not a tool result with images")
        b = inner[j]
    src = b.get("source") or {}
    if b.get("type") != "image" or src.get("type") != "base64":
        raise ValueError("not an inline image")
    return src.get("media_type") or "image/png", base64.b64decode(src.get("data", ""))


def distill_chain_prompts(path, start, uuid, leaf):
    """Follow parents from the record `uuid` (written after `start`) back to the record whose parent is `leaf`.
    -> (the human prompts on that path, oldest first, as text; whether the path reached `leaf`)"""
    records = {}
    with open(path, "rb") as stream:
        end = _line_boundary(stream, os.fstat(stream.fileno()).st_size)
        for _, r in _parse(stream, start, end):
            if isinstance(r, dict) and r.get("uuid") and not r.get("isSidechain"):
                inp = human_input(r)
                records[r["uuid"]] = (r.get("parentUuid"), inp[0] if inp is not None else None)
    prompts, node = [], uuid
    for _ in range(len(records) + 1):
        if node not in records:
            return prompts[::-1], False
        parent, text = records[node]
        if text is not None:
            prompts.append(text)
        if parent == leaf:
            return prompts[::-1], True
        node = parent
    return prompts[::-1], False
