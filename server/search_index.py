"""Incremental, local full-text search over main conversation transcripts."""
import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import fastjson
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
from urllib.parse import quote

import claude_profiles
import transcript

SESSION_ID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
ROLLOUT = re.compile(rf"rollout-.*-({SESSION_ID})\.jsonl(?:\.zst)?$")
BATCH_BYTES = 16 * 1024 * 1024
INTERVAL = 180
MEANING_TIMEOUT = 60
SCHEMA = """
CREATE TABLE files (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    sid TEXT NOT NULL,
    branch TEXT NOT NULL,
    newest REAL NOT NULL,
    dev INTEGER NOT NULL,
    inode INTEGER NOT NULL,
    size INTEGER NOT NULL,
    mtime INTEGER NOT NULL,
    birth REAL NOT NULL,
    offset INTEGER NOT NULL DEFAULT 0,
    line INTEGER NOT NULL DEFAULT 0,
    finished INTEGER NOT NULL DEFAULT 0,
    excluded INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX files_sid ON files(sid);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY,
    file INTEGER NOT NULL REFERENCES files,
    pos INTEGER NOT NULL,
    line INTEGER NOT NULL,
    identity BLOB NOT NULL,
    ts TEXT,
    epoch REAL NOT NULL,
    who TEXT NOT NULL
);
CREATE INDEX messages_file ON messages(file, line);
CREATE INDEX messages_identity ON messages(identity);
CREATE VIRTUAL TABLE spoken USING fts5(text, tokenize='unicode61 remove_diacritics 2');
CREATE TABLE progress (id INTEGER PRIMARY KEY CHECK(id=1), done INTEGER, total INTEGER);
PRAGMA user_version=1;
"""
VERSION = 1
SEARCH_SQL = """
WITH hits AS MATERIALIZED (
    SELECT m.id, m.pos, m.identity, m.who, m.ts, m.epoch, f.sid, f.branch AS key,
           f.newest, bm25(spoken) AS score
    FROM spoken JOIN messages m ON m.id = spoken.rowid
    JOIN files f ON f.id = m.file
    WHERE spoken MATCH ? AND f.excluded = 0
), copies AS (
    SELECT *, row_number() OVER (
        PARTITION BY identity ORDER BY newest DESC, sid DESC, pos DESC
    ) AS copy
    FROM hits
), branches AS (
    SELECT *,
           row_number() OVER (PARTITION BY key ORDER BY score, epoch DESC, id DESC) AS best,
           count(*) OVER (PARTITION BY key) - 1 AS more
    FROM copies WHERE copy = 1
)
SELECT id, key, sid, pos, ts, who, more
FROM branches WHERE best = 1
ORDER BY score, epoch DESC, id DESC LIMIT ?
"""


def homes():
    claude = Path(os.environ.get("SESS_CLAUDE_HOME", "~/.claude")).expanduser()
    codex = Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser()
    sess = Path(os.environ.get("SESS_DIR") or claude / "sess").expanduser()
    return claude, codex, sess


def database(directory):
    return Path(directory) / "search.sqlite3"


def reader(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)
    conn.row_factory = sqlite3.Row
    return conn


def _discover(claude, codex, *, extra=()):
    files = {}
    paths = [(home / "projects", "*/*.jsonl", False) for home in (claude, *extra)
             if home == claude or not (home / "projects").is_symlink()] + [
             (codex / "sessions", "**/rollout-*.jsonl*", True),
             (codex / "archived_sessions", "**/rollout-*.jsonl*", True)]
    for root, pattern, is_codex in paths:
        for path in root.glob(pattern):
            match = ROLLOUT.fullmatch(path.name) if is_codex else re.fullmatch(SESSION_ID, path.stem)
            if not match or path.is_symlink() or (not is_codex and root.parent in extra
                                                  and not path.resolve().is_relative_to(root)):
                continue
            sid = "codex:" + match[1] if is_codex else path.stem
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            old = files.get(sid)
            if old is None or (st.st_mtime_ns, path.suffix == ".jsonl", path) > (
                    old[1].st_mtime_ns, old[0].suffix == ".jsonl", old[0]):
                files[sid] = (path, st)
    return files


