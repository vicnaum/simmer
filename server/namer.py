#!/usr/bin/env python3
"""namer: give vague session titles (and bare project folders) better names, with a cheap model.

  python3 namer.py [--days 30] [--dry-run] [--projects-only | --sessions-only]

Reads the sessions sess shows (GET /api/sessions), asks Claude Haiku in a few batched calls
(`claude -p`, no tools, no session saved, no user settings/hooks) which titles are vague and what to call
them, and stores the answers in ~/.claude/sess/state.json as name_by="haiku". Names the user set himself
are never touched; transcripts are never modified.
"""
from collections import defaultdict
import json
import os
import subprocess
import sys
import urllib.request

import claude_profiles
import skills_api

MODEL = "claude-haiku-5-5"
BATCH = 35

SESSION_SYSTEM = """You rename vague chat-session titles in a sidebar. For each session you get its current
title, its project folder, its first user message and its last user message.
Return null (keep the title) unless the title is clearly vague: a raw id or hash, an instruction copied from
the first message ("Please read HANDOFF.md", "You are a fresh agent, register..."), a tool label
("Session stripper fork of 1a2b3c4d", "(Stripped)", "Session fork with running subagents"), or a phrase that
says nothing about the subject. A short but meaningful name ("Perfect Eggs", "Tax return", "Garden plan 3a")
is NOT vague: keep it.
A new title is 2 to 6 words naming the SUBJECT of the whole session, in sentence case. The first message says
what the session is for; the last message is only where it is now, so weigh the first much more. Never
use the words session, fork, chat, thread, test, work, stripped, misc; never include ids or hashes; never
just repeat the project name. Keep numbering a series already uses (e.g. "3a"). If the messages don't show
the subject clearly, return null. Use the language the user writes in."""

PROJECT_SYSTEM = """You give every project folder a human name for a sidebar, shown next to its folder name.
For each folder you get its path relative to ~/github, the start of its README/CLAUDE.md if any, and some of
its session titles. Return a name of 2 to 4 words that says what the project IS (its product or purpose), in
title case or the product's own casing, e.g. a folder "eggs" whose sessions are about an egg-boiling device
might be "Perfect Eggs Device". Base it on the README first, then on what most sessions share; a folder with
many unrelated sessions gets a broad name. Don't repeat the folder name alone unless it already is the best
human name. Scratch or temp folders get a short name for what was tested there. Never invent facts."""


def folder_context(cwd):
    for f in ("README.md", "CLAUDE.md", "AGENTS.md", "readme.md"):
        p = os.path.join(cwd, f)
        try:
            with open(p, errors="replace") as fh:
                return " ".join(fh.read(1200).split())[:500]
        except OSError:
            continue
    return ""

VAGUE = __import__("re").compile(r"(stripp|session[- ]?stripper|\bfork\b|^you are a |please read|handoff|"
                                 r"^[0-9a-f]{8}$|^[0-9a-f-]{20,}$|^\d{6,}$|register (and|on) )", __import__("re").I)


def eligible(s):
    """only titles nobody chose: AI titles, ids, previews, or user-looking titles that are clearly machine-made"""
    t = s.get("orig_title") or s["title"]
    return s.get("title_source") != "user" or bool(VAGUE.search(t))


def haiku(system, payload, schema, *, account="a"):
    cmd = ["claude", "-p", "--model", MODEL, "--tools", "", "--no-session-persistence", "--setting-sources", "",
           "--system-prompt", system, "--output-format", "json", "--json-schema", json.dumps(schema)]
    r = subprocess.run(cmd, input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True,
                       timeout=300, cwd=os.path.expanduser("~"), env=claude_profiles.get(account).env())
    if r.returncode:
        raise RuntimeError(f"claude -p failed: {(r.stderr or r.stdout)[-400:]}")
    out = json.loads(r.stdout)
    res = out.get("structured_output") or out.get("result")
    if isinstance(res, str):
        res = json.loads(res[res.find("{"):res.rfind("}") + 1])
    return res, out.get("total_cost_usd")


def clean_name(value, limit=80):
    return value.strip()[:limit].rstrip() if isinstance(value, str) else ""


def main():
    args = sys.argv[1:]
    days = float(args[args.index("--days") + 1]) if "--days" in args else 30
    dry = "--dry-run" in args
    data = json.load(urllib.request.urlopen(f"http://127.0.0.1:8787/api/sessions?days={days}", timeout=120))
    store = skills_api.require().STORE
    state = store.view().data
    sessions, projects = state["branches"], state["projects"]
    cost = 0.0
    if "--projects-only" not in args:
        items = defaultdict(list)
        for p in data["projects"]:
            for s in p["sessions"]:
                alias = sessions.get(s["key"]) or {}
                if not eligible(s) or (clean_name(alias.get("name")) and alias.get("name_by")):
                    continue
                items[s.get("account") or "a"].append({"id": s["key"], "title": s.get("orig_title") or s["title"], "project": p["folder"],
                              "role": s.get("role") or "", "agent": s.get("agent") or "",
                              "first": (s.get("first_prompt") or "")[:300], "last": (s.get("last_prompt") or "")[:200]})
        schema = {"type": "object", "properties": {"names": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "name": {"type": ["string", "null"]}}, "required": ["id", "name"]}}},
            "required": ["names"]}
        renamed = 0
        for account, account_items in items.items():
            for i in range(0, len(account_items), BATCH):
                batch = account_items[i:i + BATCH]
                res, c = haiku(SESSION_SYSTEM, {"sessions": batch}, schema, account=account)
                cost += c or 0
                titles = {b["id"]: b["title"] for b in batch}
                updates = {}
                for n in res.get("names", []):
                    name = clean_name(n.get("name"))
                    if n.get("id") in titles and name and name != titles[n["id"]]:
                        renamed += 1
                        print(f"  {titles[n['id']][:50]!r:54} -> {name}")
                        updates[n["id"]] = name
                if not dry and updates:
                    store.rename(updates, "haiku", expected=sessions)
        print(f"sessions: {sum(map(len, items.values()))} checked, {renamed} renamed")
    if "--sessions-only" not in args:
        redo = "--projects-all" in args       # re-name every project not named by the user
        named = {ident for ident, alias in projects.items()
                 if clean_name(alias.get("name"), 60) and (alias.get("name_by") != "haiku" or not redo)}
        items = [{"id": p["cwd"], "folder": p["folder"], "readme": folder_context(p["cwd"]),
                  "titles": [s["title"] for s in p["sessions"] if (s.get("account") or "a") == "a"][:12]}
                 for p in data["projects"]
                 if p["cwd"] not in named and any((s.get("account") or "a") == "a" for s in p["sessions"])]
        schema = {"type": "object", "properties": {"names": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "name": {"type": ["string", "null"]}}, "required": ["id", "name"]}}},
            "required": ["names"]}
        for i in range(0, len(items), 20):
            batch = items[i:i + 20]
            res, c = haiku(PROJECT_SYSTEM, {"folders": batch}, schema)
            cost += c or 0
            folders = {b["id"]: b["folder"] for b in batch}
            updates = {}
            for n in res.get("names", []):
                name = clean_name(n.get("name"), 60)
                if n.get("id") in folders and name:
                    print(f"  project {folders[n['id']][-34:]!r:36} -> {name}")
                    updates[n["id"]] = name
            if not dry and updates:
                store.rename(updates, "haiku", project=True, expected=projects)
    print(f"cost ≈ ${cost:.3f}{' (dry run: nothing saved)' if dry else ''}")


if __name__ == "__main__":
    main()
