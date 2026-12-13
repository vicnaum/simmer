# Sess

A Mac app for people who run many Claude Code and Codex sessions. It shows all of them in one place, keeps them
running in the background, and tells you which one needs you.

**Status: early test version.** Sess is not made by or connected to Anthropic or OpenAI.

## What it does

- **One list.** Sessions by project, with their state, context size and cost. The ones that need you come first.
- **Answer from the app.** Permission requests, questions and plans appear as cards with buttons.
- **Sessions keep running** when you close the window. A closed session wakes up when you write to it.
- **Messages wait their turn.** Write while the agent is busy, then edit, cancel or send now.
- **Slim.** Continue a long conversation in a smaller copy. The original stays untouched.
- **Keep warm.** Optionally keeps a session's prompt cache alive, so the next message costs less. Off unless you
  switch it on for a session, because each ping uses a little of your limit.
- **Search** titles and everything that was said in your conversations.
- **Workers.** Sessions can start other sessions and message them. Sess shows them under the one that started them.

## Install

You need a Mac with Apple silicon, macOS 15 or newer, and [Claude Code](https://code.claude.com/docs/en/setup) or
[Codex](https://developers.openai.com/codex/cli).

Download the disk image from [Releases](https://github.com/vicnaum/sess-app/releases), drag Sess to Applications and
start it. There are no automatic updates yet: to update, replace the app with a newer one.

On first start, Sess checks your agents and asks two things: whether new sessions should ask for permission, and
whether sessions may start workers. If you have many old sessions, the first start can take a minute.

## What it changes on your Mac

- A background service that starts at login (System Settings, General, Login Items & Extensions).
- Its own data in `~/.claude/sess`.
- If you allow workers: the `agent-chat` command in `~/.local/bin` and three skills for Claude and Codex. Anything you
  already have under the same name stays as it is.

Your `~/.claude/settings.json` is never edited to set Sess up. Changing the model or effort of a session can save
Claude's own default there, the same as in the terminal.

Sess runs only on your Mac. Its server listens on 127.0.0.1 and sends your data nowhere. Claude Code and Codex talk to
Anthropic and OpenAI as always.

## Good to know

- Sess reads files and screens that Claude Code doesn't document. A Claude Code update can break something until Sess
  is updated too.
- Sessions running in a terminal window are read-only in Sess until you move them to the background.
- Prices are API prices at first. After one full week of use, Sess compares them with your plan and shows what you
  really pay.

## Build it yourself

You need Xcode's command-line tools, Node.js and [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/vicnaum/vics-agent-skills ../vics-agent-skills
uv python install 3.13
(cd ui && npm ci)
export SESS_SIGN_IDENTITY="Developer ID Application"     # a certificate in your keychain
python3 app/package.py --skills ../vics-agent-skills --output build
```

`--notarize` also sends the disk image to Apple, with the `notarytool` profile named in `SESS_NOTARY_PROFILE`.
`--trial` builds a separate "Sess Trial" that runs next to an installed Sess.

Tests:

```sh
uv venv --python 3.13 && uv pip install -r requirements.txt
SESS_SKILLS_SCRIPTS="$PWD/../vics-agent-skills/skills/sess/scripts" .venv/bin/python -m unittest discover -s tests -t .
(cd ui && npm test)
```

## How it works

| Part | What |
|---|---|
| `app/` | The Mac app and how it is packaged |
| `ui/` | The interface (React) |
| `server/` | Everything behind it (Python), started by the app's background service |
| `tests/` | Tests for the server |

In `server/`:

| File | What |
|---|---|
| `server.py` | Local web server, list of sessions, API |
| `driver.py` | Types prompts into a background session's terminal, with its safety checks |
| `actions.py`, `hooks/` | Permission cards, background jobs, waking and stopping |
| `transcript.py`, `search_index.py` | Reading and searching conversations |
| `codex_bridge.py`, `codexws.py` | Codex threads through its app server |
| `usage_ledger.py`, `plan_value.py` | Usage, cost, and what your plan makes of it |
| `service.py`, `first_start.py` | The background service and the setup page |

More: [Claude Code](docs/claude.md), [Codex](docs/codex.md), [messages](docs/messaging.md).

## License

[MIT](LICENSE)
