"""Run Simmer from a checkout: the same background jobs as the app's service, as this user's own LaunchAgents.

    .venv/bin/python server/server.py --install [--launcher /path/to/program]

web is the server, usage collects usage, keep-warm keeps sessions warm, codex starts Codex's background process at
login. The Simmer app sees these agents and doesn't start its own service. macOS ties permissions (Local Network,
Files and Folders, Automation) to the program that launchd starts: --launcher names one that already has them. It
gets the real command as its arguments.

service.py imports this before the app's Python packages can be found: keep other modules out of the top."""
import os
import plistlib
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
AGENTS = os.path.join(HOME, "Library", "LaunchAgents")
PREFIX = "com.simmer.checkout."
APP_SERVICE = "com.vicnaum.simmer.service"
# Labels of older installs. An agent under one of them does the same job.
OLD = {"web": "com.sess.web", "usage": "com.sess.usage", "keep-warm": "com.agent-chat.keepalive", "codex": "com.sess.codexd"}
EVERY = 300


def plist(job, folder=None):
    return os.path.join(folder or AGENTS, PREFIX + job + ".plist")


def installed(folder=None):
    """The jobs this user already has as LaunchAgents of a checkout, under their present or their old name."""
    found = set()
    for job, old in OLD.items():
        for path in (plist(job, folder), os.path.join(folder or AGENTS, old + ".plist")):
            try:
                with open(path, "rb") as f:
                    if plistlib.load(f).get("Label") == os.path.basename(path)[:-len(".plist")]:
                        found.add(job)
            except (OSError, ValueError, AttributeError, plistlib.InvalidFileException):
                pass
    return found


def port(folder=None):
    for path in (plist("web", folder), os.path.join(folder or AGENTS, OLD["web"] + ".plist")):
        try:
            with open(path, "rb") as f:
                args = plistlib.load(f)["ProgramArguments"]
            return int(args[args.index("--port") + 1])
        except (OSError, KeyError, TypeError, IndexError, ValueError, plistlib.InvalidFileException):
            pass
    return None


def search_path():
    found = [os.path.dirname(p) for p in map(shutil.which, ("claude", "codex", "sess", "agent-chat", "python3")) if p]
    return ":".join(dict.fromkeys(found + ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]))


def bundle_id(launcher):
    """System Settings then lists the agents under the launcher's app."""
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(launcher)), "Info.plist"), "rb") as f:
            return plistlib.load(f).get("CFBundleIdentifier")
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None


def jobs(web_port, launcher=None):
    """job -> its LaunchAgent"""
    import actions
    import defaults
    import skills_api
    env = {"PATH": search_path(), "HOME": HOME, "LANG": "en_US.UTF-8", "SESS_SKILLS_SCRIPTS": str(skills_api.scripts())}
    for name in ("SESS_DIR", "SESS_CLAUDE_HOME", "AGENT_CHAT_HOME", "CODEX_HOME"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    app = bundle_id(launcher) if launcher else None

    def agent(job, log, *args, **more):
        log = os.path.join(actions.SESS, log)
        return {"Label": PREFIX + job, "ProgramArguments": [*([launcher] if launcher else []), sys.executable, *args],
                "WorkingDirectory": HERE, "EnvironmentVariables": env, "RunAtLoad": True,
                "StandardOutPath": log, "StandardErrorPath": log,
                **({"AssociatedBundleIdentifiers": [app]} if app else {}), **more}

    found = {
        "usage": agent("usage", "usage/collect.log", os.path.join(HERE, "usage-report"), "--collect-only",
                       StartInterval=EVERY, Nice=10, LowPriorityIO=True),
        "keep-warm": agent("keep-warm", "keep-warm.log", os.path.join(HERE, "keep_warm.py"), StartInterval=EVERY)}
    codex = shutil.which("codex")
    if codex and defaults.load()["start_codex"]:
        # Started by launchd itself, not through Simmer: macOS then asks for Codex's own permissions. `start` ends
        # at once and leaves the background process running.
        log = os.path.join(actions.SESS, "codexd.log")
        found["codex"] = {"Label": PREFIX + "codex", "ProgramArguments": [codex, "app-server", "daemon", "start"],
                          "EnvironmentVariables": {"PATH": env["PATH"]}, "RunAtLoad": True, "AbandonProcessGroup": True,
                          "StandardOutPath": log, "StandardErrorPath": log}
    # Last, so that a server running means the rest is there too, also after an interrupted install.
    # Interactive: the default is throttled, and under load the session list then took 37 s.
    found["web"] = agent("web", "server.log", os.path.join(HERE, "server.py"), "--port", str(web_port),
                         KeepAlive=True, ThrottleInterval=10, ProcessType="Interactive")
    return found


def launchctl(*args):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True)


def target(label):
    return f"gui/{os.getuid()}/{label}"


def loaded(label):
    return launchctl("print", target(label)).returncode == 0


def unload(label, timeout=30):
    """bootout returns before the job is gone, and loading it again meanwhile fails with an input/output error."""
    if not loaded(label):
        return
    launchctl("bootout", target(label))
    end = time.monotonic() + timeout
    while loaded(label):
        if time.monotonic() > end:
            raise RuntimeError(f"{label} is still loaded after {timeout} s")
        time.sleep(0.2)


def install(web_port, launcher=None):
    import actions
    import skills_api
    if launcher and not (os.path.isabs(launcher) and os.access(launcher, os.X_OK)):
        raise ValueError("--launcher needs the full path of a program")
    if not os.path.isfile(os.path.join(os.path.dirname(HERE), "ui", "dist", "index.html")):
        raise ValueError("Build the interface first: (cd ui && npm ci && npm run build)")
    if not os.path.isfile(os.path.join(str(skills_api.scripts()), "sess_api.py")):
        raise ValueError("Simmer's skills are missing: clone vics-agent-skills next to this checkout")
    if loaded(APP_SERVICE):
        raise ValueError("The Simmer app's own service is running. Quit Simmer and turn it off in System Settings, "
                         "General, Login Items & Extensions first.")
    wanted = jobs(web_port, launcher)
    for job in ("web", "usage", "keep-warm"):
        if loaded(OLD[job]):
            raise ValueError(f"{OLD[job]} is still running: unload it first (launchctl bootout {target(OLD[job])})")
    if loaded(OLD["codex"]):
        wanted.pop("codex", None)       # it does the same
    os.makedirs(os.path.join(actions.SESS, "usage"), exist_ok=True)
    os.makedirs(AGENTS, exist_ok=True)
    for job in OLD:
        unload(PREFIX + job)
        if job not in wanted and os.path.exists(plist(job)):
            os.unlink(plist(job))
    try:
        for job, agent in wanted.items():
            with open(plist(job), "wb") as f:
                plistlib.dump(agent, f, sort_keys=False)
            result = launchctl("bootstrap", f"gui/{os.getuid()}", plist(job))
            if result.returncode:
                raise RuntimeError(f"{PREFIX + job} could not be loaded: {result.stderr.strip()}")
    except (OSError, RuntimeError):
        uninstall()     # all or nothing: half of the jobs would look like a working install
        raise
    return list(wanted)


def uninstall():
    for job in OLD:
        unload(PREFIX + job)
        if os.path.exists(plist(job)):
            os.unlink(plist(job))
