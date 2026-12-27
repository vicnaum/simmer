"""What is the server busy with? `kill -USR1 <pid>` samples every thread for 20 seconds, then writes hotspots.txt to the
data folder: first what each thread does right now, then where the work is. Costs nothing until asked.
Not faulthandler: its dump reads running threads without holding them still, and crashed the server (Python 3.13)."""
import collections
import os
import signal
import sys
import threading
import time
import traceback

WAITING = {"wait", "wait_for", "sleep", "select", "poll", "accept", "recv", "_recv", "readinto", "join", "communicate",
           "_communicate", "_try_wait", "acquire", "write", "sendall", "read", "get"}
_busy = threading.Lock()


def _own(filename):
    return "site-packages" not in filename and "/lib/python" not in filename and not filename.startswith("<")


def sample(path, seconds=20, every=.02):
    paths, inside, leaf = collections.Counter(), collections.Counter(), collections.Counter()
    me, rounds = threading.get_ident(), 0
    names = {t.ident: t.name for t in threading.enumerate()}
    now = "\n".join(f"-- {names.get(i, '?')}\n" + "".join(traceback.format_stack(f)[-8:])
                    for i, f in sys._current_frames().items() if i != me)
    start, cpu = time.monotonic(), time.process_time()
    while time.monotonic() - start < seconds:
        for ident, frame in sys._current_frames().items():
            code = frame.f_code
            # Our own line on top while blocked is a call into C that waits, such as time.sleep.
            if ident == me or code.co_name in WAITING:
                continue
            stack = []
            while frame:
                stack.append((frame.f_code.co_filename, frame.f_code.co_name, frame.f_lineno))
                frame = frame.f_back
            own = [f"{os.path.basename(f)}:{n}" for f, n, _ in reversed(stack) if _own(f)]
            paths[" > ".join(own[-6:])] += 1
            inside.update(set(own))
            leaf["%s:%s:%d" % (os.path.basename(stack[0][0]), *stack[0][1:])] += 1
        rounds += 1
        time.sleep(every)
    used, wall = time.process_time() - cpu, time.monotonic() - start
    out = [f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {wall:.0f} s, {rounds} looks, "
           f"processor {used:.1f} s = {100 * used / wall:.0f}% of a core"]
    for title, counter in (("PATHS", paths), ("FUNCTIONS, with what they call", inside), ("LINES", leaf)):
        out += ["", title] + [f"{n:6d}  {k}" for k, n in counter.most_common(40)]
    with open(path, "w") as f:
        f.write("\n".join(out) + "\n\nALL THREADS AT THE START\n" + now)


def install(folder):
    def run():
        if _busy.acquire(blocking=False):
            try:
                sample(os.path.join(folder, "hotspots.txt"))
            finally:
                _busy.release()

    signal.signal(signal.SIGUSR1, lambda *_: threading.Thread(target=run, daemon=True, name="hotspots").start())
