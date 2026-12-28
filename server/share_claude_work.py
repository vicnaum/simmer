"""One-time sharing of local Claude work between Claude accounts: a further account's folder (B, or the one named with
--account) links its conversations, plans, tasks and history to the first one's (A). Stop B and pause history writes
before --apply."""
import argparse
import json
import os
from pathlib import Path
import re
import tempfile

DIRECTORIES = ("projects", "file-history", "paste-cache", "agents", "hooks", "plans",
               "tasks", "notes", "commands", "rules", "output-styles")
HISTORY = "history.jsonl"
BACKUP = "pre-link-backup"
KEEP_DAYS = 30          # what Claude does without a cleanupPeriodDays setting
SID = re.compile(r"[a-f0-9-]{36}")


def kept_days(settings):
    """How long Claude keeps conversations with these settings. It deletes older ones at a start, also through a
    link: an account that keeps them for a shorter time than the first one would delete the first one's."""
    days = settings.get("cleanupPeriodDays")
    return days if isinstance(days, (int, float)) and not isinstance(days, bool) else KEEP_DAYS


def links_work(home):
    """Whether any of this folder's work is the first account's."""
    return any((home / name).is_symlink() for name in (*DIRECTORIES, HISTORY))


def history_lines(path, tests):
    real, scratch = [], []
    for line in path.read_bytes().splitlines(keepends=True):
        row = json.loads(line)
        if not isinstance(row, dict) or not line.endswith(b"\n"):
            raise ValueError(f"Check incomplete history at {path}")
        (scratch if row.get("sessionId") in tests else real).append(line)
    return real, scratch


def is_memory(name):
    """A note of Claude's memory for a project: both accounts can have written one of the same name."""
    parts = Path(name).parts
    return len(parts) > 3 and parts[0] == "projects" and parts[2] == "memory"


def second_name(name, account):
    path = Path(name)
    return str(path.with_name(f"{path.stem}-claude-{account}{path.suffix}"))


def add_index(dest, own, renamed):
    """Append B's lines to A's memory index. Notes that got another name are linked by that one."""
    seen = dest.read_text()
    lines = []
    for line in own.read_text().splitlines():
        for old, new in renamed.items():
            line = line.replace(f"]({old})", f"]({new})")
        if line.strip() and line not in seen.splitlines():
            lines.append(line + "\n")
    if lines:
        with dest.open("a") as out:
            out.write(("" if not seen or seen.endswith("\n") else "\n") + "".join(lines))


def plan(a, b, tests=()):
    """Read only. The destination conflict check is a separate preflight."""
    if not b.is_dir() or b.resolve() != b or a == b or a in b.parents or b in a.parents:
        raise ValueError("Expected separate homes and a physical B directory")
    backup = b / BACKUP
    if backup.is_symlink() or backup.exists() and not backup.is_dir():
        raise ValueError("Invalid backup directory")
    if any((b / "sessions").glob("*.json")):
        raise ValueError("Stop B sessions first")
    for job in (b / "jobs").glob("*/state.json"):
        if json.loads(job.read_text()).get("state") not in ("done", "stopped", "failed"):
            raise ValueError(f"Check B job before sharing: {job.parent.name}")
    steps = []
    for name in (*DIRECTORIES, HISTORY):
        item = b / name
        if item.is_symlink():
            if Path(os.readlink(item)) != a / name:
                raise ValueError(f"Unexpected link at {item}")
            continue
        if item.exists():
            if os.path.lexists(backup / name):
                raise ValueError(f"Backup already exists for {name}")
            if name == HISTORY:
                if not item.is_file():
                    raise ValueError("Unexpected history file type")
                real, scratch = history_lines(item, tests)
                if real:
                    steps.append(("append", name))
                steps.append(("backup" if scratch or not real else "merged", name))
            else:
                if not item.is_dir():
                    raise ValueError(f"Expected directory: {item}")
                for path in sorted(item.rglob("*")):
                    if path.is_symlink() or not (path.is_dir() or path.is_file()):
                        raise ValueError(f"Review special file: {path}")
                    if path.is_file() and not (name == "file-history" and path.relative_to(item).parts[0] in tests):
                        relative = str(path.relative_to(b))
                        op = "move"
                        if is_memory(relative) and (a / relative).is_file():
                            # A has a note of this name. B's original stays in the backup in any case.
                            op = ("same" if (a / relative).read_bytes() == path.read_bytes()
                                  else "index" if path.name == "MEMORY.md" else "second")
                        steps.append((op, relative))
                # Only the empty directory skeleton, notes A has too and explicitly named test history remain.
                steps.append(("backup", name))
        steps.append(("link", name))
    return steps


def preview(a, b, tests=(), account="b"):
    return [f"{op} {b / name} -> "
            f"{(b / BACKUP if op == 'backup' else a) / (second_name(name, account) if op == 'second' else name)}"
            for op, name in plan(a, b, tests) if op not in ("merged", "same")]


