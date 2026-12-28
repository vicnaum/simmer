"""sess <-> Codex app-server daemon (docs/codex.md).

One persistent connection (reconnects on demand). sess subscribes to every thread that is loaded in the daemon,
so approval requests reach it; whoever answers first (sess or a Codex terminal UI) wins. Conversations are read
with thread/read and turned into the same display rows transcript.py produces for Claude.
"""
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import uuid

import actions
import codexws
import ask_blocks
from hooks.sess_hook import ASK_RULE

APPROVALS = {"item/commandExecution/requestApproval": "command", "item/fileChange/requestApproval": "patch",
             "execCommandApproval": "command", "applyPatchApproval": "patch",
             "item/tool/requestUserInput": "question", "item/permissions/requestApproval": "permissions",
             "mcpServer/elicitation/request": "elicitation"}
MAX_TEXT, MAX_OUT = 20_000, 4_000
SIDEBAR_SOURCES = ["cli", "vscode", "appServer", "subAgent", "subAgentThreadSpawn", "subAgentOther"]
THREAD_IN_TITLE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[0-9a-f]{4}(?:-[0-9a-f]{1,12})?")
ITERM_PANES = """
tell application "iTerm2"
    set rows to ""
    repeat with w in windows
        repeat with t in tabs of w
            repeat with s in sessions of t
                set rows to rows & (id of s as text) & tab & (tty of s) & tab & (name of s) & linefeed
            end repeat
        end repeat
    end repeat
    return rows
end tell
"""


def terminal_command(*args):
    """Best-effort terminal observation. Missing tools or inaccessible panes give no proof."""
    try:
        result = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout if result.returncode == 0 else ""


def daemon_client_pids(sockets, path):
    """Match macOS lsof peer addresses to sockets on the shared daemon's control path."""
    entries = [line.split(maxsplit=7) for line in sockets.splitlines()]
    unix = [fields for fields in entries if len(fields) == 8 and fields[4] == "unix"]
    peers = {"->" + fields[5] for fields in unix if fields[7] == path}
    return {fields[1] for fields in unix if fields[7] in peers}


def match_terminals(ids, panes, foreground):
    matches = {}
    for backend, addr, tty, title in panes:
        pid = foreground.get(tty)
        if not pid:
            continue
        shown = set(THREAD_IN_TITLE.findall(title))
        if len(shown) != 1:
            continue
        prefix = shown.pop()
        tids = [tid for tid in ids if tid.startswith(prefix)]
        if len(tids) == 1:
            matches.setdefault(tids[0], set()).add((backend, addr, pid))
    return {tid: next(iter(targets)) for tid, targets in matches.items() if len(targets) == 1}


def shared_terminals(ids):
    """Find titled Codex panes with a foreground client of this daemon."""
    if not ids:
        return {}
    path = os.path.realpath(codexws.daemon_socket())
    peers = daemon_client_pids(terminal_command("lsof", "-nP", "-U", "-a", "-c", "codex"), path)
    foreground = {}
    iterm_running = False
    for line in terminal_command("ps", "-ax", "-o", "pid=,tty=,stat=,comm=").splitlines():
        fields = line.split(maxsplit=3)
        if len(fields) != 4:
            continue
        pid, tty, stat, command = fields
        if pid in peers and "+" in stat:
            foreground["/dev/" + tty] = pid
        iterm_running |= command.endswith("/iTerm2")
    if not foreground:
        return {}
    outputs = {"tmux": terminal_command("tmux", "list-panes", "-a", "-F",
                                        "#{pane_id}\t#{pane_tty}\t#{pane_title}")}
    if iterm_running:
        outputs["iterm"] = terminal_command("osascript", "-e", ITERM_PANES)
    panes = []
    for backend, output in outputs.items():
        for line in output.splitlines():
            fields = line.split("\t", 2)
            if len(fields) == 3:
                panes.append((backend, *fields))
    return match_terminals(ids, panes, foreground)


def _cut(s, n):
    s = s or ""
    return s if len(s) <= n else s[:n] + f"\n… [{len(s) - n:,} more characters]"


def card_marker(tid):
    return os.path.join(actions.SESS, "codex-cards", str(uuid.UUID(tid)))


def card_instructions(client, cwd, timeout=5):
    # developerInstructions replaces the configured value. If we cannot read it,
    # leave the override out so Codex keeps the user's instructions.
    if not cwd:
        return {}
    try:
        config = client.request("config/read", {"cwd": cwd, "includeLayers": False}, timeout=timeout)["config"]
        own = config.get("developer_instructions")
    except (OSError, RuntimeError, KeyError, TypeError, AttributeError):
        return {}
    if own is not None and not isinstance(own, str):
        return {}
    return {"developerInstructions": own + "\n\n" + ASK_RULE if own else ASK_RULE}


