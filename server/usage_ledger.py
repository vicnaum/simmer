"""Passive usage accounting over Claude and Codex files. No provider calls.

The SQLite index commits normalized records and transcript offsets together.
It stores metadata and counts only, and retains observed meter points when
statusline snapshots are replaced. Call refresh periodically to sample them.
"""

from collections import Counter, defaultdict
from contextlib import closing, contextmanager, ExitStack
import ctypes
from dataclasses import dataclass, fields, replace
from datetime import datetime
import errno
import fcntl
from functools import lru_cache
import hashlib
import json
import fastjson
import math
import os
from pathlib import Path
import claude_profiles
import re
import shutil
import sqlite3
import stat
from statistics import median
import subprocess
import sys
import time
import uuid

import transcript


_CLAUDE_ROWS = re.compile(rb'"(?:assistant|user|custom-title|ai-title|rate_limit_event|turn_duration|attachment)"')
_CODEX_ROWS = re.compile(rb'"(?:session_meta|turn_context|event_msg|token_usage_record|response_item|rate_limit_event)"')
_CODEX_ITEMS = re.compile(rb'"(?:task_started|task_complete|turn_aborted|user_message|token_count|rate_limit_event|'
                          rb'function_call|custom_tool_call|web_search_call|image_generation_call|local_shell_call|'
                          rb'computer_call|mcp_call|file_search_call|shell_call)"')
_WEEK = 7 * 86400


def timestamp(value):
    if type(value) in (float, int):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def object_of(value):
    return value if isinstance(value, dict) else {}


def count(value):
    return value if type(value) is int and value >= 0 else None


def token_value(data, *keys):
    return next((data[key] for key in keys if count(data.get(key)) is not None), None)


@dataclass(frozen=True)
class TokenCounts:
    input: int = 0
    cache_5m: int = 0
    cache_1h: int = 0
    cache_unsplit: int = 0
    cache_read: int = 0
    output: int = 0
    thinking: int | None = None  # subset of output

    @property
    def total(self):
        return sum(getattr(self, key) for key in _BILLABLE)


_TOKEN_FIELDS = tuple(field.name for field in fields(TokenCounts))
_BILLABLE = _TOKEN_FIELDS[:-1]


def add_tokens(samples):
    totals = Counter()
    has_thinking = False
    for sample in samples:
        for key in _TOKEN_FIELDS:
            value = getattr(sample, key)
            if value is not None:
                totals[key] += value
        has_thinking |= sample.thinking is not None
    return TokenCounts(*(totals[key] for key in _BILLABLE), totals["thinking"] if has_thinking else None)


def claude_tokens(usage):
    writes = object_of(usage.get("cache_creation"))
    short = token_value(writes, "ephemeral_5m_input_tokens") or 0
    long = token_value(writes, "ephemeral_1h_input_tokens") or 0
    written = token_value(usage, "cache_creation_input_tokens") or 0
    details = object_of(usage.get("output_tokens_details"))
    thinking = token_value(details, "thinking_tokens", "reasoning_tokens")
    if thinking is None:
        thinking = token_value(usage, "thinking_tokens", "reasoning_output_tokens")
    return TokenCounts(token_value(usage, "input_tokens") or 0, short, long, max(0, written - short - long),
                       token_value(usage, "cache_read_input_tokens") or 0,
                       token_value(usage, "output_tokens") or 0, thinking)


_CODEX_TOKEN_KEYS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                    "output_tokens", "reasoning_output_tokens")


def codex_usage(usage):
    return tuple(token_value(usage, key) for key in _CODEX_TOKEN_KEYS) if usage else None


def codex_tokens(usage):
    total_input, cached, written, output, thinking = usage
    cached = cached or 0
    written = written or 0
    return TokenCounts(input=max(0, (total_input or 0) - cached - written),
                       cache_unsplit=written, cache_read=cached, output=output or 0, thinking=thinking)


@dataclass(frozen=True)
class Request:
    id: str
    ts: float
    provider: str
    entrypoint: str
    model: str
    tokens: TokenCounts
    session_id: str = ""
    project: str = ""
    prompt_source: str = ""
    subagent: bool = False
    effort: str | None = None
    request_count: int = 1
    tool_ids: frozenset = frozenset()
    synthetic: bool = False
    unknown_input: bool = False


@dataclass(frozen=True)
class Turn:
    ts: float
    end: float
    duration: float
    provider: str
    entrypoint: str
    model: str
    effort: str | None
    session_id: str
    project: str
    prompt_source: str
    subagent: bool
    synthetic: bool
    complete: bool
    requests: int
    tool_calls: int
    tokens: TokenCounts


@dataclass(frozen=True)
class MeterPoint:
    ts: float
    provider: str
    window: str
    pool: str
    used_pct: float
    resets_at: float | None


@dataclass(frozen=True)
class Dataset:
    requests: list[Request]
    turns: list[Turn]
    meters: list[MeterPoint]


def _window(name):
    if name in ("seven_day", "sevenDay", "weekly", "7-day", "7d"):
        return "weekly"
    if name in ("five_hour", "fiveHour", "5-hour", "5h"):
        return "5-hour"
    return None


def _meter_rows(provider, ts, limits):
    if ts is None:
        return
    if provider == "codex":
        pool = limits.get("limit_id") or limits.get("limitId") or "codex"
        windows = [(name, object_of(limits.get(name))) for name in ("primary", "secondary")]
    else:
        pool = "account"
        windows = [(key, meter) for key, meter in limits.items() if isinstance(meter, dict)]
        label = limits.get("rate_limit_type") or limits.get("rateLimitType") or limits.get("window")
        if label:
            windows.append((label, limits))
    for name, meter in windows:
        window = _window(name)
        if provider == "codex":
            minutes = meter.get("window_minutes") or meter.get("windowDurationMins")
            window = {300: "5-hour", 10080: "weekly"}.get(minutes)
        if not window:
            continue
        used = next((meter[k] for k in ("used_percentage", "used_percent", "usedPercent", "usedPercentage")
                     if type(meter.get(k)) in (int, float)), None)
        if used is None and type(meter.get("utilization")) in (int, float):
            used = 100 * meter["utilization"]
        if used is not None and 0 <= used <= 100:
            reset = timestamp(meter.get("resets_at") or meter.get("resetsAt"))
            yield (provider, window, str(pool), ts, float(used), reset)


def _limits(row):
    for key in ("rate_limits", "rateLimits", "rate_limit_info", "rateLimitInfo", "rate_limit"):
        if isinstance(row.get(key), dict):
            return row[key]
    return row


def _prompt_source(row):
    origin = transcript.origin_kind({"origin": object_of(row.get("origin"))}) or row.get("turnOrigin")
    if origin == "peer":
        return "peer"
    source = row.get("promptSource")
    if origin == "human" and source == "system":
        source = "typed"        # sent through sess's mod
    if origin not in (None, "human", "sdk") or source == "system":
        return None
    candidate = dict(row, isSidechain=False) if row.get("isSidechain") else row
    if transcript.human_input(candidate):
        return source or origin or "human"
    if origin is None and transcript.PEER_PREFIX.match(transcript.text_of(
            object_of(row.get("message")).get("content")).strip()):
        return "peer"
    return None


def _claude_event(row, pos, ts):
    kind = row.get("type")
    if kind == "rate_limit_event" or row.get("subtype") == "rate_limit_event":
        payload = object_of(row.get("payload")) or row
        return "meter", _limits(payload)
    if kind in ("custom-title", "ai-title"):
        title = row.get("customTitle") or row.get("aiTitle") or row.get("title")
        if isinstance(title, str) and title.strip().startswith("scratch-measure-"):
            return "synthetic", {}
    if kind == "user" and ts is not None:
        if row.get("isMeta") or row.get("isCompactSummary"):
            return None
        source = _prompt_source(row)
        if source:
            return "prompt", {"source": source, "project": row.get("cwd"), "entrypoint": row.get("entrypoint"),
                              "side": bool(row.get("isSidechain"))}
    if kind == "system" and row.get("subtype") == "turn_duration" and ts is not None:
        return "end", {"duration_ms": count(row.get("durationMs")), "side": bool(row.get("isSidechain"))}
    if kind == "assistant" and ts is not None:
        message = object_of(row.get("message"))
        usage = object_of(message.get("usage"))
        model = message.get("model")
        if not message or not model or model == "<synthetic>" or row.get("isApiErrorMessage"):
            return None
        tools = [str(block.get("id") or f"{row.get('uuid') or pos}:{i}")
                 for i, block in enumerate(message.get("content") or [])
                 if isinstance(block, dict) and block.get("type") == "tool_use"]
        ident = message.get("id") or row.get("requestId") or row.get("uuid") or str(pos)
        return "request", {"id": ident, "model": model, "entrypoint": row.get("entrypoint"),
                           "session": row.get("sessionId") or row.get("session_id"), "project": row.get("cwd"),
                           "effort": row.get("perTurnEffort") or row.get("effort"), "tools": tools,
                           "usage": list(vars(claude_tokens(usage)).values()), "stop": message.get("stop_reason"),
                           "side": bool(row.get("isSidechain")), "has_usage": bool(usage),
                           "zero_cache": usage.get("cache_read_input_tokens") == 0
                                         and usage.get("cache_creation_input_tokens") == 0,
                           "copy": object_of(row.get("forkedFrom")).get("sessionId")}
    return None


def _codex_event(row, pos, ts):
    kind = row.get("type")
    payload = object_of(row.get("payload"))
    subtype = payload.get("type")
    if kind == "session_meta":
        source = payload.get("source") or payload.get("thread_source")
        subagent = isinstance(source, dict) and "subagent" in source
        parent = payload.get("parent_thread_id")
        return "meta", {"id": payload.get("id") or payload.get("session_id"), "project": payload.get("cwd"),
                        "entrypoint": ("subagent" if subagent else source if isinstance(source, str) else None),
                        "subagent": bool(subagent or parent), "parent": parent,
                        "created": timestamp(payload.get("timestamp")),
                        "fork": payload.get("forked_from_id")}
    if kind == "turn_context":
        return "context", {key: payload.get(key) for key in ("model", "effort", "turn_id", "cwd")}
    if kind == "token_usage_record" and ts is not None:
        usage = codex_usage(object_of(payload.get("usage")))
        if usage:
            return "request", {"id": payload.get("response_id") or str(pos), "model": payload.get("model"),
                               "session": payload.get("thread_id") or payload.get("session_id"),
                               "turn_id": payload.get("turn_id"), "usage": usage,
                               "thread_usage": codex_usage(object_of(payload.get("thread_token_usage")))}
    if kind == "event_msg" and ts is not None:
        if subtype in ("task_started", "user_message"):
            return "prompt", {"turn_id": payload.get("turn_id"), "source": "human",
                              "explicit": subtype == "task_started"}
        if subtype in ("task_complete", "turn_aborted"):
            return "end", {"turn_id": payload.get("turn_id"), "duration_ms": count(payload.get("duration_ms")),
                           "aborted": subtype == "turn_aborted"}
        if subtype == "token_count":
            info = object_of(payload.get("info"))
            last = codex_usage(object_of(info.get("last_token_usage")))
            total = codex_usage(object_of(info.get("total_token_usage")))
            if last or total:
                return "counter", {"last": last, "total": total,
                                   "includes_reasoning": info.get("last_usage_includes_reasoning")}
    if kind == "response_item" and subtype in _TOOL_TYPES:
        return "tool", {"id": payload.get("call_id") or payload.get("id") or str(pos)}
    return None