def preflight(a, b, state, steps, account="b"):
    if a.resolve() != a or not a.is_dir():
        raise ValueError("Expected a physical A home")
    settings = json.loads((state / "settings.json").read_text())
    if Path(settings.get("claude_profile_" + account, "")).expanduser() != b:
        raise ValueError("Choose this Claude folder in Simmer's settings first")
    config = ".config.json" if (b / ".config.json").exists() else ".claude.json"
    for name in (config, "settings.json"):
        path = b / name
        if path.is_symlink() or json.loads(path.read_text()).get("remoteControlAtStartup") is not False:
            raise ValueError(f"Check B Remote Control in {name}")
    own = json.loads((b / "settings.json").read_text())
    first = json.loads((a / "settings.json").read_text()) if (a / "settings.json").exists() else {}
    if kept_days(own) < kept_days(first):
        raise ValueError("cleanupPeriodDays in B's settings.json is lower than in A's: B would delete A's conversations")
    if own.get("env", {}).get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC") != "1":
        raise ValueError("Start Simmer with this account set up first (it mirrors the settings)")
    conflicts, owners = [], set()
    for name in (*DIRECTORIES, HISTORY):
        target = a / name
        if target.is_symlink() or not (target.is_dir() if name in DIRECTORIES else target.is_file()):
            conflicts.append(f"Missing or unsafe A target: {target}")
    for op, name in steps:
        if op not in ("move", "second"):
            continue
        dest = a / (second_name(name, account) if op == "second" else name)
        if (os.path.lexists(dest) or dest.resolve() != dest or
                any(parent.exists() and not parent.is_dir() for parent in dest.parents)):
            conflicts.append(f"Destination conflict: {dest}")
        relative = Path(name)
        if (len(relative.parts) == 3 and relative.parts[0] == "projects"
                and relative.suffix == ".jsonl" and SID.fullmatch(dest.stem)):
            owner = state / "claude-accounts" / dest.stem
            if (owner.exists() and owner.read_text().strip() != account) or any((a / "projects").glob("*/" + dest.name)):
                conflicts.append(f"Session already in A: {dest.stem}")
            owners.add(dest.stem)
    if conflicts:
        raise ValueError("\n".join(conflicts))
    return owners


def publish_owner(directory, sid, account="b"):
    """Expose a complete marker, never replacing an existing claim."""
    path = directory / sid
    with tempfile.NamedTemporaryFile(dir=directory) as out:
        out.write(account.encode())
        out.flush()
        os.fsync(out.fileno())
        try:
            os.link(out.name, path)
        except FileExistsError:
            if path.is_symlink() or path.read_text().strip() != account:
                raise ValueError(f"Session no longer belongs to this account: {sid}")


def apply(a, b, state, tests, account="b"):
    steps = plan(a, b, tests)
    owners = preflight(a, b, state, steps, account)
    (b / BACKUP).mkdir(mode=0o700, exist_ok=True)
    directory = state / "claude-accounts"
    directory.mkdir(exist_ok=True)
    for sid in owners:
        publish_owner(directory, sid, account)
    for op, name in steps:
        item, dest = b / name, a / name
        if op == "second":
            with item.open("rb") as own, (a / second_name(name, account)).open("xb") as out:
                out.write(own.read())
        elif op == "index":
            folder = str(Path(name).parent)
            add_index(dest, item, {Path(other).name: Path(second_name(other, account)).name
                                   for kind, other in steps if kind == "second" and str(Path(other).parent) == folder})
        elif op == "move":
            dest.parent.mkdir(parents=True, exist_ok=True)
            # Same-volume link then unlink gives exclusive creation, even after preflight.
            os.link(item, dest)
            item.unlink()
        elif op == "append":
            real, scratch = history_lines(item, tests)
            with dest.open("rb+") as stream:
                seen = set(stream)
                if any(not line.endswith(b"\n") for line in seen):
                    raise ValueError("Incomplete A history")
                stream.seek(0, os.SEEK_END)
                stream.writelines(line for line in real if line not in seen)
                stream.flush()
                os.fsync(stream.fileno())
            if scratch:
                with (b / BACKUP / name).open("xb") as out:
                    out.writelines(scratch)
            item.unlink()
        elif op == "backup" and item.exists():
            backup = b / BACKUP / name
            if os.path.lexists(backup):
                raise ValueError(f"Backup already exists for {name}")
            item.rename(backup)
        elif op == "link":
            item.symlink_to(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--test-sid", action="append", default=[], help="archive this test's history without merging it")
    parser.add_argument("--account", default="b", help="the account's letter in Simmer (default: b)")
    args = parser.parse_args()
    home = Path(os.environ.get("SESS_CLAUDE_HOME", "~/.claude")).expanduser().absolute()
    state = Path(os.environ.get("SESS_DIR") or home / "sess").expanduser()
    try:
        # The account's Claude folder, as chosen in Simmer's settings.
        other = Path(json.loads((state / "settings.json").read_text())["claude_profile_" + args.account]).expanduser()
        for line in preview(home, other, args.test_sid, args.account):
            print(line)
        if args.apply:
            apply(home, other, state, args.test_sid, args.account)
        else:
            preflight(home, other, state, plan(home, other, args.test_sid), args.account)
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))