def resume_params(client, tid, thread, timeout=5):
    params = {"threadId": tid, "excludeTurns": True}
    # Subscribing to an unrelated terminal thread also uses thread/resume.
    try:
        if os.path.isfile(card_marker(tid)):
            if not (thread or {}).get("cwd"):
                thread = client.request("thread/read", {"threadId": tid, "includeTurns": False}, timeout=timeout)["thread"]
            params.update(card_instructions(client, thread.get("cwd"), timeout))
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, AttributeError):
        pass
    return params


class Bridge:
    def __init__(self, on_change=None):
        self.lock = threading.RLock()
        self.connect_lock = threading.Lock()
        self.subscription_lock = threading.Lock()
        self.client = None
        self.generation = None
        self.failed_at = 0
        self.error = None
        self.subscribed = set()
        self.released = set()        # threads sess let go of (stopped / archived): never re-subscribed
        self.threads = {}            # id -> thread dict (from thread/list)
        self.threads_file = None
        self.terminals = {}          # id -> verified daemon-backed pane in the last refresh
        self.list_due = 0            # when to ask Codex for its threads again
        self.archived_due = 0
        self.whole_due = 0
        self.refreshing = False
        self.pending = {}            # our id -> approval and owning connection
        self.by_rid = {}
        self.resolved_early = set()
        self.read_cache = {}         # thread id -> (updatedAt, n_events, rows, images)
        self.model_cache = (0, [])   # fetchedAt, visible model/list rows
        self.models_wait_until = 0
        self.pending_overrides = {}  # thread id -> model/effort for the next turn/start
        self.events = 0              # bumps on any thread notification (cheap change detection)
        self.on_change = on_change or (lambda: None)

    # ---------- connection ----------
    def conn(self):
        with self.connect_lock:
            with self.lock:
                if self.client and self.client.alive:
                    return self.client
                if time.time() - self.failed_at < 15:
                    raise RuntimeError(self.error or "Codex daemon unavailable")
                if self.generation is not None:
                    self._retire(self.generation)
                generation = self.generation = object()
            try:
                client = codexws.Client(
                    lambda method, p: self._notify(generation, method, p),
                    lambda rid, method, p: self._request(generation, rid, method, p),
                    name="sess", on_disconnect=lambda: self._retire(generation))
                with self.lock:
                    if self.generation is not generation or not client.alive:
                        raise ConnectionError("connection lost during initialize")
                    self.client = client
                    self.error = None
                    return client
            except Exception as e:
                self._retire(generation)
                with self.lock:
                    self.failed_at, self.error = time.time(), f"Codex daemon: {e}"
                raise RuntimeError(self.error)

    def _retire(self, generation):
        with self.lock:
            if self.generation is not generation:
                return
            self.generation = self.client = None
            self.subscribed.clear()
            self.terminals.clear()
            self.resolved_early.clear()
            self.read_cache.clear()
            self.events += 1
            self.list_due = 0
            for d in self.by_rid.values():
                d["state"] = "gone"
                d["cond"].set()
            self.by_rid.clear()
        self.on_change()

    def available(self):
        try:
            self.conn()
            return True
        except RuntimeError:
            return False

    # ---------- notifications / server requests ----------
    def _notify(self, generation, method, p):
        with self.lock:
            if self.generation is not generation:
                return
            if method == "serverRequest/resolved":
                key = (generation, p.get("requestId"))
                d = self.by_rid.get(key)
                if d and d["state"] in ("pending", "answering"):
                    d["state"] = "gone"
                    d["cond"].set()
                elif not d:
                    self.resolved_early.add(key)   # answered before our worker registered it
            else:
                tid = p.get("threadId") or (p.get("thread") or {}).get("id")
                if method == "thread/status/changed" and tid in self.threads:
                    self.threads[tid]["status"] = p.get("status")
                if method in ("thread/started", "thread/archived", "thread/unarchived", "thread/deleted", "thread/name/updated"):
                    self.list_due = 0
                    if method == "thread/deleted":
                        self.threads.pop(tid, None)
                    elif method == "thread/name/updated":
                        name = p.get("threadName") or p.get("name")
                        if name and tid in self.threads:
                            self.threads[tid]["name"] = name
                    elif method != "thread/started":
                        self._mark_archived(tid, {"thread/archived": True, "thread/unarchived": False}.get(method))
                if tid and "elta" not in method:
                    self.events += 1
        if method in ("serverRequest/resolved", "thread/status/changed", "turn/completed", "turn/started",
                      "item/completed", "thread/started"):
            self.on_change()

    def _mark_archived(self, tid, on):
        """The kept list follows at once; asking Codex again finds only threads whose content changed."""
        t = self.threads.get(tid)
        if t and on is not None:
            t.pop("_archived", None)
            if on:
                t["_archived"] = True
        self.archived_due = 0

    def _request(self, generation, rid, method, p):
        kind = APPROVALS.get(method)
        if not kind:
            raise RuntimeError("not handled by Simmer")
        key = (generation, rid)
        did = "cx" + uuid.uuid4().hex[:10]
        d = dict(id=did, generation=generation, kind=kind, params=p, state="pending", rid=rid,
                 cond=threading.Event(), created=time.time())
        if kind == "elicitation":
            d["elicitation"] = actions.elicitation_input(p.get("serverName"), p.get("message"), p.get("mode"),
                                                         p.get("requestedSchema"), p.get("url"))
        with self.lock:
            if self.generation is not generation or key in self.resolved_early:
                self.resolved_early.discard(key)
                return codexws.NO_REPLY
            self.pending[did] = d
            self.by_rid[key] = d
        self.on_change()
        d["cond"].wait(3600)
        with self.lock:
            if self.by_rid.get(key) is d:
                self.by_rid.pop(key)
            expired = d["state"] == "pending"
            d["state"] = "gone"
        if expired:
            self.on_change()
        return codexws.NO_REPLY

    def dialogs(self):
        with self.lock:
            if not self.client or not self.client.alive:
                return []
            now = time.time()
            for k in [k for k, d in self.pending.items() if d["state"] != "pending" and now - d["created"] > 600]:
                del self.pending[k]
            out = []
            for d in self.pending.values():
                if d["state"] != "pending" or d["generation"] is not self.generation:
                    continue
                p = d["params"]
                if d["kind"] == "elicitation":
                    out.append(dict(id=d["id"], sid="codex:" + (p.get("threadId") or ""), created=d["created"],
                                    tool="elicitation", mode="codex", input=d["elicitation"]))
                    continue
                out.append(dict(id=d["id"], sid="codex:" + (p.get("threadId") or ""), created=d["created"],
                                tool="codex:" + d["kind"], mode="codex",
                                input={k: p.get(k) for k in ("command", "cwd", "reason", "questions", "permissions",
                                                              "grantRoot", "networkApprovalContext",
                                                              "availableDecisions") if p.get(k) is not None}))
            return out

    def answer(self, did, a):
        with self.lock:
            d = self.pending.get(did)
            c = self.client
            if (not d or d["state"] != "pending" or d["generation"] is not self.generation
                    or not c or not c.alive):
                raise ValueError("that request is no longer open")
            action = a.get("action")
            if d["kind"] in ("command", "patch"):
                dec = {"allow": "accept", "allow_session": "acceptForSession", "deny": "decline",
                       "cancel": "cancel"}.get(action)
                if not dec:
                    raise ValueError("action must be allow, allow_session, deny or cancel")
                offered = d["params"].get("availableDecisions")
                if offered is not None and (not isinstance(offered, list) or dec not in offered):
                    raise ValueError("Codex did not offer that approval decision")
                out = {"decision": dec}
            elif d["kind"] == "question":
                answers = a.get("answers") or {}
                ids = [q["id"] for q in d["params"].get("questions") or []]
                if not isinstance(answers, dict) or not all(
                        isinstance(answers.get(qid), str) and answers[qid].strip() for qid in ids):
                    raise ValueError("answer every question")
                out = {"answers": {qid: {"answers": [answers[qid]]} for qid in ids}}
            elif d["kind"] == "elicitation":
                out = actions.elicitation_answer(d["elicitation"], a)
            else:
                raise ValueError("answer this one in the Codex terminal")
            d["state"] = "answering"
        try:
            c.respond(d["rid"], out)
        except OSError as e:
            raise ValueError("the Codex connection closed before the answer could be sent") from e
        finally:
            with self.lock:
                d["state"] = "gone"
                d["cond"].set()
            self.on_change()
        return {"ok": True}

    # ---------- threads ----------
    def list(self, days=7, kept=(), wait=False):
        """Return the last successful snapshot immediately (except for the one-shot CLI dump)."""
        with self.lock:
            refresh = not self.refreshing and time.time() >= self.list_due
            if refresh:
                self.refreshing = True
                self.list_due = math.inf        # 0 again when something changes while it runs
        if refresh:
            if wait:
                self._refresh_threads()
            else:
                threading.Thread(target=self._refresh_threads, daemon=True).start()
        cut = time.time() - days * 86400
        with self.lock:
            return [dict(t) for t in self.threads.values() if (t.get("updatedAt") or 0) >= cut
                    or (t.get("status") or {}).get("type") == "active" or "codex:" + t["id"] in kept]

    def _refresh_threads(self):
        started = time.time()
        try:
            c = self.conn()
            whole = started >= self.whole_due
            seen = self._walk(c, False, whole)
            if whole or started >= self.archived_due:
                try:   # older daemons may not support the archived filter
                    seen |= self._walk(c, True, whole)
                    self.archived_due = time.time() + 600
                except codexws.RPCError:
                    whole = False
            with self.lock:
                if self.client is not c:
                    return
                if whole:       # only a walk through everything shows which ones are gone
                    self.threads = {tid: t for tid, t in self.threads.items() if tid in seen}
                    self.whole_due = time.time() + 6 * 3600
                threads = dict(self.threads)
            try:
                loaded = self._loaded_ids(c)
            except (RuntimeError, OSError):
                with self.lock:
                    loaded = list(self.subscribed)
            self._subscribe_loaded(c, loaded, threads)
            with self.lock:
                if self.client is not c:
                    return
                self.threads = {**self.threads, **threads}
            self.save_threads()
            self.on_change()
            try:
                terminals = shared_terminals(loaded)
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
                terminals = {}
            with self.lock:
                if self.client is not c:
                    return
                changed = terminals != self.terminals
                self.terminals = terminals
            if changed:
                self.on_change()
        except (RuntimeError, OSError) as e:
            print(f"Codex sessions not refreshed: {e!r}", file=sys.stderr, flush=True)
        finally:
            with self.lock:
                self.refreshing = False
                # A list costs Codex seconds. Asked again right away, a busy one never gets to anything else; changes of the
                # threads in use arrive by themselves (thread/status/changed).
                if self.list_due:
                    self.list_due = time.time() + min(60, max(5, 5 * (time.time() - started)))

    def _walk(self, c, archived, whole):
        """Take over Codex's threads, the last changed first, page by page as they come. All 500 took it 75 s, so normally
        this stops at the first page on which nothing changed. -> the ids seen"""
        seen = set()
        params = {"limit": 10, "sourceKinds": SIDEBAR_SOURCES, "sortKey": "updated_at"}
        for page in self._page_lists(c, "thread/list", {**params, "archived": True} if archived else params):
            changed = False
            with self.lock:
                if self.client is not c:
                    raise RuntimeError("the Codex connection was replaced")
                for t in page:
                    known = self.threads.get(t["id"])
                    if (not known or known.get("updatedAt") != t.get("updatedAt")
                            or bool(known.get("_archived")) != archived):
                        changed = True
                    self.threads[t["id"]] = {**t, "_archived": True} if archived else t
                    seen.add(t["id"])
            if changed:
                self.on_change()
            elif not whole:
                break
        return seen

    def save_threads(self):
        """The last list, for the next start: until Codex has answered, the sidebar shows these."""
        if self.threads_file:
            with self.lock:
                rows = list(self.threads.values())
            try:
                actions.atomic_json(self.threads_file, rows, mode=0o600)
            except (OSError, TypeError, ValueError) as error:
                print(f"Codex threads not saved: {error}", file=sys.stderr, flush=True)

    def load_threads(self, path):
        self.threads_file = path
        try:
            with open(path) as f:
                rows = json.load(f)
            # What was running then is not known to run now.
            saved = {t["id"]: {**t, "status": {"type": "notLoaded"}} for t in rows}
        except (OSError, ValueError, KeyError, TypeError):
            return
        with self.lock:
            self.threads = {**saved, **self.threads}
            if saved:
                self.whole_due = time.time() + 1800

    @staticmethod
    def _pages(c, method, params):
        for page in Bridge._page_lists(c, method, params):
            yield from page

    @staticmethod
    def _page_lists(c, method, params):
        cursors = set()
        while True:
            # A busy Codex needs 10 s and more for a page. After a start there is no earlier list to fall back on.
            page = c.request(method, params, timeout=45)
            yield page.get("data") or []
            cursor = page.get("nextCursor")
            if not cursor:
                return
            if cursor in cursors:
                raise RuntimeError(f"{method} returned a repeated cursor")
            cursors.add(cursor)
            params = {**params, "cursor": cursor}

    def _loaded_ids(self, c):
        return [r if isinstance(r, str) else r.get("id") for r in self._pages(c, "thread/loaded/list", {})]

    def _subscribe_loaded(self, c, ids, threads):
        deadline = time.monotonic() + 10
        with self.lock:
            for tid in ids:
                if tid not in threads and tid in self.threads:
                    threads[tid] = self.threads[tid]
        for tid in ids:
            with self.subscription_lock:
                remaining = deadline - time.monotonic()
                with self.lock:
                    if self.client is not c or remaining <= 0:
                        return
                    if not tid or tid in self.released:
                        continue
                    subscribed = tid in self.subscribed
                    if subscribed and tid in threads:
                        continue
                try:
                    if subscribed:
                        r = c.request("thread/read", {"threadId": tid, "includeTurns": False},
                                      timeout=min(3, remaining))
                    else:
                        r = c.request("thread/resume", resume_params(c, tid, threads.get(tid), min(3, remaining)),
                                      timeout=min(3, remaining))
                except (RuntimeError, OSError):
                    continue
                with self.lock:
                    if self.client is c:
                        self.subscribed.add(tid)
                        if tid not in threads and (r.get("thread") or {}).get("id") == tid:
                            threads[tid] = r["thread"]

    def status(self, tid):
        t = self.threads.get(tid) or {}
        return t.get("status") or {}

    def hold_for_detach(self, tid):
        """Keep the live thread subscribed when its terminal connection closes."""
        with self.subscription_lock:
            c = self.conn()
            status = self.detach_status(c, tid)
            if any("waiting" in flag.lower() for flag in status.get("activeFlags") or []):
                raise ValueError("Answer the pending request before moving this Codex session")
            with self.lock:
                subscribed = tid in self.subscribed
            if not subscribed:
                c.request("thread/resume", resume_params(c, tid, self.threads.get(tid)), timeout=5)
                with self.lock:
                    if self.client is not c:
                        raise ValueError("Lost the Codex daemon connection before detaching")
                    self.subscribed.add(tid)
            with self.lock:
                self.released.discard(tid)
            return c

    @staticmethod
    def detach_status(c, tid):
        thread = c.request("thread/read", {"threadId": tid, "includeTurns": False}, timeout=5).get("thread") or {}
        status = thread.get("status") or {}
        if thread.get("id") != tid or status.get("type") not in ("idle", "active"):
            raise ValueError("The Codex thread is no longer loaded in the shared daemon")
        return status

    def models(self):
        """Visible Codex model catalog, cached because it changes much less often than session polling."""
        with self.lock:
            fetched, models = self.model_cache
            if models and time.time() - fetched < 300:
                return [dict(m) for m in models]
        rows = self.conn().request("model/list", {"includeHidden": False}, timeout=15).get("data") or []
        models = []
        for row in rows:
            efforts = row.get("supportedReasoningEfforts") or []
            models.append({
                "id": row.get("model") or row.get("id"),
                "displayName": row.get("displayName") or row.get("model") or row.get("id"),
                "isDefault": bool(row.get("isDefault")),
                "defaultReasoningEffort": row.get("defaultReasoningEffort"),
                "supportedReasoningEfforts": [e.get("reasoningEffort") for e in efforts
                                               if isinstance(e, dict) and e.get("reasoningEffort")],
                "daybreakAvailability": (row.get("availableAccessPrograms") or {}).get(
                    "daybreakAvailability", "unavailableForModel"),
            })
        models = [m for m in models if m["id"]]
        with self.lock:
            self.model_cache = (time.time(), models)
        return [dict(m) for m in models]

    def models_shown(self):
        """The catalog for the session list: the last known one, or none, when Codex doesn't answer. On 27 Dec 2026 a
        silent daemon failed every collection after a restart, and Simmer showed no session at all."""
        if time.time() < self.models_wait_until:
            return [dict(m) for m in self.model_cache[1] or []]
        try:
            return self.models()
        except (OSError, RuntimeError, ValueError) as error:
            self.models_wait_until = time.time() + 60
            print(f"Codex models not refreshed: {error!r}", flush=True)
            return [dict(m) for m in self.model_cache[1] or []]

    def _model(self, model):
        return next((m for m in self.models() if m["id"] == model), None)

    def thread_settings(self, thread):
        tid = thread["id"]
        with self.lock:
            pending = dict(self.pending_overrides.get(tid) or {})
        model = pending.get("model") or thread.get("model")
        info = next((m for m in self.models_shown() if (m["id"] == model if model else m["isDefault"])), None)
        return {
            "reasoning_effort": thread.get("reasoningEffort"),
            "daybreak_enabled": bool(thread.get("daybreakEnabled")),
            "daybreak_availability": (info or {}).get("daybreakAvailability", "unavailableForModel"),
            "pending_model": pending.get("model"),
            "pending_effort": pending.get("effort"),
        }

    def configure(self, tid, *, model=None, effort=None, daybreak=None):
        with self.lock:
            thread = self.threads.get(tid)
            old_pending = dict(self.pending_overrides.get(tid) or {})
        if not thread:
            raise ValueError("that Codex thread is not in the current session list")
        target_model = model or old_pending.get("model") or thread.get("model")
        info = self._model(target_model)
        if not info:
            raise ValueError("choose a model from the current Codex model list")
        pending = old_pending
        if model is not None:
            pending["model"] = model
            if pending.get("effort") not in info["supportedReasoningEfforts"]:
                pending["effort"] = info.get("defaultReasoningEffort")
        if effort is not None:
            if effort not in info["supportedReasoningEfforts"]:
                raise ValueError(f"{target_model} does not support {effort} reasoning")
            pending["effort"] = effort
        notice = None
        availability = info["daybreakAvailability"]
        desired_daybreak = bool(thread.get("daybreakEnabled")) if daybreak is None else bool(daybreak)
        if desired_daybreak and availability != "available":
            if daybreak is not None:
                if availability == "enrollmentRequired":
                    raise ValueError("Daybreak enrollment is required for this model")
                raise ValueError("Daybreak is unavailable for this model")
            desired_daybreak = False
            notice = f"Daybreak was turned off because {target_model} does not support it."
        if desired_daybreak != bool(thread.get("daybreakEnabled")):
            result = self.conn().request("thread/metadata/update", {
                "threadId": tid, "daybreakEnabled": desired_daybreak,
            }, timeout=15)
            updated = (result or {}).get("thread") if isinstance(result, dict) else None
            with self.lock:
                if updated:
                    self.threads[tid] = updated
                    thread = updated
                else:
                    thread["daybreakEnabled"] = desired_daybreak
                self.list_due = 0
        with self.lock:
            if pending:
                self.pending_overrides[tid] = pending
            self.events += 1
        self.on_change()
        return {"ok": True, "notice": notice, **self.thread_settings(thread)}

    def _turn_params(self, tid, inp):
        with self.lock:
            thread = self.threads.get(tid) or {}
            pending = dict(self.pending_overrides.get(tid) or {})
        params = {"threadId": tid, "input": inp,
                  "cyberAccessProgram": "daybreakBlue" if thread.get("daybreakEnabled") else "standard"}
        params.update({k: v for k, v in pending.items() if v is not None})
        return params, pending

    def _turn_started(self, tid, pending):
        if not pending:
            return
        with self.lock:
            current = self.pending_overrides.get(tid)
            if current == pending:
                self.pending_overrides.pop(tid, None)
            thread = self.threads.get(tid)
            if thread:
                if pending.get("model"):
                    thread["model"] = pending["model"]
                if pending.get("effort"):
                    thread["reasoningEffort"] = pending["effort"]
            self.list_due = 0

    def thread_with_turns(self, tid, max_turns=400, timeout=30, live_only=False):
        """The thread with its turns, oldest first. Pages through thread/turns/list (the paged, non-deprecated
        history API, newest first, full items) and keeps the most recent `max_turns`. thread/read with
        includeTurns is only a fallback: on some threads the daemon answers it with "list_turns is not
        supported yet", and it re-reads the whole history every time."""
        c = self.conn()
        turns, cursor = [], None
        try:
            while len(turns) < max_turns:
                params = {"threadId": tid, "limit": min(100, max_turns - len(turns)),
                          "sortDirection": "desc", "itemsView": "full"}
                if cursor:
                    params["cursor"] = cursor
                r = c.request("thread/turns/list", params, timeout=timeout)
                page = r.get("data") or []
                turns.extend(page)
                cursor = r.get("nextCursor")
                if live_only or not cursor or not page:
                    break
            thread = dict(c.request("thread/read", {"threadId": tid, "includeTurns": False}, timeout=timeout)
                          .get("thread") or {})
            thread["turns"] = list(reversed(turns))
            return thread
        except codexws.RPCError:
            pass
        try:
            return c.request("thread/read", {"threadId": tid, "includeTurns": True}, timeout=60).get("thread") or {}
        except codexws.RPCError:
            pass
        # Some threads (seen while one is open in a Codex window) refuse both turn listings with "list_turns
        # is not supported yet". Item paging still works there: rebuild the turns from it.
        items, cursor = [], None
        try:
            while len(items) < max_turns * 40:
                params = {"threadId": tid, "limit": 200, "sortDirection": "desc"}
                if cursor:
                    params["cursor"] = cursor
                r = c.request("thread/items/list", params, timeout=timeout)
                page = r.get("data") or []
                items.extend(page)
                cursor = r.get("nextCursor")
                if live_only or not cursor or not page:
                    break
        except codexws.RPCError:
            items = None
        try:
            thread = dict(c.request("thread/read", {"threadId": tid, "includeTurns": False}, timeout=timeout)
                          .get("thread") or {})
        except codexws.RPCError:
            thread = {"id": tid}
        turns, by_id = [], {}
        for entry in reversed(items or []):
            tid_ = entry.get("turnId") or "?"
            if tid_ not in by_id:
                by_id[tid_] = {"id": tid_, "items": [], "status": entry.get("turnStatus")}
                turns.append(by_id[tid_])
            by_id[tid_]["items"].append(entry.get("item") or {})
        thread["turns"] = turns
        if items is None:
            thread["historyUnavailable"] = True
        return thread

    def read(self, tid):
        """-> (cache key, version, rows, image paths seen in the thread)"""
        t = self.threads.get(tid) or {}
        key = (t.get("updatedAt"), json.dumps(t.get("status")), self.events)
        cached = self.read_cache.get(tid)
        if cached and cached[0] == key:
            return cached
        rows, images = rows_from_thread(self.thread_with_turns(tid))
        version = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
        self.read_cache[tid] = (key, version, rows, images)
        return self.read_cache[tid]

    def send(self, tid, text, image_paths=()):
        c = self.conn()
        st = self.status(tid).get("type")
        if st == "active":
            raise ValueError("Codex is working on a turn: wait for it to finish, or stop the turn")
        self.released.discard(tid)               # writing to it wakes it again
        if tid not in self.subscribed:
            c.request("thread/resume", resume_params(c, tid, self.threads.get(tid)), timeout=30)
            self.subscribed.add(tid)
        inp = []
        if text.strip():
            inp.append({"type": "text", "text": text})
        inp += [{"type": "localImage", "path": p} for p in image_paths]
        params, pending = self._turn_params(tid, inp)
        r = c.request("turn/start", params, timeout=30)
        self._turn_started(tid, pending)
        self.list_due = 0
        return {"submitted": True, "delivered": True, "turn": (r.get("turn") or {}).get("id")}

    def set_archived(self, tid, on=True):
        """Codex's own archive: archiving unloads the thread from the daemon (resumable after unarchive)"""
        with self.subscription_lock:
            if on and self.status(tid).get("type") == "active":
                raise ValueError("Codex is working on a turn: stop the turn first, or archive it once it is idle")
            self.conn().request("thread/archive" if on else "thread/unarchive", {"threadId": tid}, timeout=30)
            with self.lock:
                self.subscribed.discard(tid)
                if on:
                    self.released.add(tid)
                else:
                    self.released.discard(tid)
                self._mark_archived(tid, on)
                self.list_due = 0

    def close(self, tid):
        """Close an idle thread without archiving it. The daemon keeps a thread loaded even with no client
        subscribed; only archiving unloads it. So archive (unload) and immediately unarchive: the thread stays
        listed and resumable, notLoaded, and the next message loads it again. -> True when unloaded."""
        with self.subscription_lock:
            if self.status(tid).get("type") == "active":
                raise ValueError("Codex is working on a turn: stop the turn first, or close it once it is idle")
            c = self.conn()
            c.request("thread/archive", {"threadId": tid}, timeout=30)
            c.request("thread/unarchive", {"threadId": tid}, timeout=30)
            with self.lock:
                self.subscribed.discard(tid)
                self.released.add(tid)
                self.list_due = 0
            try:
                return tid not in self._loaded_ids(c)
            except Exception:
                return False

    def reopen(self, tid):
        """Load a closed thread again without starting a turn (the undo of close)."""
        with self.subscription_lock:
            c = self.conn()
            c.request("thread/resume", resume_params(c, tid, self.threads.get(tid)), timeout=30)
            with self.lock:
                if self.client is c:
                    self.subscribed.add(tid)
                self.released.discard(tid)
                self.list_due = 0

    def release(self, tid):
        """Let go of an idle thread: sess unsubscribes and stops re-subscribing, so the daemon unloads it
        once nothing else holds it. -> True when it is no longer loaded."""
        if self.status(tid).get("type") == "active":
            raise ValueError("Codex is working on a turn: stop the turn first, or archive it once it is idle")
        c = self.conn()
        self.released.add(tid)
        try:
            c.request("thread/unsubscribe", {"threadId": tid}, timeout=15)
        except Exception:
            pass
        self.subscribed.discard(tid)
        self.list_due = 0
        try:
            loaded = self._loaded_ids(c)
        except Exception:
            return False
        return tid not in loaded

    def steer(self, tid, text, image_paths=()):
        """Add input to the running turn (Codex turn/steer): the "Send now" path while Codex works."""
        c = self.conn()
        live = [t for t in self.thread_with_turns(tid, max_turns=5, live_only=True).get("turns") or []
                if t.get("status") == "inProgress"]
        inp = ([{"type": "text", "text": text}] if text.strip() else []) + \
              [{"type": "localImage", "path": p} for p in image_paths]
        if not live:
            return self.send(tid, text, image_paths)
        c.request("turn/steer", {"threadId": tid, "expectedTurnId": live[-1]["id"], "input": inp}, timeout=30)
        self.list_due = 0
        return {"submitted": True, "delivered": True, "steered": True}

    def interrupt(self, tid):
        c = self.conn()
        turns = self.thread_with_turns(tid, max_turns=5, live_only=True).get("turns") or []
        live = [t for t in turns if t.get("status") == "inProgress"]
        if not live:
            raise ValueError("no turn is running")
        c.request("turn/interrupt", {"threadId": tid, "turnId": live[-1]["id"]})
        return {"sent": "interrupt"}

    def start(self, cwd, prompt="", model=None, approval="on-request", sandbox="workspace-write", name=None,
              daybreak=False):
        c = self.conn()
        info = self._model(model) if model else next((m for m in self.models() if m["isDefault"]), None)
        if model and not info:
            raise ValueError("choose a model from the current Codex model list")
        if daybreak and (not info or info["daybreakAvailability"] != "available"):
            raise ValueError("Daybreak is unavailable for the selected Codex model")
        params = {"cwd": cwd, "approvalPolicy": approval, "sandbox": sandbox, "serviceName": "sess",
                  **card_instructions(c, cwd)}
        if model:
            params["model"] = model
        params["daybreakEnabled"] = bool(daybreak)
        th = c.request("thread/start", params, timeout=60)["thread"]
        tid = th["id"]
        try:
            marker = card_marker(tid)
            os.makedirs(os.path.dirname(marker), exist_ok=True)
            actions.atomic_json(marker, True)
        except (OSError, ValueError) as error:
            print(f"Could not remember Codex card instructions: {error}", file=sys.stderr)
        with self.lock:
            if self.client is c:
                self.subscribed.add(tid)
            self.threads[tid] = th
            self.list_due = 0
        self.on_change()
        if name:
            try:
                c.request("thread/name/set", {"threadId": tid, "name": name}, timeout=5)
            except Exception:
                pass
        first_turn = {"status": "not_requested"}
        if prompt.strip():
            try:
                turn_params, pending = self._turn_params(tid, [{"type": "text", "text": prompt}])
                r = c.request("turn/start", turn_params, timeout=30)
                self._turn_started(tid, pending)
                turn = r.get("turn") if isinstance(r, dict) else None
                if not isinstance(turn, dict) or not turn.get("id"):
                    raise RuntimeError("Codex did not return a turn ID")
                first_turn = {"status": "started", "id": turn["id"]}
            except codexws.RPCError as e:
                first_turn = {"status": "rejected", "error": str(e)}
            except (OSError, RuntimeError) as e:
                first_turn = {"status": "unknown", "error": str(e)}
        return {"id": tid, "first_turn": first_turn}


