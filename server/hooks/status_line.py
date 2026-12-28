"""Claude Code status line for sessions started by sess.

Saves what Simmer shows (context, model, plan limits), then prints the user's own status line, if they have one.
Sessions of a further Claude account run it with its letter ("b"): their snapshots are marked as that account's, and
the user's own status line comes from that account's Claude folder."""
import json
import os
import re
import subprocess
import sys
import time

CLAUDE_HOME = os.path.expanduser(os.environ.get("SESS_CLAUDE_HOME", "~/.claude"))
SESS_DIR = os.path.expanduser(os.environ.get("SESS_DIR") or os.path.join(CLAUDE_HOME, "sess"))


ACCOUNT = sys.argv[1] if len(sys.argv) == 2 and re.fullmatch("[b-z]", sys.argv[1]) else None


def save(data):
    sid = data.get("session_id")
    if not isinstance(sid, str) or not re.fullmatch(r"[0-9a-fA-F-]{36}", sid):
        return
    part = lambda key: data.get(key) or {}
    folder = os.path.join(SESS_DIR, "status")
    os.makedirs(folder, exist_ok=True)
    temp = os.path.join(folder, f".{sid}.{os.getpid()}.tmp")
    with open(temp, "w") as f:
        json.dump({"sid": sid, "model": part("model").get("display_name"), "model_id": part("model").get("id"),
                   "effort": part("effort").get("level"), "used": part("context_window").get("total_input_tokens"),
                   "size": part("context_window").get("context_window_size"),
                   "rate_limits": data.get("rate_limits"), "ts": time.time(),
                   **({"account": ACCOUNT} if ACCOUNT else {})}, f)
    os.replace(temp, os.path.join(folder, (f"{ACCOUNT}-" if ACCOUNT else "") + sid + ".json"))


def own_command(data):
    """The status line Claude Code would have used: project settings win over the user's."""
    project = (data.get("workspace") or {}).get("project_dir") or data.get("cwd")
    files = [os.path.join(project, ".claude", name) for name in ("settings.local.json", "settings.json")] if project else []
    home = os.environ.get("CLAUDE_CONFIG_DIR") if ACCOUNT else None
    for path in files + [os.path.join(home or CLAUDE_HOME, "settings.json")]:
        try:
            with open(path) as f:
                line = json.load(f).get("statusLine")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(line, dict) and line.get("type") == "command" and line.get("command"):
            return line["command"]
    return None


def main():
    raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except ValueError:
        return
    try:
        save(data)
    except OSError:
        pass
    command = own_command(data)
    if command and os.path.basename(__file__) not in command:
        subprocess.run(command, shell=True, input=raw, text=True, timeout=10)


if __name__ == "__main__":
    main()