def _topology(files, sess):
    # Use the same reducer as the sidebar, with the whole Claude corpus as candidates.
    from skills_api import API

    try:
        launched = fastjson.loads((sess / "launched.json").read_bytes())
    except (OSError, ValueError):
        launched = {}
    if not isinstance(launched, dict):
        launched = {}
    excluded = {sid for sid, value in launched.items()
                if isinstance(value, dict) and value.get("distiller")}
    ids, facts = {}, {}
    if API:
        candidates = [sid for sid in files if not sid.startswith("codex:")]
        try:
            view = API.STORE.view(live={rec["sessionId"] for rec in API.live_sessions()}, candidates=candidates)
            ids, facts = view.ids, view.facts
            excluded.update(view.abandoned)
        except (OSError, ValueError):
            pass
    return ids, facts, excluded


def _delete_messages(conn, file_id):
    conn.execute("DELETE FROM spoken WHERE rowid IN (SELECT id FROM messages WHERE file = ?)", (file_id,))
    conn.execute("DELETE FROM messages WHERE file = ?", (file_id,))


def _codex_subagent(record):
    if record.get("type") != "session_meta":
        return False
    payload = record.get("payload") or {}
    return any(isinstance(source, dict) and "subagent" in source
               for source in (payload.get("source"), payload.get("session_source")))


def _identity(sid, pos, record, ts, who, text):
    # Claude forks and strips can regenerate UUIDs. Copies carry the original
    # timestamp and words, including when a strip rewrites image blocks.
    origin = ts or record.get("uuid") or f"{sid}:{pos}"
    harness = "codex" if sid.startswith("codex:") else "claude"
    value = f"{harness}\0{origin}\0{who}\0{text}"
    return hashlib.sha256(value.encode("utf-8", errors="replace")).digest()


def _add_message(conn, file_id, sid, pos, line, record, spoken):
    who, text = spoken
    ts = record.get("timestamp")
    if not isinstance(ts, str):
        ts = None
    text = text.encode("utf-8", errors="replace").decode("utf-8")
    if "\0" in text:
        text = text.replace("\0", " ")
    identity = _identity(sid, pos, record, ts, who, text)
    rowid = conn.execute(
        "INSERT INTO messages(file,pos,line,identity,ts,epoch,who) VALUES(?,?,?,?,?,?,?)",
        (file_id, pos, line, identity, ts, transcript._epoch(ts) or 0, who),
    ).lastrowid
    conn.execute("INSERT INTO spoken(rowid,text) VALUES(?,?)", (rowid, text))


def _ingest(conn, stream, file_id, sid, size, offset, line):
    codex = sid.startswith("codex:")
    stream.seek(offset)
    saved = offset
    conn.execute("BEGIN")
    try:
        while size is None or offset < size:
            raw = stream.readline() if size is None else stream.readline(size - offset)
            if not raw.endswith(b"\n"):
                break
            pos = offset
            offset += len(raw)
            line += 1
            if codex:
                relevant = b'"message"' in raw or b'"session_meta"' in raw
            else:
                relevant = (b'"assistant"' in raw or b'"queued_command"' in raw or
                            (b'"user"' in raw and any(
                                tag in raw for tag in (b'"human"', b'"typed"', b'"queued"'))))
            if relevant:
                try:
                    record = fastjson.loads(raw)
                    if isinstance(record, dict):
                        if codex and _codex_subagent(record):
                            _delete_messages(conn, file_id)
                            conn.execute("UPDATE files SET excluded=1 WHERE id=?", (file_id,))
                            break
                        spoken = transcript.spoken_text(record, codex=codex)
                        if spoken:
                            _add_message(conn, file_id, sid, pos, line, record, spoken)
                except (ValueError, AttributeError, TypeError):
                    # Some old records are malformed. Continue from the next line.
                    pass
            if offset - saved >= BATCH_BYTES:
                conn.execute("UPDATE files SET offset=?, line=? WHERE id=?", (offset, line, file_id))
                conn.commit()
                saved = offset
                conn.execute("BEGIN")
        conn.execute("UPDATE files SET offset=?, line=?, finished=1 WHERE id=?", (offset, line, file_id))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _update_file(conn, path, sid, branch, newest, st, hidden):
    previous = conn.execute("SELECT * FROM files WHERE path=?", (str(path),)).fetchone()
    birth = getattr(st, "st_birthtime", 0)
    stat = st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, birth
    compressed = path.suffix == ".zst"
    unchanged = previous and stat == tuple(previous[k] for k in ("dev", "inode", "size", "mtime", "birth"))
    if previous and (previous["branch"], previous["newest"]) != (branch, newest):
        conn.execute("UPDATE files SET branch=?, newest=? WHERE id=?", (branch, newest, previous["id"]))
        conn.commit()
    if unchanged and previous["finished"] and (previous["excluded"] == 2) == hidden:
        return
    with path.open("rb") as raw:
        actual = os.fstat(raw.fileno())
        if (st.st_dev, st.st_ino) != (actual.st_dev, actual.st_ino) or actual.st_size < st.st_size:
            return  # the scanned path was replaced or shrank before it opened
        if not previous:
            file_id = conn.execute(
                "INSERT INTO files(path,sid,branch,newest,dev,inode,size,mtime,birth) VALUES(?,?,?,?,?,?,?,?,?)",
                (str(path), sid, branch, newest, *stat),
            ).lastrowid
            offset, line = 0, 0
        else:
            file_id = previous["id"]
            append = (not compressed and st.st_size > previous["size"] and
                      (st.st_dev, st.st_ino, birth) ==
                      (previous["dev"], previous["inode"], previous["birth"]))
            if (unchanged or append) and not previous["excluded"]:
                offset, line = previous["offset"], previous["line"]
            else:
                _delete_messages(conn, file_id)
                offset, line = 0, 0
            conn.execute(
                """UPDATE files SET dev=?,inode=?,size=?,mtime=?,birth=?,offset=?,line=?,finished=0,excluded=0
                   WHERE id=?""", (*stat, offset, line, file_id),
            )
        if hidden:
            _delete_messages(conn, file_id)
            conn.execute("UPDATE files SET excluded=2, finished=1, offset=0, line=0 WHERE id=?", (file_id,))
        elif compressed and transcript.zstd is None:
            # Leave unfinished so a Python with zstd can index it.
            conn.commit()
            return
        conn.commit()
        if hidden:
            return
        if compressed:
            try:
                with transcript.zstd.ZstdFile(raw) as stream:
                    _ingest(conn, stream, file_id, sid, None, offset, line)
            except transcript.zstd.ZstdError as error:
                raise OSError("compressed transcript is damaged") from error
        else:
            _ingest(conn, raw, file_id, sid, st.st_size, offset, line)


