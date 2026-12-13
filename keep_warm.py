"""One keep-warm and worker watchdog pass for the packaged app.

agent-chat's keepalive also pings sessions that merely seem to be waiting for something. That spends the user's
limits, so the app pings only sessions the user keeps warm, unless settings.json says "keep_warm": "auto"."""
import os
import sys

import defaults

scripts = os.path.join(os.path.dirname(os.path.dirname(os.environ["SESS_SKILLS_SCRIPTS"])), "agent-chat", "scripts")
sys.path.insert(0, scripts)
import keepalive  # noqa: E402


def main():
    if defaults.load()["keep_warm"] != "auto":
        keepalive.waiting_decision = lambda *_args: ("skip", "not kept warm by the user")
    sys.argv = ["keepalive.py", "--workerwatch"]
    keepalive.main()


if __name__ == "__main__":
    main()