_TOOL_TYPES = {"function_call", "custom_tool_call", "web_search_call", "image_generation_call",
               "local_shell_call", "computer_call", "mcp_call", "file_search_call", "shell_call"}


def _loads(raw):
    try:
        return object_of(fastjson.loads(raw))
    except (ValueError, RecursionError):
        return {}


_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
  id INTEGER PRIMARY KEY, path TEXT UNIQUE, provider TEXT, signature TEXT, offset INTEGER,
  head BLOB, anchor BLOB
);
CREATE TABLE IF NOT EXISTS events (
  file_id INTEGER REFERENCES files(id) ON DELETE CASCADE,
  pos INTEGER, ts REAL, kind TEXT, data TEXT, PRIMARY KEY (file_id, pos)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS event_times ON events(ts, file_id);
CREATE TABLE IF NOT EXISTS meters (
  provider TEXT, window TEXT, pool TEXT, ts REAL, used REAL, resets REAL,
  PRIMARY KEY (provider, window, pool, ts, used, resets)
);
"""


def _digest(stream, start, end):
    stream.seek(start)
    return hashlib.blake2b(stream.read(end - start), digest_size=16).digest()


def _signature(stat):
    return (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)


class Ledger:
    """Local collector. Paths may be injected for fixtures or relocated homes."""

    def __init__(self, claude_home=None, codex_home=None, sess_dir=None):
        self.claude_home = Path(claude_home or os.environ.get("SESS_CLAUDE_HOME", "~/.claude")).expanduser()
        self.codex_home = Path(codex_home or os.environ.get("CODEX_HOME", "~/.codex")).expanduser()
        self.sess_dir = Path(sess_dir or os.environ.get("SESS_DIR") or self.claude_home / "sess").expanduser()
        self.db = self.sess_dir / "usage" / "ledger.sqlite3"

    def __enter__(self):
        self.db.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.conn = sqlite3.connect(self.db, timeout=60, isolation_level=None)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(_SCHEMA + _API_SCHEMA)
        return self

    def __exit__(self, *exc):
        self.conn.close()

    def _record_meters(self, provider, ts, limits):
        # A sentinel makes a missing reset comparable under SQLite's UNIQUE semantics.
        self.conn.executemany("INSERT OR IGNORE INTO meters VALUES (?, ?, ?, ?, ?, ?)",
                              ((*point[:5], point[5] if point[5] is not None else -1)
                               for point in _meter_rows(provider, ts, limits)))

    def _upgrade_claude_meters(self, profiles, launches):
        # Pre-upgrade status samples carry no SID. The original snapshots
        # may already have been overwritten, so exact matches cannot repair
        # the historical series. Quarantine it once in the refresh transaction.
        if self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='legacy_claude_meters'").fetchone():
            return
        mixed = (len(profiles) > 1
                 or any(object_of(entry).get("account_history") for entry in launches.values())
                 or self.conn.execute("SELECT 1 FROM meters WHERE provider='claude-b' LIMIT 1").fetchone() is not None
                 or any(claude_profiles.saved(p.name, self.sess_dir) == "b"
                        for p in (self.sess_dir / "claude-accounts").glob("*") if p.is_file()))
        self.conn.execute("""CREATE TABLE legacy_claude_meters AS SELECT * FROM meters
                             WHERE provider IN ('claude','claude-b') AND ?""", (mixed,))
        if mixed:
            self.conn.execute("DELETE FROM meters WHERE provider IN ('claude','claude-b')")
            # Force each available transcript to repopulate its own meter events.
            self.conn.execute("UPDATE files SET signature='[]' WHERE provider IN ('claude','claude-b')")

    def refresh(self):
        """Ingest file appends and current status snapshots in one transaction."""
        self.conn.execute("BEGIN IMMEDIATE")
        stats = Counter(files=0, changed=0, bytes_read=0, unreadable=0)
        try:
            profiles = claude_profiles.configured(home=self.claude_home, state=self.sess_dir)
            try:
                launches = _loads((self.sess_dir / "launched.json").read_bytes())
            except FileNotFoundError:
                launches = {}
            self._upgrade_claude_meters(profiles, launches)
            known = {row[0]: row[1:] for row in self.conn.execute(
                "SELECT path,id,signature,offset,head,anchor FROM files")}
            shared = claude_profiles.shared(profiles)
            if shared:
                profiles = profiles[:1]
            roots = [("claude" if profile.id == "a" else "claude-b", profile.home / "projects")
                     for profile in profiles]
            for provider, root in [*roots, ("codex", self.codex_home / "sessions")]:
                for path in root.rglob("*.jsonl"):
                    if not shared and provider == "claude-b" and not path.resolve().is_relative_to(root):
                        continue
                    moves = []
                    if provider != "codex":
                        sid = _claude_location(path)[0]
                        moves = object_of(launches.get(sid)).get("account_history", [])
                    if shared and provider != "codex":
                        provider = "claude-b" if claude_profiles.saved(sid, self.sess_dir) == "b" else "claude"
                        # Discovery can precede the first registry record for a new worker.
                        if str(path) in known:
                            self.conn.execute("UPDATE files SET provider=? WHERE path=? AND provider<>?",
                                              (provider, str(path), provider))
                    stats["files"] += 1
                    try:
                        with path.open("rb") as stream:
                            self.conn.execute("SAVEPOINT source_scan")
                            try:
                                read = self._scan(path, stream, provider, known.get(str(path)), moves)
                            except OSError:
                                self.conn.execute("ROLLBACK TO source_scan")
                                raise
                            finally:
                                self.conn.execute("RELEASE source_scan")
                    except OSError:
                        stats["unreadable"] += 1
                        continue
                    if read is not None:
                        stats["changed"] += 1
                        stats["bytes_read"] += read
            for path in (self.sess_dir / "status").glob("*.json"):
                try:
                    snap = _loads(path.read_bytes())
                except OSError:
                    continue
                ts = timestamp(snap.get("ts"))
                account = claude_profiles.snapshot_account(path.stem, dict(snap, ts=ts), launches, self.sess_dir)
                provider = "claude-b" if account == "b" else "claude"
                self._record_meters(provider, ts, _limits(snap))
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise
        return dict(stats)

    def _scan(self, path, stream, provider, old, moves=()):
        signature = _signature(os.fstat(stream.fileno()))
        # A transfer changes attribution even if no bytes were appended. Include
        # its time boundaries in the file version used by both incremental caches.
        if moves:
            boundaries = [(m["at"], m["account"], m["target"]) for m in moves]
            signature = (*signature[:-1], json.dumps(boundaries), signature[-1])
        size = signature[-1]
        offset = 0
        if old is None:
            file_id = self.conn.execute("INSERT INTO files(path,provider) VALUES (?,?)",
                                        (str(path), provider)).lastrowid
        else:
            file_id, saved, saved_offset, head, anchor = old
            previous = tuple(fastjson.loads(saved))
            if signature == previous:
                return None
            if (signature[:2] == previous[:2] and signature[4:-1] == previous[4:-1] and size > previous[-1]
                    and head == _digest(stream, 0, min(saved_offset, 64))
                    and anchor == _digest(stream, max(0, saved_offset - 128), saved_offset)):
                offset = saved_offset
            else:
                self.conn.execute("DELETE FROM events WHERE file_id=?", (file_id,))
        start = offset
        stream.seek(offset)
        events = []
        is_claude = provider != "codex"
        # Older forks copied source-account meters without tagging the meter
        # itself. Discard readings in the inherited prefix (including any
        # before the first copied message), retaining new local readings.
        initial_meters = []
        copied_prefix = False
        local_turn = bool(offset)
        while offset < size:
            raw = stream.readline(size - offset)
            if not raw.endswith(b"\n"):
                break
            pos = offset
            offset += len(raw)
            if is_claude:
                if not _CLAUDE_ROWS.search(raw):
                    continue
            elif (not _CODEX_ROWS.search(raw[:250])
                  or (b'"event_msg"' in raw[:250] or b'"response_item"' in raw[:250])
                  and not _CODEX_ITEMS.search(raw[:500])):
                continue
            row = _loads(raw)
            if not row:
                continue
            ts = timestamp(row.get("timestamp"))
            payload = object_of(row.get("payload"))
            kind = row.get("type")
            if is_claude and kind in ("user", "assistant"):
                if object_of(row.get("forkedFrom")).get("sessionId"):
                    copied_prefix = True
                    initial_meters.clear()
                else:
                    local_turn = True
            if not is_claude and (kind == "rate_limit_event" or payload.get("type") in
                                  ("token_count", "rate_limit_event")):
                self._record_meters(provider, ts, _limits(payload or row))
            event = (_claude_event if is_claude else _codex_event)(row, pos, ts)
            if event:
                category, detail = event
                billed = provider
                if moves and ts is not None:
                    account = claude_profiles.account_at(moves, ts)
                    billed = "claude-b" if account == "b" else "claude"
                    if category == "request":
                        detail["provider"] = billed
                if category == "meter":
                    if local_turn:
                        self._record_meters(billed, ts, detail)
                    elif not copied_prefix:
                        initial_meters.append((billed, ts, detail))
                else:
                    events.append((file_id, pos, ts, category, json.dumps(detail, separators=(",", ":"))))
        for sample in initial_meters:
            self._record_meters(*sample)
        self.conn.executemany("INSERT INTO events VALUES (?,?,?,?,?)", events)
        self.conn.execute("UPDATE files SET signature=?, offset=?, head=?, anchor=? WHERE id=?",
                          (json.dumps(signature), offset, _digest(stream, 0, min(offset, 64)),
                           _digest(stream, max(0, offset - 128), offset), file_id))
        return offset - start

    def read(self, since, until):
        """Return deduplicated requests and turns in the requested half-open range."""
        self.conn.execute("BEGIN")
        try:
            return _read_dataset(self.conn, since, until, self._codex_synthetic())
        finally:
            self.conn.rollback()

    def _codex_synthetic(self):
        sessions = set()
        try:
            with (self.codex_home / "session_index.jsonl").open("rb") as stream:
                for line in stream:
                    row = _loads(line)
                    name = row.get("thread_name") or row.get("name")
                    if isinstance(name, str) and name.startswith("scratch-measure-") and row.get("id"):
                        sessions.add(row["id"])
        except OSError:
            pass
        return sessions

    def read_period(self, provider, *, now=None, rates=None):
        """Read the current provider week from a single, read-only snapshot."""
        now = time.time() if now is None else now
        pool = {"claude": "account", "claude-b": "account", "codex": "codex"}[provider]
        with closing(sqlite3.connect(self.db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            conn.execute("BEGIN")
            meter = conn.execute("""SELECT ts,used,resets FROM meters
                WHERE provider=? AND window='weekly' AND pool=? AND ts<=?
                ORDER BY ts DESC, resets DESC, used DESC LIMIT 1""", (provider, pool, now)).fetchone()
            if not meter:
                return None
            measured, used, resets = meter
            if resets is None or not resets - _WEEK <= now < resets:
                return None
            since = resets - _WEEK
            synthetic = self._codex_synthetic() if provider == "codex" else set()
            data = _read_dataset(conn, since, now, synthetic, provider=provider)
        return {"since": since, "resets": resets, "measured": measured, "used_pct": used, "as_of": now,
                **_summarize_period(data.requests, provider, rates)}

    def read_finished_period(self, provider, *, now=None, rates=None):
        """Read the last provider week that is over: its final meter reading and the usage up to it."""
        now = time.time() if now is None else now
        pool = {"claude": "account", "claude-b": "account", "codex": "codex"}[provider]
        with closing(sqlite3.connect(self.db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            conn.execute("BEGIN")
            # An account's weeks don't overlap. A reading of the other account's meter can be filed here by mistake,
            # so of overlapping weeks only the one with the most readings counts.
            weeks = conn.execute("""SELECT resets,count(*) FROM meters
                WHERE provider=? AND window='weekly' AND pool=? AND resets IS NOT NULL
                GROUP BY resets ORDER BY resets DESC""", (provider, pool)).fetchall()
            week = next((resets for resets, readings in weeks if resets <= now and not any(
                more > readings and abs(other - resets) < _WEEK for other, more in weeks)), None)
            meter = week and conn.execute("""SELECT ts,used,resets FROM meters
                WHERE provider=? AND window='weekly' AND pool=? AND resets=? AND ts<resets
                ORDER BY ts DESC, used DESC LIMIT 1""", (provider, pool, week)).fetchone()
            if not meter:
                return None
            measured, used, resets = meter
            since = resets - _WEEK
            synthetic = self._codex_synthetic() if provider == "codex" else set()
            data = _read_dataset(conn, since, measured, synthetic, provider=provider)
        return {"since": since, "resets": resets, "measured": measured, "used_pct": used,
                **_summarize_period(data.requests, provider, rates)}

    def collect_api_bodies(self, *, now=None):
        """Ingest and retire raw Claude API bodies from the dedicated directory."""
        with (self.db.parent / "api-bodies.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            collector = _ApiBodyCollector(self.conn, self.sess_dir / "apibodies",
                                          time.time() if now is None else now)
            return collector.collect()

    def api_request_report(self, since, until):
        """Summarize already ingested request metadata in a half-open date range."""
        return _api_request_report(self.conn, since, until)


@dataclass
class _TurnState:
    start: float
    source: str
    session: str
    project: str
    entrypoint: str
    end: float | None = None
    duration: float | None = None
    complete: bool = False
    tools: set | None = None
    explicit: bool = False
    id: str | None = None

    def finish(self, at, duration_ms, complete):
        self.end = at
        self.duration = None if duration_ms is None else duration_ms / 1000
        self.complete = complete


@dataclass
class _ObservedRequest:
    request: Request
    turn: _TurnState | None
    original: bool
    has_usage: bool
    zero_cache: bool = False

    @property
    def rank(self):
        return (self.has_usage and self.request.tokens.total > 0, self.original, self.has_usage,
                self.turn is not None, len(self.request.tool_ids))


def _merge_stream(previous, new):
    a, b = previous.request, new.request
    # Streaming rows for the same Claude message can carry provisional usage
    # before the final metadata is written. Cumulative fields are never added.
    tokens = TokenCounts(*(max(getattr(a.tokens, k), getattr(b.tokens, k)) for k in _BILLABLE),
                         max((n for n in (a.tokens.thinking, b.tokens.thinking) if n is not None), default=None))
    writes = max(item.cache_5m + item.cache_1h + item.cache_unsplit for item in (a.tokens, b.tokens))
    tokens = replace(tokens, cache_unsplit=max(0, writes - tokens.cache_5m - tokens.cache_1h))
    previous.request = replace(a, ts=max(a.ts, b.ts), tokens=tokens, tool_ids=a.tool_ids | b.tool_ids)
    previous.has_usage |= new.has_usage
    previous.zero_cache |= new.zero_cache


def _turn_totals(state, requests):
    first = requests[0]
    models = {r.model for r in requests}
    efforts = {r.effort for r in requests}
    entrypoints = {r.entrypoint for r in requests}
    end = max(state.start, state.end or max(r.ts for r in requests))
    tool_ids = (state.tools or set()).union(*(r.tool_ids for r in requests))
    tokens = add_tokens(r.tokens for r in requests)
    if any(r.tokens.thinking is None for r in requests):
        tokens = replace(tokens, thinking=None)
    return Turn(state.start, end, state.duration if state.duration is not None else end - state.start,
                first.provider, entrypoints.pop() if len(entrypoints) == 1 else "mixed",
                models.pop() if len(models) == 1 else "mixed", efforts.pop() if len(efforts) == 1 else None,
                first.session_id, first.project, state.source, first.subagent, first.synthetic,
                state.complete, sum(r.request_count for r in requests), len(tool_ids),
                tokens)


def _claude_location(path):
    # Both direct agents and subagents/workflows/<run>/agent-*.jsonl
    # belong to the SID immediately above the subagents directory.
    for directory in path.parents:
        if directory.name == "subagents":
            return directory.parent.name, directory.parent.parent.name, True
        if directory.name == "projects":
            break
    return path.stem, path.parent.name, False


def _api_usage(conn, sessions):
    # Receipts contain no message id. Keep background summaries and titles
    # out of the match pool, and separate agents from the main conversation.
    result = defaultdict(list)
    sessions = sorted(set(sessions))
    for start in range(0, len(sessions), 500):
        batch = sessions[start:start + 500]
        marks = ",".join("?" for _ in batch)
        for sid, ts, model, source, raw in conn.execute(f"""
                SELECT session_id,ts,model,query_source,response_usage FROM api_requests
                WHERE session_id IN ({marks}) AND response_usage IS NOT NULL""", batch):
            side = (source or "").startswith("agent:")
            if not side and source not in (None, "", "repl_main_thread", "sdk"):
                continue
            try:
                usage = object_of(fastjson.loads(raw))
            except (TypeError, ValueError):
                continue
            if count(usage.get("input_tokens")) is None or count(usage.get("output_tokens")) is None:
                continue
            tokens = claude_tokens(usage)
            result[sid, model, side, tokens.output].append((ts, tokens))
    return result


def _single_agent_files(conn):
    # Agent receipts only identify the parent. A second agent transcript
    # makes nonexact attribution unsafe, even outside the report window.
    agents = {}
    for (name,) in conn.execute("SELECT path FROM files WHERE provider != 'codex' AND path LIKE '%/subagents/%'"):
        parent, _, side = _claude_location(Path(name))
        if side:
            agents[parent] = None if parent in agents else name
    return set(agents.values()) - {None}


def _correct_claude(candidates, api, single_agent):
    # Match after merging streamed chunks, before aggregating turns or costs.
    # Output counts survive the placeholder bug. Response logging sometimes
    # trails the last chunk by several seconds. Reject ambiguous matches.
    groups = defaultdict(list)
    for obs in candidates:
        r = obs.request
        groups[r.session_id, r.subagent, r.model].append(obs)
    for (session, side, model), group in groups.items():
        repeated = Counter()
        cached = set()
        matches = defaultdict(list)
        for i, obs in enumerate(group):
            r = obs.request
            t = r.tokens
            if t.cache_read or t.cache_5m or t.cache_1h or t.cache_unsplit:
                cached.add(i)
            elif t.input:
                repeated[t.input] += 1
            key = session.split("/", 1)[0], model, side, t.output
            # Parallel agents can finish milliseconds apart. Prefer full
            # usage agreement. For serial calls, distinguish a single
            # immediate response from others several seconds away.
            near = [(ts, tokens) for ts, tokens in api.get(key, ())
                    if abs(ts - r.ts) <= (2 if side else 15)]
            exact = [item for item in near if item[1] == t]
            immediate = [item for item in near if not side and abs(item[0] - r.ts) <= 1]
            choices = exact if side and not single_agent else exact or immediate or near
            if len(choices) == 1:
                ts, tokens = choices[0]
                matches[key, ts].append((tokens == t, i, tokens))
        resolved = set()
        for options in matches.values():
            preferred = [option for option in options if option[0]] or options
            if len(preferred) != 1:
                continue
            _, i, tokens = preferred[0]
            obs = group[i]
            obs.request = replace(obs.request, tokens=tokens)
            obs.has_usage = True
            resolved.add(i)
            if tokens.cache_read or tokens.cache_5m or tokens.cache_1h or tokens.cache_unsplit:
                cached.add(i)
        for i, obs in enumerate(group):
            t = obs.request.tokens
            # Older events lost the distinction between absent cache fields
            # and explicit zeros. Only infer it for context-sized inputs.
            if i in resolved or i in cached or not t.input or (not obs.zero_cache and t.input < 4096):
                continue
            if repeated[t.input] > 1 or i - 1 in cached or i + 1 in cached:
                obs.request = replace(obs.request, tokens=replace(t, input=0), unknown_input=True)


def _claude_file(path, events, provider="claude"):
    parent, project, side_file = _claude_location(path)
    side_session = f"{parent}/{path.stem}" if side_file else parent
    states = {}
    found = {}
    for pos, ts, kind, event in events:
        side = event.get("side") or side_file
        state = states.get(side)
        if kind == "prompt":
            states[side] = _TurnState(ts, event["source"], side_session, event.get("project") or project,
                                      event.get("entrypoint") or "unknown")
        elif kind == "end" and state:
            state.finish(ts, event.get("duration_ms"), True)
            states.pop(side, None)
        elif kind == "request":
            ident = event["id"]
            if ident == str(pos):
                ident = f"{side_session}:{pos}"
            session = side_session if side_file else event.get("session") or parent
            request = Request(ident, ts, event.get("provider", provider),
                              event.get("entrypoint") or (state.entrypoint if state else "unknown"),
                              event["model"], TokenCounts(*event["usage"]), session,
                              event.get("project") or (state.project if state else project),
                              state.source if state else "", side, event.get("effort"),
                              tool_ids=frozenset(event["tools"]))
            obs = _ObservedRequest(request, state, not event.get("copy") and
                                   (side_file or session == path.stem), event["has_usage"], event.get("zero_cache", False))
            if ident in found:
                _merge_stream(found[ident], obs)
            else:
                found[ident] = obs
            if state:
                state.complete = event.get("stop") in ("end_turn", "stop_sequence")
                state.end = ts
    return found.values()


def _legacy_usage(event, previous):
    if event["last"] is not None:
        usage = list(event["last"])
    elif previous and event["total"] and all((current or 0) >= (old or 0)
                                             for current, old in zip(event["total"], previous)):
        usage = [(current or 0) - (old or 0) if current is not None else None
                 for current, old in zip(event["total"], previous)]
    else:
        return None
    if event.get("includes_reasoning") is False and usage[4] is not None:
        usage[3] = (usage[3] or 0) + usage[4]
    return usage


def _codex_file(path, events):
    meta = next((event for _, _, kind, event in events if kind == "meta"), {})
    session = meta.get("id") or path.stem
    entrypoint = meta.get("entrypoint") or "unknown"
    project = meta.get("project") or ""
    state = None
    model, effort = None, None
    total = None
    modern_usage = None
    found = {}
    for pos, ts, kind, event in events:
        if kind == "prompt":
            if state and state.explicit and not event["explicit"]:
                continue
            state = _TurnState(ts, event["source"], session, project, entrypoint, tools=set(),
                               explicit=event["explicit"], id=event.get("turn_id"))
        elif kind == "end":
            if state and (not state.id or not event.get("turn_id") or state.id == event["turn_id"]):
                state.finish(ts, event.get("duration_ms"), not event.get("aborted"))
                state = None
        elif kind == "context":
            model, effort = event.get("model"), event.get("effort")
            project = event.get("cwd") or project
        elif kind == "tool" and state:
            state.tools.add(event["id"])
        elif kind in ("request", "counter"):
            if kind == "request":
                usage = event["usage"]
                modern_usage = usage
                total = event.get("thread_usage") or total
                ident = event["id"] if event["id"] != str(pos) else f"{session}:{pos}"
            else:
                current = event.get("total")
                previously = total
                if current is not None:
                    total = current
                # Current Codex logs a durable response record followed by the
                # older UI counter. The latter remains useful as a meter sample.
                if (current is not None and current == previously) or (
                        modern_usage is not None and event.get("last") == modern_usage):
                    modern_usage = None
                    continue
                modern_usage = None
                usage = _legacy_usage(event, previously)
                if not usage or not any(usage):
                    continue
                ident = f"{session}:counter:{ts}:{','.join(str(n) for n in (current or usage))}"
            original = event.get("session") or session
            owning_turn = state if not state or not state.id or not event.get("turn_id") or (
                state.id == event["turn_id"]) else None
            request = Request(ident, ts, "codex", entrypoint, event.get("model") or model or "unknown",
                              codex_tokens(usage), original, project, owning_turn.source if owning_turn else "",
                              bool(meta.get("subagent")), effort)
            found[ident] = _ObservedRequest(request, owning_turn, original == session, True)
            if owning_turn:
                owning_turn.end = ts
    return found.values()


def _request_namespace(provider):
    return "claude" if provider == "claude-b" else provider


def _read_dataset(conn, since, until, codex_synthetic, *, provider=None):
    scope = "WHERE f.provider=?" if provider else ""
    params = (since, until, provider) if provider else (since, until)
    # A shared transcript can span both subscriptions. Filter its requests
    # after reconstructing the stream, not by the current owner of the file.
    if provider in ("claude", "claude-b"):
        scope, params = "WHERE f.provider IN ('claude','claude-b')", (since, until)
    paths = conn.execute(f"""SELECT f.id, f.path, f.provider FROM files f JOIN
        (SELECT DISTINCT file_id FROM events WHERE ts>=? AND ts<?) recent ON f.id=recent.file_id
        {scope} ORDER BY f.id""", params).fetchall()
    claude_synthetic = set()
    if provider != "codex":
        for (name,) in conn.execute("""SELECT DISTINCT f.path FROM events e JOIN files f ON f.id=e.file_id
                                       WHERE e.kind='synthetic'"""):
            path = Path(name)
            claude_synthetic.add(_claude_location(path)[0])
    api = _api_usage(conn, (_claude_location(Path(name))[0] for _, name, kind in paths if kind != "codex"))
    single_agents = _single_agent_files(conn) if provider != "codex" else set()
    canonical = {}
    for file_id, name, file_provider in paths:
        path = Path(name)
        rows = [(pos, ts, kind, fastjson.loads(data)) for pos, ts, kind, data in conn.execute(
            "SELECT pos,ts,kind,data FROM events WHERE file_id=? ORDER BY pos", (file_id,))]
        candidates = (_claude_file(path, rows, file_provider) if file_provider != "codex" else _codex_file(path, rows))
        if file_provider != "codex":
            _correct_claude(candidates, api, name in single_agents)
            synthetic = claude_synthetic
            parent = _claude_location(path)[0]
        else:
            synthetic = codex_synthetic
            meta = next((event for _, _, kind, event in rows if kind == "meta"), {})
            parent = meta.get("parent")
        path_synthetic = path.stem.startswith("scratch-measure-") or parent in synthetic
        for obs in candidates:
            request = obs.request
            marked = path_synthetic or request.session_id.split("/")[0] in synthetic
            # A fork can belong to another subscription. Pick the original
            # request across Claude profiles before filtering by payer.
            key = _request_namespace(request.provider), request.id
            previous = canonical.get(key)
            if previous and previous.rank >= obs.rank:
                if marked and not previous.request.synthetic:
                    previous.request = replace(previous.request, synthetic=True)
                continue
            if marked or (previous and previous.request.synthetic):
                obs.request = replace(request, synthetic=True)
            canonical[key] = obs
    requests = []
    belonging = defaultdict(list)
    states = {}
    for obs in canonical.values():
        request = obs.request
        if provider and request.provider != provider:
            continue
        if since <= request.ts < until:
            requests.append(request)
        state = obs.turn
        if state and since <= state.start < until and request.ts < until:
            key = id(state)
            states[key] = state
            belonging[key].append(request)
    turns = [_turn_totals(states[key], group) for key, group in belonging.items()]
    # Omit completion data still in the future relative to a historical report.
    turns = [turn if turn.end < until else replace(turn, end=max(turn.ts, until),
                                                  duration=until - turn.ts, complete=False) for turn in turns]
    meters = [MeterPoint(ts, provider, window, pool, used, None if resets == -1 else resets)
              for provider, window, pool, ts, used, resets in conn.execute(
                  "SELECT * FROM meters WHERE ts>=? AND ts<? ORDER BY ts, provider, window, pool, used",
                  (since, until))]
    return Dataset(sorted(requests, key=lambda r: r.ts), sorted(turns, key=lambda t: t.ts), meters)


@lru_cache(maxsize=256)
def _sess_claude_rates(model):
    import skills_api

    if skills_api.API is None or model == "unknown":
        return None
    rate_in, rate_read = skills_api.API.prices(model)
    return TokenCounts(rate_in, rate_in * 1.25, rate_in * 2, rate_in * 1.25, rate_read, rate_in * 5)


def api_cost(request, overrides=None):
    """Price a request with sess's Claude input/read rates and documented multipliers.

    Codex model rates are absent from sess's table. Explicit per-model rates
    can provide them. Prices are dollars per million tokens.
    """
    return _price_tokens(request.provider, request.model, request.tokens, overrides)


def _price_tokens(provider, model, tokens, overrides=None):
    rates = (overrides or {}).get(model)
    if rates is None and provider in ("claude", "claude-b"):
        rates = _sess_claude_rates(model)
    if rates is None:
        return None
    return sum(getattr(tokens, key) * getattr(rates, key) for key in _BILLABLE) / 1e6


@dataclass
class _PeriodUsage:
    requests: int = 0
    tokens: int = 0
    cost_usd: float | None = None
    unpriced_requests: int = 0
    last: float = 0

    def add(self, request, tokens, usd):
        self.requests += request.request_count
        self.tokens += tokens
        self.last = max(self.last, request.ts)
        if usd is None:
            self.unpriced_requests += request.request_count
        else:
            self.cost_usd = (self.cost_usd or 0) + usd


def _summarize_period(requests, provider, rates):
    home = os.path.expanduser("~") + "/"
    total = _PeriodUsage()
    projects, sessions = defaultdict(_PeriodUsage), defaultdict(_PeriodUsage)
    project_sessions = defaultdict(lambda: defaultdict(_PeriodUsage))
    recent_project, workers = {}, set()
    for r in requests:
        if r.synthetic:
            continue
        project = r.project or ""
        if project.startswith(home):
            project = "~/" + project[len(home):]
        if project.startswith("~/github/"):
            project = "/".join(project.split("/", 3)[:3])
        # Claude tool subagents share their parent session's conversation. Agent-chat workers have their own IDs.
        sid = r.session_id.split("/", 1)[0]
        if sid not in recent_project or r.ts >= sessions[sid].last:
            recent_project[sid] = project
        if sid and provider == "codex" and r.subagent:
            workers.add(sid)
        tokens, usd = r.tokens.total, api_cost(r, rates)
        for group in (total, projects[project], sessions[sid], project_sessions[project][sid]):
            group.add(r, tokens, usd)

    unit = "usd" if provider != "codex" or (total.requests and not total.unpriced_requests) else "tokens"

    def amount(group):
        return group.cost_usd if unit == "usd" else group.tokens

    overall = amount(total)

    def figures(group):
        value = amount(group)
        return {"amount": value, "share": (value or 0) / overall if overall else 0}

    def ranked(groups):
        return sorted(groups.items(), key=lambda item: (-(amount(item[1]) or 0), item[0]))

    def session_rows(groups, project=None):
        return [{"sid": sid, "project": recent_project[sid] if project is None else project,
                 "last_activity": group.last, "worker": sid in workers, **figures(group)}
                for sid, group in ranked(groups)[:15]]

    return {"unit": unit, "amount": overall if total.requests else 0, "requests": total.requests,
            "unknown_input_requests": sum(r.unknown_input for r in requests if not r.synthetic),
            "cost_usd": total.cost_usd, "unpriced_requests": total.unpriced_requests,
            "projects": [{"project": project, **figures(group),
                          "sessions": session_rows(project_sessions[project], project)}
                         for project, group in ranked(projects)],
            "sessions": session_rows(sessions)}


@dataclass(frozen=True)
class SessionCost:
    usd: float | None
    requests: int
    unpriced_requests: int
    first: float
    last: float
    tokens: TokenCounts
    usd_by_provider: dict[str, float] | None = None

    def as_dict(self):
        return {**vars(self), "tokens": {**vars(self.tokens), "total": self.tokens.total}}


def combine_costs(parts):
    parts = list(parts)
    if not parts:
        return None
    priced = [part.usd for part in parts if part.usd is not None]
    amounts = defaultdict(list)
    for part in parts:
        for provider, amount in (part.usd_by_provider or {}).items():
            amounts[provider].append(amount)
    return SessionCost(math.fsum(priced) if priced else None, sum(p.requests for p in parts),
                       sum(p.unpriced_requests for p in parts), min(p.first for p in parts),
                       max(p.last for p in parts), add_tokens(p.tokens for p in parts),
                       {name: math.fsum(values) for name, values in amounts.items()} or None)


_COST_CACHE_VERSION = 5
_COST_TOKEN_COLUMNS = ", ".join(key + " INTEGER" for key in _TOKEN_FIELDS)
_COST_TABLES = {"cost_source", "cost_files", "cost_candidates", "cost_totals"}
_COST_SCHEMA = f"""
    BEGIN IMMEDIATE;
    CREATE TABLE cost_source (identity TEXT NOT NULL);
    CREATE TABLE cost_files (id INTEGER PRIMARY KEY, path TEXT, provider TEXT, signature TEXT, offset INTEGER,
                             receipt INTEGER, single_agent INTEGER);
    CREATE TABLE cost_candidates (
        provider TEXT NOT NULL, id TEXT NOT NULL, file_id INTEGER NOT NULL, session TEXT NOT NULL,
        project TEXT NOT NULL, model TEXT NOT NULL, ts REAL, rank INTEGER, tools INTEGER, payer TEXT NOT NULL, {_COST_TOKEN_COLUMNS},
        PRIMARY KEY (provider, id, rank DESC, tools DESC, file_id)
    ) WITHOUT ROWID;
    CREATE INDEX cost_candidate_file ON cost_candidates(file_id);
    CREATE INDEX cost_candidate_session ON cost_candidates(provider, session);
    CREATE TABLE cost_totals (
        provider TEXT, session TEXT, project TEXT, model TEXT, payer TEXT, first REAL, last REAL, requests INTEGER,
        {_COST_TOKEN_COLUMNS}, PRIMARY KEY (provider, session, project, model, payer)
    ) WITHOUT ROWID;
    PRAGMA user_version={_COST_CACHE_VERSION};
    COMMIT;
"""


class _CostCacheFormat(ValueError):
    pass


class SessionCostReader:
    """Maintain a restart-safe side SQLite cache without writing the usage ledger."""

    def __init__(self, path, rates=None):
        self.path = Path(path)
        self.cache_path = self.path.with_name("session-costs.sqlite3")
        self.rates = rates

    @staticmethod
    def file_versions(conn, *, cached=False):
        # offset is the collector's last processed position. A replacement can rewind it or keep the
        # same length, so compare the transcript signature as well.
        if cached:
            return {row[0]: row[1:] for row in conn.execute("SELECT * FROM cost_files")}
        # Receipts are append-only and may arrive after the transcript was
        # cached. Invalidate just that session, including its agent files.
        single_agents = _single_agent_files(conn)
        receipts = dict(conn.execute("SELECT session_id,MAX(rowid) FROM api_requests GROUP BY session_id"))
        return {fid: (path, provider, signature, offset,
                      receipts.get(_claude_location(Path(path))[0]) if provider != "codex" else None,
                      path in single_agents)
                for fid, path, provider, signature, offset in
                conn.execute("SELECT id,path,provider,signature,offset FROM files")}

    def ledger_identity(self):
        st = self.path.stat()
        return (st.st_dev, st.st_ino, getattr(st, "st_birthtime", 0))

    def read_in_child(self, *, on_cached=None):
        """Keep SQLite and Python request processing out of the web interpreter.
        Only the optional restart snapshot and the final totals cross the pipe."""
        cmd = [sys.executable, os.path.abspath(__file__), "--session-costs", str(self.path)]
        if on_cached:
            cmd.append("--restore")
        result = None
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as child:
            for line in child.stdout:
                kind, rows = fastjson.loads(line)
                totals = {}
                for sid, (cwd, data) in rows.items():
                    data["tokens"] = TokenCounts(**data["tokens"])
                    totals[sid] = cwd, SessionCost(**data)
                if kind == "cached" and on_cached:
                    on_cached(totals)
                elif kind == "final":
                    result = totals
        if child.returncode or result is None:
            raise OSError("Session cost refresh did not finish")
        return result

    def read(self, *, on_cached=None):
        identity = self.ledger_identity()
        lock_path = self.cache_path.with_suffix(".lock")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                return self.read_locked(identity, on_cached)
            except _CostCacheFormat:
                pass
            except sqlite3.DatabaseError as exc:
                code = getattr(exc, "sqlite_errorcode", 0) & 255
                if code not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB) or not self.cache_corrupt():
                    raise
            # Only the disposable side database is removed, with its SQLite connection already closed.
            self.cache_path.unlink()
            return self.read_locked(identity, on_cached)

    def cache_corrupt(self):
        uri = self.cache_path.resolve().as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=1)) as cache:
                return cache.execute("PRAGMA quick_check(1)").fetchone() != ("ok",)
        except sqlite3.DatabaseError as exc:
            return (exc.sqlite_errorcode & 255) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)

    def read_locked(self, identity, on_cached):
        if self.cache_path.is_symlink() or (self.cache_path.exists() and self.cache_path.samefile(self.path)):
            raise OSError("Session cost cache must be separate from the usage ledger")
        if not self.cache_path.exists():
            os.close(os.open(self.cache_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with (closing(sqlite3.connect(uri, uri=True, timeout=1, isolation_level=None)) as source,
              closing(sqlite3.connect(self.cache_path, timeout=1)) as cache):
            schema, = source.execute("PRAGMA schema_version").fetchone()
            source_key = json.dumps((*identity, schema))
            latest = self.file_versions(source)
            if self.ledger_identity() != identity:
                raise OSError("Usage ledger was replaced during cost refresh")
            version, = cache.execute("PRAGMA user_version").fetchone()
            tables = {name for (name,) in cache.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if version == 0 and not tables:
                cache.executescript(_COST_SCHEMA)
            elif version != _COST_CACHE_VERSION or tables != _COST_TABLES:
                raise _CostCacheFormat("Unknown session cost cache format")

            saved = cache.execute("SELECT identity FROM cost_source").fetchone()
            if saved == (source_key,):
                previous = self.file_versions(cache, cached=True)
                if previous == latest:
                    return self.load_totals(cache)
                if on_cached:
                    on_cached(self.load_totals(cache))
            else:
                previous = {}

            cache.execute("PRAGMA temp_store=MEMORY")
            cache.executescript("""
                CREATE TEMP TABLE changed_requests (provider TEXT, id TEXT, PRIMARY KEY (provider,id)) WITHOUT ROWID;
                CREATE TEMP TABLE changed_sessions (provider TEXT, session TEXT, PRIMARY KEY (provider,session)) WITHOUT ROWID;
            """)
            with cache:
                cache.execute("BEGIN IMMEDIATE")
                if saved != (source_key,):
                    for table in sorted(_COST_TABLES):
                        cache.execute(f"DELETE FROM {table}")
                    cache.execute("INSERT INTO cost_source VALUES (?)", (source_key,))
                self.sync_files(source, cache, previous, latest)
                if self.ledger_identity() != identity or latest != self.file_versions(source):
                    raise sqlite3.OperationalError("Usage ledger changed during cost refresh")
                self.refresh_totals(cache)
            return self.load_totals(cache)

    def sync_files(self, source, cache, previous, latest):
        changes = {file_id for file_id in previous.keys() | latest.keys() if previous.get(file_id) != latest.get(file_id)}
        params = ", ".join("?" for _ in range(10 + len(_TOKEN_FIELDS)))
        api = _api_usage(source, (_claude_location(Path(latest[fid][0]))[0] for fid in changes
                                  if fid in latest and latest[fid][4] is not None))
        for file_id in sorted(changes):
            if file_id in previous:
                cache.execute("INSERT OR IGNORE INTO changed_requests SELECT provider,id FROM cost_candidates WHERE file_id=?", (file_id,))
                cache.execute("INSERT OR IGNORE INTO changed_sessions SELECT provider,session FROM cost_candidates WHERE file_id=?", (file_id,))
                cache.execute("DELETE FROM cost_candidates WHERE file_id=?", (file_id,))
                cache.execute("DELETE FROM cost_files WHERE id=?", (file_id,))
            if file_id in latest:
                version = latest[file_id]
                # Read only one file's events under the live ledger lock. Validate the version in the
                # same SQL statement so a concurrent collector cannot mix two commits in this file.
                events = source.execute("""
                    SELECT e.pos,e.ts,e.kind,e.data FROM files f LEFT JOIN events e ON e.file_id=f.id
                    WHERE f.id=? AND f.path=? AND f.provider=? AND f.signature IS ? AND f.offset IS ?
                    ORDER BY e.pos
                """, (file_id, *version[:4])).fetchall()
                if not events:
                    raise sqlite3.OperationalError("Usage ledger file changed during cost refresh")
                path, provider, _, _, _, single_agent = version
                rows = [(pos, ts, kind, fastjson.loads(data)) for pos, ts, kind, data in events if pos is not None]
                candidates = (_claude_file(Path(path), rows, "claude-b") if provider == "claude-b"
                              else _claude_file(Path(path), rows) if provider == "claude" else _codex_file(Path(path), rows))
                if provider != "codex":
                    _correct_claude(candidates, api, single_agent)
                cache.executemany(f"INSERT INTO cost_candidates VALUES ({params})",
                                  (self.candidate(file_id, o) for o in candidates))
                cache.execute("INSERT OR IGNORE INTO changed_requests SELECT provider,id FROM cost_candidates WHERE file_id=?", (file_id,))
                cache.execute("INSERT INTO cost_files VALUES (?,?,?,?,?,?,?)", (file_id, *version))

    @staticmethod
    def candidate(file_id, obs):
        request = obs.request
        paid_usage, original, has_usage, has_turn, tools = obs.rank
        rank = paid_usage * 8 + original * 4 + has_usage * 2 + has_turn
        # Deduplicate across Claude accounts, but keep the winning request's payer.
        return (_request_namespace(request.provider), request.id, file_id, request.session_id, request.project or "", request.model,
                request.ts, rank, tools, request.provider, *vars(request.tokens).values())

    @staticmethod
    def refresh_totals(cache):
        # A request can change owner when its original file is replaced. Refresh all sessions that have
        # any candidate for changed IDs, including candidates from unchanged files.
        cache.execute("""
            INSERT OR IGNORE INTO changed_sessions
            SELECT candidate.provider, candidate.session FROM changed_requests AS changed
            JOIN cost_candidates AS candidate USING (provider,id)
        """)
        cache.execute("DELETE FROM cost_totals WHERE (provider,session) IN (SELECT provider,session FROM changed_sessions)")
        cache.execute(f"""
            INSERT INTO cost_totals
            SELECT candidate.provider, candidate.session, project, model, payer, MIN(ts), MAX(ts), COUNT(*),
                   {', '.join('SUM(' + key + ')' for key in _TOKEN_FIELDS)}
            FROM changed_sessions AS changed CROSS JOIN cost_candidates AS candidate USING (provider,session)
            WHERE file_id = (SELECT file_id FROM cost_candidates WHERE provider=candidate.provider AND id=candidate.id
                             ORDER BY rank DESC, tools DESC, file_id LIMIT 1)
            GROUP BY candidate.provider, candidate.session, project, model, payer
        """)

    def load_totals(self, cache):
        parts, projects = defaultdict(list), {}
        for provider, sid, project, model, payer, first, last, requests, *sums in cache.execute("SELECT * FROM cost_totals"):
            key = "codex:" + sid if provider == "codex" else sid
            tokens = TokenCounts(*sums)
            usd = _price_tokens(provider, model, tokens, self.rates)
            parts[key].append(SessionCost(usd, requests, requests if usd is None else 0, first, last, tokens,
                                          {payer: usd} if usd is not None else None))
            if project and os.path.isabs(project) and (last, project) > projects.get(key, (0, "")):
                projects[key] = (last, project)
        return {key: (projects.get(key, (0, None))[1], combine_costs(costs)) for key, costs in parts.items()}


def read_rates(path):
    """Load optional full price vectors keyed by exact model ID."""
    data = fastjson.loads(Path(path).read_text())
    if not isinstance(data, dict):
        raise ValueError("the price file must be a JSON object keyed by model ID")
    rates = {}
    for model, vector in data.items():
        if (not isinstance(vector, dict) or set(vector) != set(_BILLABLE)
                or any(type(value) not in (int, float) or not math.isfinite(value) or value < 0
                       for value in vector.values())):
            raise ValueError(f"{model} needs nonnegative dollar rates for " + ", ".join(_BILLABLE))
        rates[model] = TokenCounts(**vector)
    return rates


def _inverse(matrix):
    """Invert the scaled Gram matrix, rejecting nearly dependent columns."""
    size = len(matrix)
    work = [row + [float(i == j) for j in range(size)] for i, row in enumerate(matrix)]
    for i in range(size):
        pivot = max(range(i, size), key=lambda j: abs(work[j][i]))
        if abs(work[pivot][i]) < 1e-8:
            return None
        work[i], work[pivot] = work[pivot], work[i]
        scale = work[i][i]
        work[i] = [value / scale for value in work[i]]
        for j in range(size):
            if j != i:
                ratio = work[j][i]
                work[j] = [value - ratio * p for value, p in zip(work[j], work[i])]
    return [row[size:] for row in work]


def _dot(left, right):
    return math.fsum(a * b for a, b in zip(left, right))


def _critical_95(df):
    # Two-sided Student t quantiles. For larger df use the lower table row
    # conservatively rather than a normal quantile.
    table = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228,
             2.201, 2.179, 2.160, 2.145, 2.132, 2.120, 2.110, 2.101, 2.093, 2.086)
    if df <= len(table):
        return table[df - 1]
    return next(value for minimum, value in ((120, 1.980), (60, 2.001), (30, 2.043), (20, 2.086))
                if df >= minimum)


def _fit_weights(intervals, columns):
    design = [[costs.get(key, 0) for costs, _ in intervals] for key in columns]
    scale = [math.sqrt(_dot(column, column)) for column in design]
    design = [[value / norm for value in column] for column, norm in zip(design, scale)]
    inverse = _inverse([[_dot(a, b) for b in design] for a in design])
    if inverse is None:
        return None
    deltas = [delta for _, delta in intervals]
    cross = [_dot(column, deltas) for column in design]
    scaled_coefs = [_dot(row, cross) for row in inverse]
    coefficients = [value / norm for value, norm in zip(scaled_coefs, scale)]
    residuals = [y - _dot(scaled_coefs, x) for y, x in zip(deltas, zip(*design))]
    degrees = len(intervals) - len(columns)
    variance = _dot(residuals, residuals) / degrees
    covariance = [[variance * cell / (scale[i] * scale[j]) for j, cell in enumerate(row)]
                  for i, row in enumerate(inverse)]
    return coefficients, covariance, _critical_95(degrees)


def attribution(points, requests, cost_of=api_cost):
    """Fit same-window meter changes against observed per-entrypoint spend."""
    points = sorted(set(points), key=lambda p: p.ts)
    excluded = Counter()
    result = {"points": len(points), "intervals": 0, "observed_movement_pp": 0.0, "fitted_movement_pp": 0.0,
              "excluded": excluded, "weights": {}, "comparison": None, "reason": None}
    if not points:
        result["reason"] = "No saved meter readings in range."
        return result
    provider = points[0].provider
    if len({(p.provider, p.window, p.pool) for p in points}) != 1:
        raise ValueError("attribution requires a single provider, pool and window")
    relevant = sorted((r for r in requests if r.provider == provider), key=lambda r: r.ts)
    index = 0
    intervals = []
    total_costs = Counter()
    stamps = Counter(p.ts for p in points)
    high_water = {}
    for left, right in zip(points, points[1:]):
        while index < len(relevant) and relevant[index].ts <= left.ts:
            index += 1
        batch_start = index
        while index < len(relevant) and relevant[index].ts <= right.ts:
            index += 1
        batch = relevant[batch_start:index]
        delta = right.used_pct - left.used_pct
        previous_high = max(left.used_pct, high_water.get(left.resets_at, 0))
        if stamps[left.ts] > 1 or stamps[right.ts] > 1:
            excluded["conflicting_sample"] += 1
            continue
        if left.resets_at is not None and left.ts <= left.resets_at:
            high_water[left.resets_at] = previous_high
        if (left.resets_at is None or right.resets_at is None or left.resets_at != right.resets_at
                or right.ts > right.resets_at or delta < 0):
            excluded["reset_or_drop"] += 1
            continue
        result["observed_movement_pp"] += max(0, right.used_pct - previous_high)
        high_water[left.resets_at] = max(right.used_pct, previous_high)
        if left.used_pct < previous_high:
            excluded["stale_recovery"] += 1
            continue
        if any(request.synthetic for request in batch):
            excluded["synthetic"] += 1
            continue
        costs = Counter()
        missing_price = False
        for request in batch:
            cost = cost_of(request)
            if cost is None:
                missing_price = True
            else:
                costs[request.entrypoint] += cost
        if missing_price:
            excluded["unpriced"] += 1
        elif not any(costs.values()):
            excluded["no_observed_spend"] += 1
        else:
            intervals.append((costs, delta))
            total_costs.update(costs)
            result["fitted_movement_pp"] += delta
    result["intervals"] = len(intervals)
    columns = sorted(key for key, value in total_costs.items() if value > 0)
    if len(intervals) <= len(columns):
        result["reason"] = ("Usage in candidate intervals lacks local pricing."
                            if not intervals and excluded["unpriced"]
                            else "The saved readings provide too few usable intervals to estimate distinct weights.")
        return result
    if not any(delta > 0 for _, delta in intervals):
        result["reason"] = "The usable intervals contain no meter increases."
        return result
    fit = _fit_weights(intervals, columns)
    if fit is None:
        result["reason"] = "The entrypoints' observed costs do not vary independently enough to estimate weights."
        return result
    coefficients, covariance, critical = fit
    contribution = [coef * total_costs[key] for key, coef in zip(columns, coefficients)]
    movement = sum(contribution)
    valid_share = movement > 0 and min(contribution) >= 0
    for i, key in enumerate(columns):
        coef = coefficients[i]
        stderr = math.sqrt(max(0, covariance[i][i]))
        result["weights"][key] = {"pp_per_dollar": coef, "stderr": stderr,
                                  "ci95": [coef - critical * stderr, coef + critical * stderr],
                                  "fitted_pp": contribution[i],
                                  "share": contribution[i] / movement if valid_share else None}
    if provider == "claude" and {"cli", "sdk-cli"} <= set(columns):
        cli, sdk = (columns.index(key) for key in ("cli", "sdk-cli"))
        difference = coefficients[sdk] - coefficients[cli]
        stderr = math.sqrt(max(0, covariance[sdk][sdk] + covariance[cli][cli] - 2 * covariance[sdk][cli]))
        low, high = difference - critical * stderr, difference + critical * stderr
        result["comparison"] = {"sdk_minus_cli": difference, "ci95": [low, high],
                                "distinguishable": low > 0 or high < 0}
        if low <= 0 <= high:
            result["reason"] = "The uncertainty includes equal cli and sdk-cli weights."
    elif provider == "claude":
        result["reason"] = "The usable intervals lack priced usage for both cli and sdk-cli."
    return result


def _usage_rows(requests, turns, cost_of):
    usage_groups = defaultdict(list)
    turn_groups = defaultdict(list)
    for r in requests:
        usage_groups[(r.provider, r.entrypoint, r.model)].append(r)
    for t in turns:
        if t.complete:
            turn_groups[(t.provider, t.entrypoint, t.model)].append(t)
    rows = []
    for provider, entrypoint, model in sorted(usage_groups.keys() | turn_groups.keys()):
        key = provider, entrypoint, model
        group = usage_groups[key]
        completed = turn_groups[key]
        tokens = add_tokens(r.tokens for r in group)
        costs = [cost for r in group if (cost := cost_of(r)) is not None]
        n = len(completed)
        rows.append({"provider": provider, "entrypoint": entrypoint, "model": model,
                     "tokens": {**vars(tokens), "total": tokens.total},
                     "cost_usd": math.fsum(costs) if costs else None,
                     "unpriced_requests": len(group) - len(costs), "requests": sum(r.request_count for r in group),
                     "unknown_input_requests": sum(r.unknown_input for r in group),
                     "thinking_requests": sum(r.tokens.thinking is not None for r in group), "turns": n,
                     "requests_per_turn": sum(t.requests for t in completed) / n if n else None,
                     "tokens_per_turn": sum(t.tokens.total for t in completed) / n if n else None,
                     "output_per_turn": sum(t.tokens.output for t in completed) / n if n else None,
                     "tools_per_turn": sum(t.tool_calls for t in completed) / n if n else None})
    return rows


def _behaviour(turns):
    cohorts = defaultdict(list)
    for t in turns:
        if (t.provider == "claude" and t.entrypoint in ("cli", "sdk-cli") and t.effort and t.complete
                and not t.subagent and t.model not in ("mixed", "unknown")):
            cohorts[(t.model, t.effort, t.entrypoint)].append(t)
    rows = []
    for (model, effort, entrypoint), group in sorted(cohorts.items()):
        other = "cli" if entrypoint == "sdk-cli" else "sdk-cli"
        thinking = [t.tokens.thinking for t in group if t.tokens.thinking is not None]
        rows.append({"model": model, "effort": effort, "entrypoint": entrypoint, "turns": len(group),
                     "matched": (model, effort, other) in cohorts,
                     "output_median": median(t.tokens.output for t in group),
                     "requests_median": median(t.requests for t in group),
                     "tools_median": median(t.tool_calls for t in group),
                     "thinking_median": median(thinking) if thinking else None,
                     "thinking_turns": len(thinking)})
    return rows


def summarize(data, since, until, rates=None):
    """Build the report, keeping named synthetic sessions out of inference."""
    def cost_of(request):
        return api_cost(request, rates)

    requests = [r for r in data.requests if not r.synthetic]
    turns = [t for t in data.turns if not t.synthetic]
    meters = defaultdict(list)
    for point in data.meters:
        meters[(point.provider, point.window, point.pool)].append(point)
    return {
        "since": since, "until": until, "usage": _usage_rows(requests, turns, cost_of),
        "synthetic": _usage_rows([r for r in data.requests if r.synthetic],
                                 [t for t in data.turns if t.synthetic], cost_of),
        "behaviour": _behaviour(turns),
        "meters": [{"provider": provider, "window": window, "pool": pool,
                    "first": vars(points[0]), "last": vars(points[-1]),
                    **attribution(points, data.requests, cost_of)}
                   for (provider, window, pool), points in sorted(meters.items())],
    }


_API_SCHEMA = """
CREATE TABLE IF NOT EXISTS api_requests (
  receipt TEXT PRIMARY KEY, ts REAL NOT NULL, session_id TEXT, query_source TEXT,
  entrypoint TEXT NOT NULL, model TEXT NOT NULL, max_tokens INTEGER, thinking TEXT,
  effort TEXT, betas TEXT, system_sha256 TEXT, system_chars INTEGER, identity TEXT,
  tools TEXT, tools_sha256 TEXT, tool_count INTEGER, message_count INTEGER,
  body_bytes INTEGER, response_usage TEXT
);
CREATE INDEX IF NOT EXISTS api_request_sessions ON api_requests(session_id);
CREATE INDEX IF NOT EXISTS api_request_times ON api_requests(ts);
CREATE TABLE IF NOT EXISTS api_body_files (
  name TEXT, signature TEXT, PRIMARY KEY (name, signature)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS api_request_samples (
  session_id TEXT, day TEXT, ts REAL, name TEXT, signature TEXT,
  PRIMARY KEY (session_id, day)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS api_sample_files ON api_request_samples(name,signature,ts);
"""

_BODY_NAME = re.compile(r"[A-Za-z0-9_-]+\.(?:request|response)\.json\Z")
_INDEX_TAIL = re.compile(r"([0-9a-f]+)-([0-9a-f]+)-([0-9a-f]+)-[0-9a-f]{32}\.jsonl\Z")
_ENTRYPOINT = re.compile(r"(?:^|[;\s])cc_entrypoint\s*=\s*([\w.-]+)", re.ASCII)
_INDEX_NAME = "index.jsonl"
_SAMPLE_AGE = 7 * 86400
_INDEX_QUIET_NS = 2_000_000_000


def _json_value(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _sha(value):
    return hashlib.sha256(_json_value(value).encode("ascii")).hexdigest()


def _text(value):
    return value if isinstance(value, str) else None


def _system_shape(value):
    if isinstance(value, str):
        value = [value]
    blocks = []
    entrypoint = None
    for item in value if isinstance(value, list) else []:
        body = item if isinstance(item, str) else object_of(item).get("text")
        if not isinstance(body, str):
            continue
        top, sep, remainder = body.partition("\n")
        if top.lstrip().lower().startswith(("x-anthropic-billing-header:", "cc_entrypoint=")):
            match = _ENTRYPOINT.search(top)
            if match:
                entrypoint = match.group(1)
            body = remainder if sep else ""
        if body:
            blocks.append(body)
    identity = next((block.strip().splitlines()[0] for block in blocks if block.strip()), "")
    first_sentence = re.split(r"(?<=[.!?])\s+", identity, maxsplit=1)[0][:512]
    return entrypoint, _sha(blocks), sum(map(len, blocks)), first_sentence


def _request_details(index, raw, nbytes, response):
    session = _text(index.get("session_id")) or _text(object_of(raw.get("metadata")).get("session_id"))
    query = _text(index.get("query_source"))
    model = _text(raw.get("model")) or _text(index.get("model")) or "unknown"
    usage = object_of(response.get("usage"))
    full = isinstance(raw.get("messages"), list) and "not_recorded" not in raw
    if not full:
        return (session, query, "unknown", model, None, "null", None, "[]", None, None, None, "[]",
                None, None, None, nbytes, _json_value(usage)), False
    entrypoint, system_sha, chars, identity = _system_shape(raw.get("system"))
    tool_data = raw.get("tools")
    tools = [tool for tool in tool_data if isinstance(tool, dict)] if isinstance(tool_data, list) else []
    names = sorted(tool["name"] for tool in tools if isinstance(tool.get("name"), str))
    tool_sha = _sha(sorted(tools, key=_json_value))
    effort = _text(object_of(raw.get("output_config")).get("effort")) or _text(raw.get("effort"))
    beta = raw.get("betas")
    if isinstance(beta, str):
        beta = beta.split(",")
    betas = sorted({item.strip() for item in beta if isinstance(item, str) and item.strip()}) if isinstance(beta, list) else []
    return (session, query, entrypoint or "unknown", model, count(raw.get("max_tokens")),
            _json_value(raw.get("thinking")), effort, _json_value(betas), system_sha, chars, identity,
            _json_value(names), tool_sha, len(tools), len(raw["messages"]), nbytes, _json_value(usage)), True


def _sync_directory(fd):
    try:
        os.fsync(fd)
    except OSError as error:
        if error.errno not in (errno.EINVAL, errno.ENOTSUP):
            raise


@lru_cache(maxsize=1)
def _atomic_exchange():
    """Resolve the OS primitive that swaps two directory entries atomically."""
    libc = ctypes.CDLL(None, use_errno=True)
    symbol = "renameatx_np" if sys.platform == "darwin" else "renameat2"
    exchange = getattr(libc, symbol, None)
    if exchange is not None:
        exchange.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        exchange.restype = ctypes.c_int
    return exchange


@contextmanager
def _open_regular(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise OSError(errno.EINVAL, "expected a regular single-link file", name)
        yield stream, st


@dataclass(frozen=True)
class _IndexBatch:
    pending: list
    processed: int
    partial: bool
    signature: tuple


class _ApiBodyCollector:
    def __init__(self, conn, root, now):
        self.conn = conn
        self.root = root.absolute()
        self.now = now
        self.stats = Counter(api_ingested=0, api_pending=0, api_deleted=0, api_retained=0,
                             api_compacted=0, api_cleanup_deferred=0)
        self.pending_names = set()

    def collect(self):
        with ExitStack() as stack:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            try:
                self.directory = os.open(self.root, flags)
            except FileNotFoundError:
                return dict(self.stats)
            stack.callback(os.close, self.directory)
            # This private directory contains only generations created by the collector.
            try:
                os.mkdir(".sess-index", mode=0o700, dir_fd=self.directory)
            except FileExistsError:
                pass
            self.spool = os.open(".sess-index", flags, dir_fd=self.directory)
            stack.callback(os.close, self.spool)
            sealed = {}
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                for name in sorted(os.listdir(self.spool)):
                    marker = _INDEX_TAIL.fullmatch(name)
                    if marker:
                        dev, ino, offset = (int(value, 16) for value in marker.groups())
                        batch = self._consume(self.spool, name, offset, (dev, ino))
                        if batch and not batch.pending and not batch.partial:
                            sealed[name] = batch.signature
                active = self._consume(self.directory, _INDEX_NAME, 0)
                self.conn.commit()
            except BaseException:
                self.conn.rollback()
                raise
            # Receipt and retention decisions are durable before the first unlink
            # or change to the producer's index.
            if active and active.processed and not active.partial:
                self._compact(active)
            self._prune()
            for name, signature in sealed.items():
                self._retire(name, signature)
        return dict(self.stats)

    def _body_name(self, ref, role):
        if not isinstance(ref, str):
            return None
        path = Path(ref)
        if ((path.is_absolute() and path.parent != self.root) or
                (not path.is_absolute() and len(path.parts) != 1)):
            return None
        name = path.name
        return name if _BODY_NAME.fullmatch(name) and name.endswith(f".{role}.json") else None

    def _body(self, name):
        with _open_regular(self.directory, name) as (stream, st):
            raw = stream.read()
            signature = _signature(st)
            if _signature(os.fstat(stream.fileno())) != signature or len(raw) != st.st_size:
                return None
        value = _loads(raw)
        return (value, len(raw), _json_value(signature)) if value else None

    def _consume(self, directory, name, offset, expected_identity=None):
        try:
            opened = _open_regular(directory, name)
            with opened as (stream, st):
                signature = _signature(st)
                if expected_identity and signature[:2] != expected_identity:
                    return None  # a staged replacement left before the swap
                stream.seek(offset)
                pending, processed = [], 0
                partial = False
                while stream.tell() < st.st_size:
                    raw = stream.readline(st.st_size - stream.tell())
                    if not raw.endswith(b"\n"):
                        partial = True
                        break
                    row = _loads(raw)
                    if self._ingest(row):
                        processed += 1
                    else:
                        pending.append(raw)
                        names = (self._body_name(row.get(f"{role}_file"), role)
                                 for role in ("request", "response"))
                        self.pending_names.update(name for name in names if name)
                self.stats["api_pending"] += len(pending) + partial
                return _IndexBatch(pending, processed, partial, signature)
        except FileNotFoundError:
            return None

    def _ingest(self, row):
        request_ref = row.get("request_file")
        request_name = self._body_name(request_ref, "request")
        response_name = self._body_name(row.get("response_file"), "response")
        ts = timestamp(row.get("timestamp"))
        if ts is None or response_name is None or (request_ref is not None and request_name is None):
            return False
        try:
            day = datetime.fromtimestamp(ts).date().isoformat()
        except (ValueError, OverflowError, OSError):
            return False
        receipt = _sha((row.get("session_id"), row.get("request_id"), request_name, response_name))
        if self.conn.execute("SELECT 1 FROM api_requests WHERE receipt=?", (receipt,)).fetchone():
            return True
        try:
            response = self._body(response_name)
            request = self._body(request_name) if request_name else None
        except OSError:
            return False
        if response is None or (request_name and request is None):
            return False
        body, nbytes, request_sig = request or ({}, None, None)
        if request_name and not isinstance(body.get("messages"), list) and "not_recorded" not in body:
            return False
        detail, full = _request_details(row, body, nbytes, response[0])
        self.conn.execute("INSERT INTO api_requests VALUES (" + ",".join("?" for _ in range(19)) + ")",
                          (receipt, ts, *detail))
        self.conn.execute("INSERT OR IGNORE INTO api_body_files VALUES (?,?)", (response_name, response[2]))
        if request_name:
            self.conn.execute("INSERT OR IGNORE INTO api_body_files VALUES (?,?)", (request_name, request_sig))
        session_id = detail[0]
        if full and session_id:
            self.conn.execute("""INSERT INTO api_request_samples VALUES (?,?,?,?,?)
                ON CONFLICT(session_id,day) DO UPDATE SET ts=excluded.ts, name=excluded.name,
                  signature=excluded.signature
                WHERE (excluded.ts,excluded.name) < (api_request_samples.ts,api_request_samples.name)""",
                              (session_id, day, ts, request_name, request_sig))
        self.stats["api_ingested"] += 1
        return True

    def _swap(self, staged_name):
        self._rename_flagged(self.spool, staged_name, self.directory, _INDEX_NAME, 2)

    @staticmethod
    def _rename_flagged(source_dir, source, target_dir, target, flag):
        rename = _atomic_exchange()
        if rename is None:
            raise OSError(errno.ENOTSUP, "atomic flagged rename unavailable")
        if rename(source_dir, os.fsencode(source), target_dir, os.fsencode(target), flag) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))

    def _compact(self, active):
        dev, ino, mtime, _, offset = active.signature
        if time.time_ns() - mtime < _INDEX_QUIET_NS:
            return
        name = f"{dev:x}-{ino:x}-{offset:x}-{uuid.uuid4().hex}.jsonl"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(name, flags, 0o600, dir_fd=self.spool)
        staged_identity = _signature(os.fstat(fd))[:2]
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.writelines(active.pending)
                stream.flush()
                os.fsync(stream.fileno())
            _sync_directory(self.spool)
            try:
                current = os.stat(_INDEX_NAME, dir_fd=self.directory, follow_symlinks=False)
            except FileNotFoundError:
                return
            if _signature(current) != active.signature:
                return
            try:
                self._swap(name)
            except OSError as error:
                if error.errno in (errno.ENOTSUP, errno.ENOSYS, errno.EXDEV):
                    return
                raise
            _sync_directory(self.directory)
            _sync_directory(self.spool)
            self.stats["api_compacted"] = 1
        finally:
            if self._identity(self.spool, name) == staged_identity:
                os.unlink(name, dir_fd=self.spool)

    @staticmethod
    def _identity(directory, name):
        try:
            return _signature(os.stat(name, dir_fd=directory, follow_symlinks=False))[:2]
        except FileNotFoundError:
            return None

    def _retire(self, name, signature):
        # Check for a writer still holding the retired inode. Once the index is
        # swapped, the producer opens only the new inode by name.
        lsof = shutil.which("lsof")
        if lsof is None:
            return
        try:
            opened = subprocess.run([lsof, "-nP", "-t", "--", str(self.root / ".sess-index" / name)],
                                    capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return
        if opened.returncode == 1 and not opened.stdout and not opened.stderr:
            try:
                current = os.stat(name, dir_fd=self.spool, follow_symlinks=False)
                if _signature(current) == signature:
                    os.unlink(name, dir_fd=self.spool)
            except FileNotFoundError:
                pass

    def _prune(self):
        cutoff = self.now - _SAMPLE_AGE
        self.stats["api_retained"], = self.conn.execute(
            "SELECT count(*) FROM api_request_samples WHERE ts>?", (cutoff,)).fetchone()
        candidates = self.conn.execute("""
            SELECT body.name,body.signature FROM api_body_files body WHERE NOT EXISTS (
              SELECT 1 FROM api_request_samples sample
              WHERE sample.name=body.name AND sample.signature=body.signature AND sample.ts>?
            )""", (cutoff,)).fetchall()
        retired = []
        for name, signature in candidates:
            if name in self.pending_names or not _BODY_NAME.fullmatch(name):
                continue
            try:
                self._retire_body(name, signature)
                retired.append((name, signature))
            except FileNotFoundError:
                retired.append((name, signature))
            except OSError:
                self.stats["api_cleanup_deferred"] += 1
                continue  # retain its receipt and retry on the next collection
        if retired:
            _sync_directory(self.spool)
            _sync_directory(self.directory)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            self.conn.executemany("DELETE FROM api_body_files WHERE name=? AND signature=?", retired)
            self.conn.execute("DELETE FROM api_request_samples WHERE ts<=?", (cutoff,))
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    def _retire_body(self, name, signature):
        stage_name = f"body-{_sha((name, signature))}.pending"
        expected = tuple(fastjson.loads(signature))
        try:
            staged = os.stat(stage_name, dir_fd=self.spool, follow_symlinks=False)
        except FileNotFoundError:
            source = os.stat(name, dir_fd=self.directory, follow_symlinks=False)
            if not stat.S_ISREG(source.st_mode) or source.st_nlink != 1 or _signature(source) != expected:
                return
            os.rename(name, stage_name, src_dir_fd=self.directory, dst_dir_fd=self.spool)
            staged = os.stat(stage_name, dir_fd=self.spool, follow_symlinks=False)
        observed = _signature(staged)
        # Rename updates ctime. Check the original inode, mtime and size again
        # before unlinking, including when resuming an interrupted cleanup.
        if (stat.S_ISREG(staged.st_mode) and staged.st_nlink == 1 and
                observed[:3] == expected[:3] and observed[-1] == expected[-1]):
            os.unlink(stage_name, dir_fd=self.spool)
            self.stats["api_deleted"] += 1
        else:
            # A different file reached the staging name during a race. Restore
            # it only if the producer has not reused its original name.
            exclusive = 4 if sys.platform == "darwin" else 1
            self._rename_flagged(self.spool, stage_name, self.directory, name, exclusive)


def _api_request_report(conn, since, until):
    groups = {}
    rows = conn.execute("""SELECT entrypoint,model,query_source,system_sha256,system_chars,identity,
        tools_sha256,tools,tool_count,max_tokens,thinking,effort,betas,message_count,body_bytes,response_usage
        FROM api_requests WHERE ts>=? AND ts<? ORDER BY ts""", (since, until))
    for (entry, model, source, system, chars, identity, tools_sha, tools, ntools, max_tokens,
         thinking, effort, betas, messages, size, usage) in rows:
        group = groups.setdefault((entry, model), {"requests": 0, "system": Counter(), "tools": Counter(),
                                                   "params": Counter(), "sources": Counter(),
                                                   "tokens": Counter(), "measured": Counter(),
                                                   "sizes": Counter()})
        group["requests"] += 1
        group["system"][(system, chars, identity)] += 1
        group["tools"][(tools_sha, tools, ntools)] += 1
        group["params"][(max_tokens, thinking, effort, betas)] += 1
        group["sources"][source or "unknown"] += 1
        for key, value in (("message_count", messages), ("body_bytes", size)):
            if value is not None:
                group["sizes"][key] += value
                group["measured"][key] += 1
        usage = fastjson.loads(usage)
        if usage:
            group["measured"]["usage"] += 1
            tokens = claude_tokens(usage)
            for key, value in {**vars(tokens), "total": tokens.total}.items():
                if value is not None:
                    group["tokens"][key] += value
                    group["measured"][key] += 1
    report = []
    for (entry, model), group in sorted(groups.items()):
        means = {key: value / group["measured"][key] for key, value in group["tokens"].items()}
        report.append({"entrypoint": entry, "model": model, "requests": group["requests"],
                       "query_sources": dict(group["sources"]), "usage_requests": group["measured"]["usage"],
                       "tokens_per_request": means,
                       "request_averages": {key: value / group["measured"][key]
                                            for key, value in group["sizes"].items()},
                       "systems": [{"sha256": sha, "chars": n, "identity": line, "requests": count_}
                                   for (sha, n, line), count_ in group["system"].most_common()],
                       "tool_sets": [{"sha256": sha, "names": fastjson.loads(names), "count": n, "requests": count_}
                                     for (sha, names, n), count_ in group["tools"].most_common()],
                       "params": [{"max_tokens": maximum, "thinking": fastjson.loads(thought), "effort": effort,
                                   "betas": fastjson.loads(beta), "requests": count_}
                                  for (maximum, thought, effort, beta), count_ in group["params"].most_common()]})
    return report


if __name__ == "__main__" and sys.argv[1:2] == ["--session-costs"]:
    os.nice(10)

    def publish(kind, rows):
        print(json.dumps((kind, rows), default=vars, separators=(",", ":")), flush=True)

    restore = (lambda rows: publish("cached", rows)) if "--restore" in sys.argv[3:] else None
    try:
        publish("final", SessionCostReader(sys.argv[2]).read(on_cached=restore))
    except (OSError, sqlite3.Error, ValueError):
        sys.exit(1)  # the server keeps its last snapshot and retries