def _update(path, claude, codex, sess):
    files = _discover(claude, codex, extra=tuple(p.home for p in claude_profiles.configured(home=claude, state=sess)[1:]))
    ids, facts, excluded = _topology(files, sess)
    with closing(sqlite3.connect(path, timeout=5)) as conn:
        conn.row_factory = sqlite3.Row
        if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")
        conn.execute("PRAGMA synchronous=NORMAL")
        if conn.execute("PRAGMA user_version").fetchone()[0] != VERSION:
            raise IndexVersionError()
        live_paths = {str(source) for source, _ in files.values()}
        with conn:
            for file in conn.execute("SELECT id,path FROM files").fetchall():
                if file["path"] not in live_paths:
                    _delete_messages(conn, file["id"])
                    conn.execute("DELETE FROM files WHERE id=?", (file["id"],))
            conn.execute("INSERT OR REPLACE INTO progress VALUES(1,0,?)", (len(files),))
        # Starts with the most recently active transcripts. Each completed file or
        # batch commits independently so a killed process can resume the pass.
        for done, (sid, (source, st)) in enumerate(sorted(
                files.items(), key=lambda item: -item[1][1].st_mtime_ns), start=1):
            try:
                newest = facts.get(sid, {}).get("birth") or getattr(st, "st_birthtime", 0) or st.st_mtime
                _update_file(conn, source, sid, ids.get(sid, sid), newest, st, sid in excluded)
            except (OSError, EOFError) as error:
                conn.rollback()
                print(f"sess search skipped {source.name}: {error}", file=sys.stderr)
            # Avoid synchronous commits for hundreds of unchanged files.
            if done % 10 == 0:
                with conn:
                    conn.execute("UPDATE progress SET done=? WHERE id=1", (done,))
        with conn:
            conn.execute("DELETE FROM progress")


class IndexVersionError(Exception):
    pass


