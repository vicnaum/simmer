"""Keep what sess learned from unchanged transcripts across restarts. Reading hundreds of them again takes many seconds.

Each entry carries the transcript's modification time and size, so a changed file is always read again. The file
holds first prompts and titles: only the user may read it."""
import hashlib
import inspect
import json
import os
import sys

import actions

PATH = os.path.join(actions.SESS, "transcript-facts.json")


def code_version(*functions, files=()):
    """Facts made by other code are worthless: the version changes when the code that makes them does."""
    digest = hashlib.sha256()
    for function in functions:
        digest.update(inspect.getsource(function).encode())
    for path in files:
        try:
            with open(path, "rb") as f:
                digest.update(f.read())
        except OSError:
            pass
    return digest.hexdigest()


def load(version, heads, scans, path=None):
    try:
        with open(path or PATH) as f:
            saved = json.load(f)
        if saved["version"] != version:
            return 0
        for name, mtime, size, facts in saved["heads"]:
            heads.setdefault(name, (mtime, size, facts))
        for name, started, mtime, size, at, facts in saved["scans"]:
            scans.setdefault((name, started), (mtime, size, at, facts))
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    return len(heads) + len(scans)


def save(version, heads, scans, path=None):
    """Only transcripts that still exist, and for each the facts of its latest process."""
    path = path or PATH
    latest = {}
    for (name, started), entry in list(scans.items()):
        if name not in latest or entry[2] > latest[name][1][2]:
            latest[name] = started, entry
    data = {"version": version,
            "heads": [[name, *entry] for name, entry in list(heads.items()) if os.path.exists(name)],
            "scans": [[name, started, *entry] for name, (started, entry) in latest.items() if os.path.exists(name)]}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        actions.atomic_json(path, data, mode=0o600)
    except (OSError, TypeError, ValueError) as error:
        print(f"sess: transcript facts not saved: {error}", file=sys.stderr, flush=True)