def rows_from_thread(th):
    rows, images = [], set()
    pos = 0
    if th.get("historyUnavailable"):
        rows.append({"pos": -1, "k": "notify", "status": "",
                     "summary": "Codex isn't giving out this thread's history right now (it may be open in a Codex window). New messages still work."})
    for turn in th.get("turns") or []:
        ts = turn.get("startedAt")
        tsiso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if isinstance(ts, (int, float)) else None
        for it in turn.get("items") or []:
            pos += 1
            base = {"pos": pos, "ts": tsiso}
            t = it.get("type")
            if t == "userMessage":
                text, imgs = [], []
                for c in it.get("content") or []:
                    if c.get("type") == "text":
                        text.append(c.get("text", ""))
                    elif c.get("type") in ("localImage", "image") and c.get("path"):
                        images.add(c["path"])
                        imgs.append({"path": c["path"]})
                rows.append({**base, "k": "prompt", "text": _cut("\n".join(text), MAX_TEXT), "images": imgs,
                             "source": "codex"})
            elif t == "agentMessage" and (it.get("text") or "").strip():
                rows.append({**base, "k": "text", "text": _cut(it["text"], MAX_TEXT)})
                if parts := ask_blocks.parts(it["text"]):
                    rows[-1]["parts"] = parts
            elif t == "reasoning":
                summ = "\n".join(s if isinstance(s, str) else s.get("text", "") for s in it.get("summary") or [])
                if summ.strip():
                    rows.append({**base, "k": "thinking", "text": _cut(summ, MAX_TEXT)})
            elif t == "plan" and (it.get("text") or "").strip():
                rows.append({**base, "k": "text", "text": "**Plan**\n\n" + _cut(it["text"], MAX_TEXT)})
            elif t == "commandExecution":
                cmd = it.get("command") or ""
                rows.append({**base, "k": "tool", "id": it.get("id"), "name": "shell",
                             "summary": " ".join(cmd.split())[:160], "input": _cut(cmd, 3000)})
                rows.append({**base, "k": "result", "id": it.get("id"), "error": bool(it.get("exitCode")),
                             "text": _cut(it.get("aggregatedOutput") or "", MAX_OUT) +
                             (f"\n[exit {it.get('exitCode')}]" if it.get("exitCode") not in (None, 0) else ""),
                             "images": 0})
            elif t == "fileChange":
                ch = it.get("changes") or []
                files = [c.get("path", "?") for c in ch]
                diff = "\n\n".join(f"{c.get('path')}\n{c.get('diff') or c.get('unified_diff') or ''}" for c in ch)
                rows.append({**base, "k": "tool", "id": it.get("id"), "name": "edit",
                             "summary": ", ".join(os.path.basename(f) for f in files)[:160], "input": _cut(diff, 3000)})
                rows.append({**base, "k": "result", "id": it.get("id"), "error": it.get("status") == "failed",
                             "text": it.get("status") or "", "images": 0})
            elif t in ("mcpToolCall", "dynamicToolCall"):
                name = it.get("tool") or it.get("name") or t
                args = it.get("arguments")
                rows.append({**base, "k": "tool", "id": it.get("id"), "name": str(name),
                             "summary": _cut(json.dumps(args, ensure_ascii=False) if args else "", 160),
                             "input": _cut(json.dumps(args, ensure_ascii=False, indent=1), 3000)})
                rows.append({**base, "k": "result", "id": it.get("id"), "error": bool(it.get("error")),
                             "text": _cut(json.dumps(it.get("result") or it.get("contentItems") or it.get("error") or "",
                                                     ensure_ascii=False), MAX_OUT), "images": 0})
            elif t == "webSearch":
                rows.append({**base, "k": "tool", "id": it.get("id"), "name": "web search",
                             "summary": str(it.get("query") or "")[:160], "input": str(it.get("query") or "")})
            elif t == "collabAgentToolCall" or t == "subAgentActivity":
                rows.append({**base, "k": "notify", "summary": f"sub-agent: {it.get('tool') or it.get('kind') or ''} "
                             f"{(it.get('prompt') or '')[:120]}", "status": it.get("status") or ""})
            elif t == "contextCompaction":
                rows.append({**base, "k": "compact", "text": ""})
            elif t == "imageView" and it.get("path"):
                images.add(it["path"])
                rows.append({**base, "k": "notify", "summary": f"viewed image {os.path.basename(it['path'])}", "status": ""})
        if turn.get("status") == "interrupted":
            pos += 1
            rows.append({"pos": pos, "ts": None, "k": "notify", "summary": "interrupted", "status": ""})
        if turn.get("error"):
            pos += 1
            rows.append({"pos": pos, "ts": None, "k": "error", "text": str(turn["error"])[:2000]})
    return rows, images
