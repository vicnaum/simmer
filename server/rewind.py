"""Fork a Claude transcript immediately before a selected human prompt."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

import driver
import transcript


# Remote links, spend and request journals belong to the source session.
_SESSION_ONLY = {"bridge-session", "continued-in", "cost-state", "data-flow-records", "rate_limit_event",
                 "api-request", "api-request-blob", "api-request-shape"}


def _prompt(src, pos):
    if type(pos) is not int or not 0 <= pos < os.fstat(src.fileno()).st_size:
        raise ValueError("Invalid prompt position")
    if pos:
        src.seek(pos - 1)
        if src.read(1) != b"\n":
            raise ValueError("Invalid prompt position")
    raw = src.readline()
    record = json.loads(raw) if raw.endswith(b"\n") else None
    inp = transcript.human_input(record) if isinstance(record, dict) and record.get("uuid") else None
    if inp is None:
        raise ValueError("This record is no longer an editable user message")
    return record, inp


def read_prompt(path, pos):
    """Return the complete edit text and inline image indices for a prompt bubble."""
    with open(path, "rb") as src:
        record, (text, images) = _prompt(src, pos)
    if images:
        clean_text = driver.without_image_marks(text, len(images))
        if clean_text is not None:
            text = clean_text
    indices = [i for i, block in enumerate(record["message"]["content"])
               if isinstance(block, dict) and block.get("type") == "image"] if images else []
    return {"uuid": record["uuid"], "text": text, "images": indices}


def _write(out, record):
    out.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def fork(path, pos, uuid, *, verify):
    """Verify a new sibling transcript before publishing it. Return its session ID."""
    source = Path(path).absolute()
    sid = str(uuid4())
    origin = {"sessionId": source.stem, "messageUuid": uuid, "operation": "rewind"}
    with source.open("rb") as src, tempfile.TemporaryDirectory(prefix=".rewind-", dir=source.parent) as tmp:
        before = os.fstat(src.fileno())
        target, _ = _prompt(src, pos)
        if target["uuid"] != uuid or target.get("sessionId") != source.stem:
            raise ValueError("The selected message changed. Open the editor again.")
        src.seek(0)
        staged = Path(tmp) / (sid + ".jsonl")
        has_resume_record = False
        with staged.open("x", encoding="utf-8") as out:
            # Keep lineage and cwd visible even when the first prompt was selected.
            _write(out, {"type": "rewind-origin", "sessionId": sid, "forkedFrom": origin,
                         "cwd": target.get("cwd"), "permissionMode": target.get("permissionMode")})
            while src.tell() < pos:
                raw = src.readline()
                if not raw.endswith(b"\n") or src.tell() > pos:
                    raise ValueError("The transcript changed while forking")
                if not raw.strip():
                    continue
                record = json.loads(raw)
                kind = record.get("type")
                if (kind in _SESSION_ONLY or record.get("subtype") == "rate_limit_event"
                        or uuid in (record.get("messageId"), record.get("leafUuid"))):
                    continue
                if "sessionId" in record:
                    record["sessionId"] = sid
                if record.get("session_id") == source.stem:
                    record["session_id"] = sid
                if kind in ("user", "assistant") and record.get("uuid"):
                    record["forkedFrom"] = {**origin, "messageUuid": record["uuid"]}
                    if not record.get("isSidechain"):
                        has_resume_record = True
                if kind == "last-prompt" and record.get("leafUuid"):
                    has_resume_record = True
                _write(out, record)
            if not has_resume_record:
                # Claude's background dispatcher needs a resumable leaf even for an empty prefix.
                # A metadata-only turn duration gives it one without adding conversation text.
                leaf = str(uuid4())
                _write(out, {"type": "last-prompt", "sessionId": sid, "leafUuid": leaf})
                _write(out, {"parentUuid": None, "isSidechain": False, "type": "system",
                             "subtype": "turn_duration", "uuid": leaf, "cwd": target.get("cwd"),
                             "timestamp": target.get("timestamp") or datetime.now(timezone.utc).isoformat(),
                             "sessionId": sid, "isMeta": True, "durationMs": 0, "messageCount": 0})
        staged.chmod(0o600)
        verify(staged)
        after = source.stat()
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError("The transcript changed while forking. Try again when it is idle.")
        import claude_profiles
        claude_profiles.inherit(source.stem, sid, source)
        os.link(staged, source.with_name(staged.name))
    return sid