def _damaged(error):
    return (isinstance(error, IndexVersionError) or
            (getattr(error, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB))


def update(claude, codex, sess, *, rebuild=False):
    sess.mkdir(parents=True, exist_ok=True)
    path = database(sess)
    with (sess / "search.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        try:
            if not rebuild:
                _update(path, claude, codex, sess)
                return
        except (sqlite3.DatabaseError, IndexVersionError) as error:
            if not _damaged(error):
                raise
        for ending in ("", "-wal", "-shm"):
            path.with_name(path.name + ending).unlink(missing_ok=True)
        _update(path, claude, codex, sess)


def query_expression(query):
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFC", query[:1024]))
    return " AND ".join(f'"{word}"*' for word in dict.fromkeys(words))


def _snippet(text, opening, closing):
    parts = []
    hit = False
    remaining = 600
    for part in re.split(f"({re.escape(opening)}|{re.escape(closing)})", text):
        if part in (opening, closing):
            hit = part == opening
        elif part:
            display = re.sub(r"\s+", " ", part)
            parts.append({"t": display[:remaining], "hit": hit})
            remaining -= len(display)
            if remaining <= 0:
                parts.append({"t": "…", "hit": False})
                break
    return parts


def find_text(conn, query, limit):
    expr = query_expression(query)
    if not expr:
        return []
    hits = [dict(row) for row in conn.execute(SEARCH_SQL, (expr, limit))]
    if not hits:
        return []
    # Markers are split before serializing. Transcript text is never interpreted as HTML.
    nonce = os.urandom(8).hex()
    opening, closing = f"\x01{nonce}\x02", f"\x03{nonce}\x04"
    values = ",".join("(?)" for _ in hits)
    snippets = dict(conn.execute(
        f"""WITH chosen(id) AS MATERIALIZED (VALUES {values})
            SELECT rowid, snippet(spoken,0,?,?,' … ',24)
            FROM spoken WHERE spoken MATCH ? AND EXISTS (SELECT 1 FROM chosen WHERE id=spoken.rowid)""",
        (*(hit["id"] for hit in hits), opening, closing, expr),
    ))
    for hit in hits:
        hit["snippet"] = _snippet(snippets.get(hit.pop("id"), ""), opening, closing)
    return hits


# The CLI's database initializer also runs migrations. Force its SQLite
# connections to be read-only so it can search an existing compatible index.
_READ_ONLY_NODE = """
import {registerHooks} from 'node:module';
registerHooks({
    resolve(specifier, context, next) {
        const resolved = next(specifier, context);
        if (specifier !== 'better-sqlite3') return resolved;
        const proxy = `import Database from ${JSON.stringify(resolved.url)};
            export default class ReadOnlyDatabase extends Database {
                constructor(path, options) {
                    super(path, {...options, readonly: true, fileMustExist: true});
                    this.pragma('mmap_size = 2147418112');
                }
            }`;
        return {url: 'data:text/javascript,' + encodeURIComponent(proxy), format: 'module', shortCircuit: true};
    }
});
"""
_MEANING_LOCATION = re.compile(rf"^\s*Lines (\d+)-(\d+) in (.+?({SESSION_ID})\.jsonl(?:\.zst)?) \(",
                               re.M)
_MEANING_HEADER = re.compile(r"(?m)(?=^\s*\d+\. \[)")


def _meaning_location(conn, source, sid, start, end):
    match = ROLLOUT.fullmatch(Path(source).name)
    if match:
        sid = "codex:" + sid
    return conn.execute(
        """SELECT m.identity, m.who, m.ts, spoken.text
           FROM files f JOIN messages m ON m.file=f.id JOIN spoken ON spoken.rowid=m.id
           WHERE f.sid=? AND f.excluded=0 AND m.line BETWEEN ? AND ?
           ORDER BY m.line LIMIT 1""", (sid, start, end),
    ).fetchone()


def _meaning_results(conn, output, limit):
    results = {}
    seen = set()
    for block in _MEANING_HEADER.split(output):
        location = _MEANING_LOCATION.search(block)
        if not location:
            continue
        start, end, path, sid = location.groups()
        hit = _meaning_location(conn, path, sid, int(start), int(end))
        if not hit or hit["identity"] in seen:
            continue
        seen.add(hit["identity"])
        target = conn.execute(
            """SELECT f.branch AS key, f.sid, m.pos, m.ts, m.who
               FROM messages m JOIN files f ON f.id=m.file
               WHERE m.identity=? AND f.excluded=0
               ORDER BY f.newest DESC, f.sid DESC, m.pos DESC LIMIT 1""",
            (hit["identity"],),
        ).fetchone()
        key = target["key"]
        if key in results:
            results[key]["more"] += 1
        elif len(results) < limit:
            text = " ".join(hit["text"].split())
            results[key] = {**target, "snippet": [{"t": text[:240], "hit": False}], "more": 0}
    return list(results.values())


class SearchService:
    """The web process reads results and supervises the separate incremental writer."""
    def __init__(self, directory):
        self.path = database(directory)
        self.command = shutil.which("episodic-memory") or shutil.which(
            os.fspath(Path.home() / ".local" / "bin" / "episodic-memory"),
        )
        self.meaning_lock = threading.Lock()
        self.wake = threading.Event()
        self.rebuild = threading.Event()
        self.stopping = threading.Event()
        self.running = threading.Event()
        self.worker = None

    def _run(self):
        while not self.stopping.is_set():
            self.wake.clear()
            args = [sys.executable, "-B", str(Path(__file__).resolve()), "--update"]
            if self.rebuild.is_set():
                self.rebuild.clear()
                args.append("--rebuild")
            self.running.set()
            try:
                self.worker = subprocess.Popen(args)
                if self.stopping.is_set():
                    self.worker.terminate()
                self.worker.wait()
            except OSError as error:
                print(f"sess search updater: {error}", file=sys.stderr)
            finally:
                self.worker = None
                self.running.clear()
            self.wake.wait(INTERVAL)

    def start(self):
        threading.Thread(target=self._run, name="search-supervisor", daemon=True).start()

    def stop(self):
        self.stopping.set()
        self.wake.set()
        worker = self.worker
        if worker and worker.poll() is None:
            worker.terminate()

    def _meaning_output(self, query, limit):
        if not self.command or not self.meaning_lock.acquire(blocking=False):
            return ""
        try:
            # The CLI consumes recognized flags anywhere in argv. A leading
            # space keeps a query like "--help" a literal query argument.
            env = dict(os.environ)
            flag = "--import=data:text/javascript," + quote(_READ_ONLY_NODE, safe="")
            env["NODE_OPTIONS"] = f"{env.get('NODE_OPTIONS', '')} {flag}".strip()
            literal = " " + query[:1024].replace("\0", " ")
            with subprocess.Popen(
                [self.command, "search", "--vector", "--exclude-sidechains",
                 "--limit", str(min(100, 3 * limit)), literal],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, errors="replace", start_new_session=True,
            ) as process:
                try:
                    output, _ = process.communicate(timeout=MEANING_TIMEOUT)
                except subprocess.TimeoutExpired:
                    # The CLI starts a separate Node subprocess for search.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.communicate()
                    return ""
                return output if process.returncode == 0 else ""
        except OSError:
            return ""
        finally:
            self.meaning_lock.release()

    def search(self, query, mode, limit):
        result = {"results": [], "indexing": None, "meaning": bool(self.command)}
        if not self.path.exists():
            if self.running.is_set():
                result["indexing"] = {"done": 0, "total": 0}
            return result
        try:
            # Do not keep a read connection open while the semantic CLI runs.
            output = self._meaning_output(query, limit) if query.strip() and mode == "meaning" else ""
            with closing(reader(self.path)) as conn:
                if conn.execute("PRAGMA user_version").fetchone()[0] != VERSION:
                    if self.running.is_set():
                        result["indexing"] = {"done": 0, "total": 0}
                        return result
                    raise IndexVersionError()
                progress = conn.execute("SELECT done,total FROM progress WHERE id=1").fetchone()
                if progress:
                    result["indexing"] = dict(progress)
                deadline = time.monotonic() + 12
                conn.set_progress_handler(lambda: time.monotonic() > deadline, 2000)
                # Ranking and snippets must see the same version while the updater commits.
                conn.execute("BEGIN")
                if mode == "text":
                    result["results"] = find_text(conn, query, limit)
                elif output:
                    result["results"] = _meaning_results(conn, output, limit)
        except (sqlite3.DatabaseError, IndexVersionError) as error:
            if _damaged(error):
                if not self.running.is_set():
                    self.rebuild.set()
                    self.wake.set()
                result["indexing"] = {"done": 0, "total": 0}
        return result

    def source(self, sid):
        """The exact file supplying a search hit and its uncompressed size."""
        try:
            with closing(reader(self.path)) as conn:
                row = conn.execute(
                    "SELECT path,offset,dev,inode,birth,size,mtime FROM files WHERE sid=? AND excluded=0", (sid,),
                ).fetchone()
                return dict(row) if row else None
        except sqlite3.DatabaseError:
            return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", required=True)
    parser.add_argument("--rebuild", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    os.nice(10)
    update(*homes(), rebuild=args.rebuild)


if __name__ == "__main__":
    main()
