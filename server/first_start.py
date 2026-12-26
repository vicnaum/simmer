"""The setup page: is Claude Code or Codex there and logged in, and what may sess add for sessions it starts.

Helpers are the agent-chat command and three skills. They let a session start workers that sess shows under it.
They are links into the app. Anything the user already has under the same name stays as it is."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import shutil
import subprocess

import actions
import defaults

HERE = os.path.dirname(os.path.abspath(__file__))
RESOURCES = os.path.dirname(HERE)
HOME = os.path.expanduser("~")
SKILLS = ("sess", "agent-chat", "session-stripper")


def run(*args, timeout=20):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return r


def claude():
    path = shutil.which("claude")
    if not path:
        return {"found": False}
    version, auth = run("claude", "--version"), run("claude", "auth", "status")
    try:
        login = json.loads(auth.stdout) if auth else {}
    except ValueError:
        login = {}
    return {"found": True, "version": version.stdout.split(" ")[0].strip() if version else "",
            "logged_in": bool(login.get("loggedIn"))}


def codex():
    if not shutil.which("codex"):
        return {"found": False}
    version, login = run("codex", "--version"), run("codex", "login", "status")
    return {"found": True, "version": version.stdout.split(" ")[-1].strip() if version else "",
            "logged_in": bool(login and login.returncode == 0)}


def links(resources=None, home=None, codex_found=None):
    """link -> what it should point to inside the app"""
    resources, home = resources or RESOURCES, home or HOME
    tool = os.path.join(resources, "bin", "agent-chat")
    wanted = {os.path.join(home, ".claude", "agent-chat", "agent-chat"): tool,
              os.path.join(home, ".local", "bin", "agent-chat"): tool}
    folders = [os.path.join(home, ".claude", "skills")]
    if shutil.which("codex") if codex_found is None else codex_found:
        folders.append(os.path.join(home, ".codex", "skills"))
    for folder in folders:
        for name in SKILLS:
            wanted[os.path.join(folder, name)] = os.path.join(resources, "skills", name)
    return wanted


def ours(link):
    """A link into a Sess app, also one that was moved or replaced since."""
    return os.path.islink(link) and "/Contents/Resources/" in os.readlink(link) and ".app/" in os.readlink(link)


def own_command():
    """Does the user have an agent-chat of their own? A new link could take priority over it."""
    found = shutil.which("agent-chat")
    return bool(found) and ".app/Contents/Resources/" not in os.path.realpath(found)


def packaged(resources=None):
    return os.path.isfile(os.path.join(resources or RESOURCES, "bin", "agent-chat"))


def add_helpers(**where):
    if not packaged(where.get("resources")):
        return
    command = os.path.join(where.get("home") or HOME, ".local", "bin", "agent-chat")
    for link, target in links(**where).items():
        if link == command and own_command():
            continue
        if os.path.lexists(link):
            if not ours(link) or os.readlink(link) == target:
                continue
            os.unlink(link)
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(target, link)


def remove_helpers(**where):
    for link in links(**{"codex_found": True, **where}):
        if ours(link):
            os.unlink(link)


def refresh():
    """At every start of the packaged app: follow the app to a new place or version."""
    if packaged() and defaults.load()["helpers"]:
        add_helpers()


def status():
    with ThreadPoolExecutor(2) as pool:
        found = {"claude": pool.submit(claude), "codex": pool.submit(codex)}
        settings = defaults.load()
        return {**{name: job.result() for name, job in found.items()}, "packaged": packaged(),
                **{k: settings[k] for k in ("new_session_permission", "helpers", "keep_warm", "start_codex", "setup_done")}}


def save(body):
    permission, helpers = body.get("new_session_permission"), body.get("helpers")
    if permission not in defaults.PERMISSIONS or not isinstance(helpers, bool):
        raise ValueError("choose a permission setting and whether sessions may start helpers")
    more = {k: body[k] for k in ("keep_warm", "start_codex") if k in body}
    if more.get("keep_warm", "auto") not in defaults.KEEP_WARM or not isinstance(more.get("start_codex", True), bool):
        raise ValueError("choose which sessions to keep warm and whether to start Codex")
    if packaged():
        (add_helpers if helpers else remove_helpers)()
    defaults.save(new_session_permission=permission, helpers=helpers, setup_done=True, **more)
    if packaged():
        actions.write_hooks_settings()
    actions.DIALOGS.bump()
    return {"ok": True}
