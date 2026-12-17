#!/usr/bin/env python3
"""Build the self-contained Simmer.app: interface, server, Python, skills and the background helper. Then sign it,
pack it into a disk image and have Apple notarize it.

  app/package.py --skills <vics-agent-skills checkout> --sparkle <unpacked Sparkle> [--trial] [--notarize]

--notes <release notes.md> also writes appcast.xml, the signed list that installed apps read to find this version.
Attach it to the GitHub release together with the disk image.

--trial builds "Simmer Trial" with its own identifier, service, port and state, to run next to an installed Simmer."""
import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent
IDENTITY = os.environ.get("SESS_SIGN_IDENTITY", "Developer ID Application")     # a name or SHA-1 in your keychain
REPOSITORY = "https://github.com/vicnaum/simmer"
FEED = REPOSITORY + "/releases/latest/download/appcast.xml"
NOTARY_PROFILE = os.environ.get("SESS_NOTARY_PROFILE", "simmer")     # from `xcrun notarytool store-credentials`
PYTHON = "3.13"
SKILLS = ("sess", "agent-chat", "session-stripper")
# Parts of Python that sess never uses
UNUSED = ("idlelib", "tkinter", "turtledemo", "test", "ensurepip", "lib2to3", "pydoc_data", "config-3.13-darwin",
          "site-packages")


def run(*args, **options):
    return subprocess.run([str(a) for a in args], check=True, text=True, **options)


def output(*args):
    return run(*args, capture_output=True).stdout.strip()


def copy_git(repo, commit, folder, target):
    """Exactly what is committed, without local edits or leftovers."""
    target.mkdir(parents=True, exist_ok=True)
    archive = subprocess.Popen(["git", "-C", repo, "archive", commit, folder], stdout=subprocess.PIPE)
    run("tar", "-x", "-C", target, "--strip-components", str(len(Path(folder).parts) - 1), stdin=archive.stdout)
    if archive.wait():
        raise SystemExit(f"git archive {folder} failed")


def copy_python(target):
    home = Path(output("uv", "python", "find", "--managed-python", PYTHON)).resolve().parent.parent
    shutil.copytree(home, target, symlinks=True)
    lib = target / f"lib/python{PYTHON}"
    for name in UNUSED:
        if (lib / name).is_dir():
            shutil.rmtree(lib / name)
    for path in [*target.glob("lib/tcl*"), *target.glob("lib/tk*"), *target.glob("lib/itcl*"), *target.glob("lib/thread*"),
                 target / "include", target / "share", target / "lib/pkgconfig"]:
        shutil.rmtree(path, ignore_errors=True)
    for path in [*target.glob("lib/libtcl*"), *target.glob("lib/libtk*"), *target.glob("lib/libpython*"), *lib.glob("lib-dynload/_tkinter*")]:
        path.unlink()
    for path in (target / "bin").iterdir():
        if path.name not in ("python3", "python", f"python{PYTHON}"):
            path.unlink()
    # This file records where Python was first installed: a path in the packager's home folder.
    for path in lib.glob("_sysconfigdata_*.py"):
        path.write_text(path.read_text().replace(str(home), "/install"))


