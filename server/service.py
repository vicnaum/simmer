#!/usr/bin/env python3
"""The one background service of the packaged Simmer.app: the web server, the usage collector and keep-warm.

launchd starts Contents/MacOS/simmer-agent, which runs this with the Python inside the app. A checkout uses
separate LaunchAgents instead (server.py --install) and never runs this."""
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
RESOURCES = os.path.dirname(HERE)
HOME = os.path.expanduser("~")
CLAUDE_HOME = os.path.expanduser(os.environ.get("SESS_CLAUDE_HOME", "~/.claude"))
SESS_DIR = os.path.expanduser(os.environ.get("SESS_DIR") or os.path.join(CLAUDE_HOME, "sess"))
PORT = os.environ.get("SESS_PORT", "8787")
SYSTEM_PATH = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
PASS_EVERY = 300
PASS_LIMIT = 240
stopping = threading.Event()
running = set()


def log(text):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] service: {text}", flush=True)


def login_path():
    """launchd gives a bare PATH. Ask the user's shell, where claude and codex were installed, for the real one."""
    shell = os.environ.get("SHELL") or "/bin/zsh"
    try:
        out = subprocess.run([shell, "-lic", 'printf "\\nSESS_PATH=%s\\n" "$PATH"'], capture_output=True, text=True,
                             timeout=15, stdin=subprocess.DEVNULL, start_new_session=True).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    lines = [line[len("SESS_PATH="):] for line in out.splitlines() if line.startswith("SESS_PATH=")]
    return [p for p in lines[-1].split(":") if os.path.isabs(p)] if lines else []


def tool_path(shell_path):
    usual = [os.path.join(HOME, ".local/bin"), os.path.join(HOME, ".claude/local"), "/opt/homebrew/bin", "/usr/local/bin"]
    # The user's own agent-chat wins over the one in the app.
    return ":".join(dict.fromkeys(shell_path + usual + SYSTEM_PATH + [os.path.join(RESOURCES, "bin")]))


def environment():
    env = dict(os.environ)
    env.update(PATH=tool_path(login_path()), SESS_DIR=SESS_DIR, SESS_PRIMARY_PORT=PORT,
               PYTHONPATH=os.path.join(RESOURCES, "site"),
               PYTHONDONTWRITEBYTECODE="1",      # files written into the app would break its signature
               SESS_SKILLS_SCRIPTS=os.path.join(RESOURCES, "skills", "sess", "scripts"))
    env.setdefault("LANG", "en_US.UTF-8")
    return env


def other_install():
    """A checkout's own LaunchAgent for the same job: two keep-warm passes or two servers would collide."""
    found = set()
    for label in ("com.sess.web", "com.sess.usage", "com.agent-chat.keepalive"):
        try:
            with open(os.path.join(HOME, "Library/LaunchAgents", label + ".plist"), "rb") as f:
                if plistlib.load(f).get("Label") == label:
                    found.add(label)
        except (OSError, ValueError, plistlib.InvalidFileException):
            pass
    return found


def start_codex(env):
    """Codex sessions live in Codex's own background process. `start` does nothing when it already runs."""
    if not shutil.which("codex", path=env["PATH"]) or not os.path.isdir(os.path.join(HOME, ".codex")):
        return
    try:
        r = subprocess.run(["codex", "app-server", "daemon", "start"], env=env, capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL, start_new_session=True)
        if r.returncode:
            log("Codex's background process didn't start: " + (r.stderr or r.stdout).strip()[-300:])
    except (OSError, subprocess.SubprocessError) as error:
        log(f"Codex's background process didn't start: {error}")


def retire_old_app():
    """Simmer was called Sess in its first test version. Two services can't share one address."""
    target = f"gui/{os.getuid()}/com.sess.service"
    if subprocess.run(["launchctl", "print", target], capture_output=True).returncode == 0:
        subprocess.run(["launchctl", "bootout", target], capture_output=True)
        log("stopped the service of the old Sess app; Sess.app can be deleted")


def start(args, env, **options):
    child = subprocess.Popen([sys.executable, *args], env=env, cwd=HERE, stdin=subprocess.DEVNULL,
                             start_new_session=True, **options)
    running.add(child)
    return child


def keep_web(env):
    """Run the server, and start it again when it ends. Wait longer after each quick failure."""
    wait = 1
    while not stopping.is_set():
        began = time.time()
        child = start(["server.py", "--port", PORT], env)
        code = child.wait()
        running.discard(child)
        if stopping.is_set():
            return
        wait = 1 if time.time() - began > 60 else min(wait * 2, 60)
        log(f"the server ended ({code}), starting it again in {wait} s")
        stopping.wait(wait)


def one_pass(args, env):
    child = start(args, env)
    try:
        code = child.wait(timeout=PASS_LIMIT)
        if code and not stopping.is_set():
            log(f"{args[0]} ended with {code}")
    except subprocess.TimeoutExpired:
        log(f"{args[0]} took longer than {PASS_LIMIT} s and was stopped")
        stop(child)
    finally:
        running.discard(child)


def keep_passes(args, env):
    while not stopping.is_set():
        one_pass(args, env)
        stopping.wait(PASS_EVERY)


def stop(child, sig=signal.SIGTERM):
    try:
        os.killpg(child.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def main():
    os.makedirs(os.path.join(SESS_DIR, "usage"), exist_ok=True)
    out = os.open(os.path.join(SESS_DIR, "server.log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.dup2(out, 1)
    os.dup2(out, 2)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: stopping.set())
    others = set() if os.environ.get("SESS_TRIAL") else other_install()
    if "com.sess.web" in others:
        log("sess already runs from a checkout (com.sess.web), so the app's service has nothing to do")
        return
    if not os.environ.get("SESS_TRIAL"):
        retire_old_app()
    env = environment()
    if not shutil.which("claude", path=env["PATH"]):
        log("claude was not found on " + env["PATH"])
    jobs = [(keep_web, (env,))]
    if "com.sess.usage" not in others:
        jobs.append((keep_passes, (["usage-report", "--collect-only"], env)))
    if "com.agent-chat.keepalive" not in others and not os.environ.get("SESS_TRIAL"):
        jobs.append((keep_passes, (["keep_warm.py"], env)))
    log(f"started on port {PORT}")
    start_codex(env)
    for job, args in jobs:
        threading.Thread(target=job, args=args, daemon=True).start()
    while not stopping.wait(3600):
        pass
    for child in list(running):
        stop(child)
    end = time.time() + 5
    while time.time() < end and any(child.poll() is None for child in list(running)):
        time.sleep(0.1)
    for child in list(running):
        if child.poll() is None:
            stop(child, signal.SIGKILL)


if __name__ == "__main__":
    main()
