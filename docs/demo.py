#!/usr/bin/env python3
"""Show the interface with made-up projects, for screenshots: python3 docs/demo.py [port]. Build ui/ first.
It reads nothing from this Mac and every action is refused."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import time
from urllib.parse import parse_qs, urlparse

DIST = Path(__file__).resolve().parent.parent / "ui/dist"
NOW = time.time()
MIN, HOUR, DAY = 60, 3600, 86400
sessions, projects = {}, {}


def project(folder, name, usd, starred=False):
    cwd = f"/Users/demo/code/{folder}"
    projects[cwd] = dict(cwd=cwd, short=f"~/code/{folder}", folder=folder, name=name, sessions=[], archived=False, scratch=False,
                         starred=starred, api_cost=dict(usd=usd, unpriced_requests=0), last=NOW)
    return cwd


def session(cwd, key, title, prompt, *, status="idle", ago=5 * MIN, ctx=200_000, cli="claude", usd=2.0, warm=0, parent=None, **more):
    running = status != "closed"
    sessions[key] = dict(
        key=key, sid=key, lineage=key, cwd=cwd, original_cwd=cwd, title=title, orig_title=title, cli=cli, kind="bg",
        state="active", running=running, status="idle" if not running else status, role="worker" if parent else "session",
        parent=parent, last_prompt=prompt, last_prompt_at=NOW - ago, last_activity=NOW - ago, last_human_at=NOW - ago,
        started_at=NOW - ago, req_sent=NOW - ago, kept=False, ctx=ctx, window=1_000_000 if cli == "claude" else 400_000,
        model="claude-opus-5-5" if cli == "claude" else "gpt-6.2-sol", model_name="Opus 5.5" if cli == "claude" else "gpt-6.2-sol",
        effort="medium", hold_until=0, warm_until=NOW + warm if warm else 0, holders=int(running), sess_hooks=True, perm="default",
        cost=dict(turn_warm=ctx * .2e-6, turn_cold=ctx * 8e-6, cache_read_per_million=.2), pending=[], in_flight=status == "busy",
        api_cost=dict(usd=usd, unpriced_requests=0, version="1", current=dict(usd=usd / 3, unpriced_requests=0)), outbox=[]) | more
    projects[cwd]["sessions"].append(key)


bread = project("sourdough", "Sourdough Planner", 41.2, True)
session(bread, "lead", "Baking schedule", "Nice! Add a sound for each step, and let a worker test it on old phones",
        status="busy", ago=3 * MIN, ctx=412_000, usd=18.4, warm=57 * MIN, kept=True, stuck_warm=True, agent="bread-lead")
session(bread, "w1", "Step sounds", "Add a sound for each step", status="busy", parent="lead", ago=2 * MIN, ctx=96_000, agent="sounds", usd=1.9)
session(bread, "w2", "Old phone tests", "Test the schedule on small screens", status="busy", parent="lead", ago=MIN, cli="codex",
        ctx=61_000, agent="phone-tests", usd=1.2)
session(bread, "photos", "Crumb photo gallery", "The pictures load too slowly", ago=3 * HOUR, ctx=188_000, warm=21 * MIN, stuck_warm=True,
        usd=4.1)
stars = project("night-sky", "Night Sky", 23.7, True)
session(stars, "needs", "Cloud forecast", "Use the new weather source and compare it with last week", status="waiting", ago=6 * MIN,
        ctx=254_000, usd=6.8, warm=51 * MIN, kept=True)
session(stars, "tele", "Telescope alignment", "Explain the drift and fix it", ago=26 * MIN, cli="codex", ctx=143_000, usd=5.5)
bike = project("bike-shop", "Bike Shop Website", 9.3)
session(bike, "book", "Repair booking", "Customers should be able to pick a time", ago=47 * MIN, ctx=167_000, warm=13 * MIN, usd=3.3)
for n, title in enumerate(("Opening hours", "Spring sale banner", "Contact form")):
    session(bike, f"b{n}", title, "", status="closed", ago=(n + 1) * 9 * HOUR, ctx=70_000)
plant = project("plant-monitor", "Plant Monitor", 4.6)
for n, title in enumerate(("Soil sensor", "Watering alerts")):
    session(plant, f"p{n}", title, "", status="closed", ago=(n + 1) * DAY, ctx=90_000)

for p in projects.values():
    p["last"] = max(sessions[key]["last_activity"] for key in p["sessions"])

dialog = dict(id="d1", sid="needs", tool="Bash", mode="default", input=dict(
    command="python3 compare_forecasts.py --days 7", description="Compare both forecasts for the last week"))
snapshot = dict(
    sessions=sessions, projects=projects, order=list(projects), dialogs=[dialog], warnings=[], codex=True, codex_models=[],
    usage=dict(claude=dict(week=38, resets=NOW + 4.4 * DAY), codex=dict(week=22, resets=NOW + 5 * DAY, reset_credits=0)),
    usage_period=True, plan_value=None, new_session_permission="default", setup_done=True,
    totals=dict(sessions=len(sessions), running=7), days=3650, now=NOW)

answer = """The timers are in. Each step now starts the next one, so you can leave the kitchen and come back when it calls you.

