#!/usr/bin/env python3
"""Build the window for a Simmer that runs from this checkout (server.py --install).

  app/window.py [--output app/build] [--port 8787] [--identifier com.vicnaum.simmer-checkout]

It is the same window as Simmer.app without everything else: it starts no service, holds no server and never updates
itself. Its own identifier keeps it apart from an installed Simmer. macOS stores the page's drafts and the window's
place under the identifier, so keep the same one."""
import argparse
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
SYSTEM = "13.0"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=ROOT / "build")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--identifier", default="com.vicnaum.simmer-checkout")
    args = parser.parse_args()
    finished = args.output / "Simmer.app"
    if finished.exists():
        raise SystemExit(f"{finished} already exists. Move it away first.")
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".simmer-window-", dir=args.output) as folder:
        app = Path(folder) / "Simmer.app"
        build(app, args)
        app.rename(finished)        # only a complete app gets its name
    print(finished)


def build(app, args):
    (app / "Contents/MacOS").mkdir(parents=True)
    (app / "Contents/Resources").mkdir()
    info = plistlib.loads((ROOT / "Info.plist").read_bytes())
    info = {key: value for key, value in info.items() if not key.startswith("SU")}      # Sparkle's
    info.update(CFBundleIdentifier=args.identifier, LSMinimumSystemVersion=SYSTEM,
                SessHomeURL=f"http://127.0.0.1:{args.port}/")
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info, sort_keys=False))
    shutil.copyfile(ROOT / "Simmer.icns", app / "Contents/Resources/Simmer.icns")
    subprocess.run(["/usr/bin/swiftc", "-O", "-target", f"{platform.machine()}-apple-macosx{SYSTEM}", ROOT / "Main.swift",
                    ROOT / "Simmer.swift", "-o", app / "Contents/MacOS/Simmer"], check=True)
    subprocess.run(["/usr/bin/codesign", "--sign", "-", app], check=True)


if __name__ == "__main__":
    main()