def build(app, args, commit, skills_commit):
    contents, resources = app / "Contents", app / "Contents/Resources"
    (contents / "MacOS").mkdir(parents=True)
    service = "com.vicnaum.simmer-trial.service" if args.trial else "com.vicnaum.simmer.service"
    port = 8796 if args.trial else 8787

    info = plistlib.loads((ROOT / "app/Info.plist").read_bytes())
    info.update(CFBundleShortVersionString=args.version, CFBundleVersion=output("git", "-C", ROOT, "rev-list", "--count", commit),
                LSMinimumSystemVersion="15.0",      # agent-chat needs jq, part of macOS since 15
                SessService=service, SessCommit=commit, SessSkillsCommit=skills_commit, SUFeedURL=args.feed,
                NSAppleEventsUsageDescription="Simmer opens sessions in your terminal and finds the ones already there.")
    agent = {"Label": service, "BundleProgram": "Contents/MacOS/simmer-agent", "RunAtLoad": True,
             # It ends normally only when a checkout already runs sess: then it must stay off.
             "KeepAlive": {"SuccessfulExit": False},
             "ThrottleInterval": 10, "AssociatedBundleIdentifiers": ["com.vicnaum.simmer"], "ProcessType": "Interactive"}
    if args.trial:
        info.update(CFBundleIdentifier="com.vicnaum.simmer-trial", CFBundleName="Simmer Trial", CFBundleDisplayName="Simmer Trial",
                    SessHomeURL=f"http://127.0.0.1:{port}/", SessDockBadge="trial", SessTrial=True)
        agent.update(AssociatedBundleIdentifiers=["com.vicnaum.simmer-trial"], EnvironmentVariables={
            "SESS_PORT": str(port), "SESS_DIR": "~/.claude/sess-trial", "SESS_TRIAL": "1"})
    (contents / "Info.plist").write_bytes(plistlib.dumps(info, sort_keys=False))
    agents = contents / "Library/LaunchAgents"
    agents.mkdir(parents=True)
    (agents / f"{service}.plist").write_bytes(plistlib.dumps(agent, sort_keys=False))

    resources.mkdir()
    shutil.copyfile(ROOT / "app/Simmer.icns", resources / "Simmer.icns")
    for swift, name in ((("Main.swift", "Simmer.swift"), "Simmer"), (("agent/main.swift",), "simmer-agent")):
        sparkle = ("-F", args.sparkle, "-framework", "Sparkle", "-Xlinker", "-rpath", "-Xlinker",
                   "@executable_path/../Frameworks") if name == "Simmer" else ()
        run("/usr/bin/swiftc", "-O", "-target", "arm64-apple-macosx15.0", *sparkle, *(ROOT / "app" / s for s in swift),
            "-o", contents / "MacOS" / name)
    framework = contents / "Frameworks/Sparkle.framework"
    shutil.copytree(args.sparkle / "Sparkle.framework", framework, symlinks=True)
    for unused in ("XPCServices", "Headers", "PrivateHeaders", "Modules"):      # XPC is for sandboxed apps only
        (framework / unused).unlink(missing_ok=True)
        shutil.rmtree(framework / "Versions/B" / unused, ignore_errors=True)
    shutil.copyfile(args.sparkle / "LICENSE", resources / "Sparkle-LICENSE.txt")

    copy_python(resources / "python")
    copy_git(ROOT, commit, "server", resources)
    sess = (resources / "server").rename(resources / "sess")
    run("npm", "run", "build", cwd=ROOT / "ui")
    shutil.copytree(ROOT / "ui/dist", sess / "ui/dist")
    site = resources / "site"
    run("uv", "pip", "install", "--quiet", "--target", site, "--python", resources / "python/bin/python3", "--no-compile",
        "-r", ROOT / "requirements.txt")
    for name in SKILLS:
        copy_git(args.skills, skills_commit, f"skills/{name}", resources / "skills")
        shutil.rmtree(resources / "skills" / name / "tests", ignore_errors=True)
    tool = resources / "bin/agent-chat"
    tool.parent.mkdir()
    tool.write_text('#!/bin/sh\n# agent-chat with the Python inside Simmer.app. It is started through links.\n'
                    'here=$(dirname "$(dirname "$(readlink -f "$0")")")\n'
                    'PATH="$here/python/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 \\\n'
                    '  exec "$here/skills/agent-chat/scripts/agent-chat" "$@"\n')
    tool.chmod(0o755)

    # Compile now: Python would otherwise write these files later and break the signature. With the app's own
    # Python, because each version only uses files made by itself.
    run(resources / "python/bin/python3", "-B", "-m", "compileall", "-q", "-f", "-s", resources,
        "--invalidation-mode", "unchecked-hash", resources)


def is_program(path):
    with open(path, "rb") as f:
        return f.read(4) in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")


def check_private(app):
    """Nothing in the app may name the packager's home folder."""
    home = str(Path.home()).encode()
    found = [p for p in app.rglob("*") if p.is_file() and not p.is_symlink() and home in p.read_bytes()]
    if found:
        raise SystemExit("These files contain your home folder: " + ", ".join(str(p.relative_to(app)) for p in found))


def sign(app, entitlements):
    """Inside out: every program and library first, the app last."""
    flags = ["--force", "--timestamp", "--options", "runtime", "--sign", IDENTITY]
    inner = [p for p in (app / "Contents/Resources").rglob("*") if p.is_file() and not p.is_symlink() and is_program(p)]
    run("/usr/bin/codesign", *flags, *inner, capture_output=True)
    framework = app / "Contents/Frameworks/Sparkle.framework"
    for part in ("Versions/B/Autoupdate", "Versions/B/Updater.app", ""):
        run("/usr/bin/codesign", *flags, framework / part, capture_output=True)
    run("/usr/bin/codesign", *flags, "--entitlements", entitlements, app / "Contents/MacOS/simmer-agent", capture_output=True)
    run("/usr/bin/codesign", *flags, "--entitlements", entitlements, app, capture_output=True)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)