**What changed**
- **Rising** counts down, and adjusts to the room temperature you enter.
- **Baking** has two parts: 20 minutes with the lid, 25 without.
- If you close the page, the timers keep running.

| Step | Time | Reminder |
|---|---|---|
| First rise | 4 h | every 30 min: fold |
| Shaping | 15 min | at the end |
| Baking | 45 min | after 20 min: lid off |"""


def row(pos, k, text="", ago=0, **more):
    return dict(pos=pos, k=k, ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - ago)), text=text, **more)


rows = [
    row(1, "prompt", "The plan is good, but I always forget the next step. Can it remind me?", 14 * MIN, images=[], source="typed"),
    row(2, "text", "Yes. The schedule already knows how long each step takes, so I can turn every step into a timer.", 13 * MIN),
    row(3, "tool", id="t1", name="Read", summary="schedule.ts", input="{}", ago=13 * MIN),
    row(4, "result", "", 13 * MIN, id="t1", images=0, image_refs=[], error=False),
    row(5, "tool", id="t2", name="Bash", summary="npm test", input="{}", ago=12 * MIN),
    row(6, "result", "", 12 * MIN, id="t2", images=0, image_refs=[], error=False),
    row(7, "text", answer, 8 * MIN),
    row(8, "prompt", "Nice! Add a sound for each step, and let a worker test it on old phones", 3 * MIN, images=[], source="typed"),
    row(9, "text", "Two workers are on it: `sounds` adds the sounds, and `phone-tests` checks the page on small screens. I'm adding a volume setting while they work.", 2 * MIN),
]


class Demo(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def reply(self, data, media="application/json", code=200):
        data = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        sid = parse_qs(url.query).get("sid", [""])[0]
        if url.path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            events = [("hello", dict(v=1, rev=1, boot="demo")), ("snapshot", snapshot)]
            if sid:
                events += [("conv", dict(sid=sid, rows=rows if sid == "lead" else [], start=0, end=9)),
                           ("activity", dict(sid=sid, status=sessions.get(sid, {}).get("status"), agents=[], tasks=[], workflows=[]))]
            for name, data in events:
                self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()
            time.sleep(600)
        elif url.path.startswith("/api/"):
            self.reply({})
        else:
            name = url.path.removeprefix("/next/") if "/assets/" in url.path else "index.html"
            path = (DIST / name.lstrip("/")).resolve()
            if DIST not in path.parents or not path.is_file():
                return self.reply({"error": "not found"}, code=404)
            media = {".js": "text/javascript", ".css": "text/css"}.get(path.suffix, "text/html")
            self.reply(path.read_bytes().replace(b"__SESS_SETUP__", b"done"), media)

    def do_POST(self):
        self.reply({"error": "This is a demo."}, code=400)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8799
    print(f"http://127.0.0.1:{port}/#lead")
    ThreadingHTTPServer(("127.0.0.1", port), Demo).serve_forever()
