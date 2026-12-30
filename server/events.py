"""One demand-driven collector for the /next EventSource clients."""
import hashlib
import json
import fastjson
import logging
import math
from pathlib import Path
import re
import select
import threading
import time
import uuid

import asks
import defaults
import outbox

HERE = Path(__file__).resolve().parent
# The app has the built interface beside the server, a checkout beside the server folder.
DIST = next((d for d in (HERE / "ui/dist", HERE.parent / "ui/dist") if d.is_dir()), HERE / "ui/dist")
BOOT = uuid.uuid4().hex
PING = 20
WRITE_TIMEOUT = 5
# Internal scan results and naming inputs. Keep the last prompt for search and preview,
# and last_real (Claude's last real answer, keep-warm pings excluded) for the unread glow.
OMIT = {"title_source", "pid", "codex_window", "first_prompt",
        "forked_from", "keepalive", "members", "prompts"}


def cost_summary(cost):
    """Fields used for inline prices. Token counts stand in for unknown prices."""
    if not cost:
        return cost
    result = {k: cost[k] for k in ("usd", "unpriced_requests", "usd_by_provider") if k in cost}
    if cost.get("usd") is None:
        result["tokens"] = {"total": cost["tokens"]["total"]}
    return result


def cost_version(cost):
    # A member's dates or token breakdown may change without changing the price.
    raw = json.dumps(cost, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.blake2s(raw, digest_size=8).hexdigest()


def branch_cost(handler, query, snapshot):
    key = query.get("key")
    try:
        days = float(query.get("days", handler.days))
        if not key or not math.isfinite(days):
            raise ValueError
    except ValueError:
        return handler.send(400, {"error": "Expected a branch key and valid days"})
    for project in snapshot(days)["projects"]:
        for row in project["sessions"]:
            if row["key"] == key:
                cost = row.get("api_cost")
                return handler.send(200, dict(key=key, sid=row["sid"], api_cost=cost,
                                              version=cost_version(cost) if cost else None))
    return handler.send(404, {"error": "Branch not found"})


def session_row(row, box, questions=None):
    result = {k: v for k, v in row.items() if k not in OMIT}
    if cost := row.get("api_cost"):
        current = next((m["cost"] for m in cost["members"] if m["sid"] == row["sid"]), None)
        result["api_cost"] = dict(cost_summary(cost), current=cost_summary(current), version=cost_version(cost))
    if questions:
        result["asks"] = questions
    result["outbox"] = []
    for item in outbox.visible_items(row["sid"], box):
        # A receipt can contain another copy of the entire prompt and batch.
        if receipt := item.get("receipt"):
            item = dict(item, receipt={k: receipt[k] for k in ("sid", "after", "sent_at") if k in receipt})
        result["outbox"].append(item)
    return result


def normalize(data):
    sessions, projects = {}, {}
    box = outbox.load()
    questions = asks.rows()
    for project in data["projects"]:
        keys = []
        for row in project["sessions"]:
            key = row["key"]
            keys.append(key)
            sessions[key] = session_row(row, box, questions.get(key))
        projects[project["cwd"]] = dict(project, sessions=keys, api_cost=cost_summary(project.get("api_cost")))
    # The browser computes pace from week and resets, just like countdowns.
    usage = {provider: {k: v for k, v in meter.items()
                        if k in ("week", "resets", "five_hour", "five_resets", "reset_credits", "next_credit_expires")} if meter else None
             for provider, meter in data["usage"].items()}
    return dict(sessions=sessions, projects=projects, order=list(projects), usage=usage,
                usage_period=True, plan_value=data.get("plan_value"), auto_slim=data.get("auto_slim", True),
                new_session_permission=data.get("new_session_permission"), setup_done=data.get("setup_done"),
                new_session_agent=data.get("new_session_agent"), quick_folder=data.get("quick_folder"),
                **{k: data[k] for k in ("dialogs", "warnings", "codex", "codex_models", "totals", "days", "now")})


def changes(old, new):
    diff = {k: v for k, v in new.items() if k not in ("sessions", "projects", "now") and old[k] != v}
    for name in ("sessions", "projects"):
        before, after = old[name], new[name]
        rows = dict.fromkeys(before.keys() - after.keys())
        for key, row in after.items():
            previous = before.get(key)
            if previous is None:
                rows[key] = row
            elif previous != row:
                fields = dict.fromkeys(previous.keys() - row.keys())
                fields.update((k, v) for k, v in row.items() if k not in previous or previous[k] != v)
                rows[key] = fields
        if rows:
            diff[name] = rows
    return diff


LATEST_FOR = 120     # seconds the last finished list is good enough to start a page with


class Page:
    def __init__(self, days, sid, cursor):
        self.days = days
        self.sid = sid
        self.cursor = cursor
        self.pending = None
        self.window = None


class Hub:
    def __init__(self, snapshot, conversation, revision, distill=None):
        self.snapshot = snapshot
        self.conversation = conversation
        self.revision = revision
        self.distill = distill
        self.condition = threading.Condition()
        self.pages = set()
        self.worker = None
        self.watcher = None
        self.generation = 0
        self.rev = 0
        self.latest = {}     # days -> (when, the last finished list), for a page that has just opened

    def changed(self):
        with self.condition:
            if self.pages:
                self.generation += 1
                self.condition.notify_all()

    def _run(self, generation):
        # Only the latest list matters. Writers diff against their own last
        # successful send, so a slow browser can skip intermediate snapshots.
        lists = {}
        last = None
        due = rested = 0
        while True:
            with self.condition:
                if not self.pages:
                    self.worker = None
                    return
                force = generation != self.generation
                generation = self.generation
                days = {p.days for p in self.pages}
            try:
                current = self.revision()
                started = time.monotonic()
                # With many agents at work something changes all the time. Then the list rests twice as long as
                # building it took, up to 8 s; what the user does here (force) always shows at once.
                if force or last != current and started >= rested or started >= due:
                    lists.clear()
                    last = current
                lists = {d: lists[d] for d in days if d in lists}
                for d in days:
                    if d not in lists:
                        data = self.snapshot(d, force=force)
                        lists[d] = normalize(data)
                        self.latest[d] = time.time(), lists[d]
                        # The legacy route may reuse a snapshot for 1.5 s
                        # after a change. Retry until the revision catches up.
                        if data.get("rev", current) != current:
                            last = None
                        took = time.monotonic() - started
                        rested = started + took + (min(8, 2 * took) if took > .2 else 0)
                        due = max(rested, started + took + 5)       # also counted from the end: on a busy Mac one list
                                                                    # took over 5 s, and the next began at once
            except Exception:
                logging.exception("Event collection failed")
                lists.clear()
            with self.condition:
                self.rev += 1
                for p in self.pages:
                    if p.days in days:
                        p.pending = self.rev, lists.get(p.days)
                self.condition.notify_all()
                self.condition.wait_for(lambda: self.generation != generation or not self.pages or
                                        any(p.days not in days for p in self.pages), timeout=1)

    def _watch(self):
        # One shared transcript poll per (session, cursor). A slow daemon
        # read must never hold up list updates or action acknowledgements.
        while True:
            with self.condition:
                watching = {p for p in self.pages if p.sid}
                if not watching:
                    self.watcher = None
                    return
                generation = self.generation
                groups = {}
                for p in watching:
                    if p.window is None:
                        groups.setdefault((p.sid, p.cursor), []).append(p)
            distills = {}
            for key, pages in groups.items():
                with self.condition:
                    if self.pages.isdisjoint(pages):
                        continue
                try:
                    result = self.conversation(*key)
                except Exception as exc:
                    result = {"error": str(exc)}
                sid = key[0]
                if self.distill and not sid.startswith("codex:") and sid not in distills:
                    try:
                        distills[sid] = self.distill(sid)
                    except Exception:
                        # Like the legacy poll, keep the last good state and retry.
                        distills[sid] = None
                with self.condition:
                    for p in pages:
                        p.window = result, distills.get(sid)
                    self.condition.notify_all()
            with self.condition:
                self.condition.wait_for(lambda: self.generation != generation or
                                        {p for p in self.pages if p.sid} != watching, timeout=1)

    def serve(self, handler, query):
        try:
            days = float(query.get("days", handler.days))
            if not math.isfinite(days):
                raise ValueError
        except ValueError:
            return handler.send(400, {"error": "bad days"})
        page = Page(days, query.get("sid"), query.get("conv"))
        handler.close_connection = True
        handler.connection.settimeout(WRITE_TIMEOUT)
        try:
            handler.send_response(200)
            handler.common_headers("text/event-stream")
            handler.send_header("Connection", "close")
            handler.end_headers()
            with self.condition:
                self.pages.add(page)
                rev = self.rev
                # The next list can take a minute on a busy Mac. Until then the page shows the last one, not nothing.
                at, known = self.latest.get(days, (0, None))
                if known and time.time() - at < LATEST_FOR:
                    page.pending = rev, {**known, "now": time.time()}
                if self.worker is None:
                    self.worker = threading.Thread(target=self._run, args=(self.generation,),
                                                   daemon=True, name="sess-events")
                    self.worker.start()
                if page.sid and self.watcher is None:
                    self.watcher = threading.Thread(target=self._watch, daemon=True, name="sess-transcripts")
                    self.watcher.start()
                self.condition.notify_all()
            self._stream(handler, page, rev)
        except OSError:
            pass
        finally:
            with self.condition:
                self.pages.discard(page)
                self.condition.notify_all()

    def _stream(self, handler, page, rev):
        def send(name, data):
            # Compact JSON on one line (orjson escapes newlines inside strings, as json.dumps does).
            handler.wfile.write(f"id: {rev}\nevent: {name}\ndata: ".encode() + fastjson.dumps(data) + b"\n\n")

        send("hello", dict(v=1, rev=rev, boot=BOOT))
        ping = time.monotonic() + PING
        previous = activity = history = error = last_distill = None
        snapshot = None

        def ready():
            return page.pending is not None or page.window is not None

        while True:
            # GET has no request body. Readability here normally means EOF.
            if select.select([handler.connection], [], [], 0)[0]:
                return
            if time.monotonic() >= ping:
                send("ping", {})
                ping += PING
            with self.condition:
                if not self.condition.wait_for(ready, timeout=.5):
                    continue
                listed = page.pending is not None
                if listed:
                    rev, snapshot = page.pending
                    page.pending = None
                conv, distill = page.window or (None, None)
                page.window = None
                cursor = page.cursor
                if conv and "end" in conv:
                    page.cursor = str(conv["end"])
            # The open conversation doesn't wait for the first list, which can take a while after a restart.
            if listed:
                if snapshot is None:
                    return  # EventSource reconnects with a fresh snapshot
                if previous is None:
                    send("snapshot", snapshot)
                elif previous is not snapshot:
                    patch = changes(previous, snapshot)
                    if patch:
                        send("patch", patch)
                previous = snapshot
            if distill is not None and distill != last_distill:
                send("distill", dict(sid=page.sid, **distill))
                last_distill = distill
            if not conv:
                continue
            if conv.get("error"):
                if conv["error"] != error:
                    send("conv", dict(sid=page.sid, **conv))
                error = conv["error"]
                continue
            if error or cursor != page.cursor or conv.get("replace") or conv.get("distill_history") != history:
                send("conv", dict(sid=page.sid, **conv))
            error = None
            history = conv.get("distill_history")
            if conv.get("activity") != activity:
                activity = conv["activity"]
                send("activity", dict(sid=page.sid, **activity))


# The id follows from the key in chromex's manifest, so no website can have it.
CHROMEX = "chrome-extension://mficbpohcfgifjhdpgeacbpfkoolhkep"


def serve_ui(handler, path, token):
    html = path in ("/next", "/next/", "/next/index.html")
    relative = "index.html" if html else path[len("/next/"):]
    match = re.fullmatch(r"assets/[\w.-]+-[\w-]{8,}\.(js|css)", relative)
    if html or match:
        try:
            file = (DIST / relative).resolve()
            file.relative_to(DIST)
            data = file.read_bytes()
        except (ValueError, OSError, RuntimeError):
            pass
        else:
            if html:
                # The first session list can take a minute. The setup page must not wait for it.
                done = b"done" if defaults.load()["setup_done"] else b"needed"
                data = data.replace(b"__SESS_TOKEN__", token.encode()).replace(b"__SESS_SETUP__", done)
                return handler.send(200, data, "text/html", framed_by=CHROMEX)
            media = "text/javascript" if match[1] == "js" else "text/css"
            return handler.send(200, data, media, cache="public, max-age=31536000, immutable")
    return handler.send(404, {"error": "not found"})