def check_unchanged_by_use(app):
    """Claude starts the hooks without our environment. Running Python must not add files to the signed app."""
    python = app / "Contents/Resources/python/bin/python3"
    names = "json,os,re,subprocess,urllib.request,ssl,sqlite3,ctypes,asyncio,http.server,plistlib,concurrent.futures"
    run(python, "-c", f"import {names}")
    hooks = app / "Contents/Resources/sess/hooks"
    with tempfile.TemporaryDirectory() as home:
        for name in ("sess_hook.py", "status_line.py"):
            run(python, hooks / name, input='{"hook_event_name": "Stop"}', env={"HOME": home, "PATH": "/usr/bin:/bin"})
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", app)


def disk_image(app, dmg, name):
    """The window people see: the app, an arrow, and the Applications folder. Needs `brew install create-dmg`."""
    # create-dmg's first copy goes to /Volumes/<name>/, and macOS can refuse to write an app it has seen run there
    # before ("Operation not permitted"). --add-file copies it later, into a mount point with a random name.
    with tempfile.TemporaryDirectory() as empty:
        run("create-dmg", "--volname", name, "--volicon", ROOT / "app/Simmer.icns", "--background", ROOT / "app/dmg/background.tiff",
            "--window-pos", "240", "160", "--window-size", "660", "448", "--icon-size", "120", "--text-size", "14",
            "--add-file", app.name, app, "165", "230", "--hide-extension", app.name, "--app-drop-link", "495", "230",
            "--no-internet-enable", "--format", "UDZO", "--filesystem", "APFS", dmg, empty, stdout=subprocess.DEVNULL)


def notarize(path):
    run("xcrun", "notarytool", "submit", path, "--keychain-profile", NOTARY_PROFILE, "--wait")
    run("xcrun", "stapler", "staple", path)


def appcast(dmg, args):
    """Signed with the update key in the keychain. Installed apps refuse a list or an update signed with another one."""
    with tempfile.TemporaryDirectory() as folder:
        shutil.copyfile(dmg, Path(folder) / dmg.name)
        shutil.copyfile(args.notes, Path(folder) / (dmg.stem + ".md"))
        run(args.sparkle / "bin/generate_appcast", "--account", "simmer", "--embed-release-notes", "--link", REPOSITORY,
            "--download-url-prefix", args.download_prefix or f"{REPOSITORY}/releases/download/v{args.version}/", folder)
        shutil.copyfile(Path(folder) / "appcast.xml", args.output / "appcast.xml")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--skills", type=Path, required=True)
    parser.add_argument("--skills-commit", default="HEAD")
    parser.add_argument("--sparkle", type=Path, required=True, help="the unpacked Sparkle release (see README)")
    parser.add_argument("--notes", type=Path, help="release notes in Markdown: also write appcast.xml")
    parser.add_argument("--feed", default=FEED, help="where this build looks for updates")
    parser.add_argument("--download-prefix", help="where appcast.xml says the disk image is (default: the GitHub release)")
    parser.add_argument("--version", default="0.1.0")
    parser.add_argument("--trial", action="store_true")
    parser.add_argument("--notarize", action="store_true")
    parser.add_argument("--output", type=Path, required=True, help="a new folder for the app and the disk image")
    args = parser.parse_args()
    if output("git", "-C", ROOT, "status", "--porcelain", "--untracked-files=no"):
        raise SystemExit("Commit first: a release must match a commit.")
    commit = output("git", "-C", ROOT, "rev-parse", "HEAD")
    skills_commit = output("git", "-C", args.skills, "rev-parse", args.skills_commit)
    args.output.mkdir(parents=True)
    name = "Simmer Trial" if args.trial else "Simmer"
    app = args.output / "image" / f"{name}.app"
    build(app, args, commit, skills_commit)
    check_private(app)
    sign(app, ROOT / "app/entitlements.plist")
    check_unchanged_by_use(app)
    dmg = args.output / f"{name.replace(' ', '-')}-{args.version}.dmg"
    disk_image(app, dmg, name)
    run("/usr/bin/codesign", "--timestamp", "--sign", IDENTITY, dmg)
    if args.notarize:
        notarize(dmg)
    if args.notes:
        appcast(dmg, args)      # after stapling, which changes the file
    size = os.path.getsize(dmg) / 1e6
    print(f"{dmg} ({size:.0f} MB), simmer {commit[:7]}, skills {skills_commit[:7]}")


if __name__ == "__main__":
    main()
