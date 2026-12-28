<p align="center"><img src="docs/simmer.png" width="200" alt="A steaming orange pot with a terminal prompt on it"></p>
<h1 align="center">Simmer</h1>
<p align="center"><b>Keep all your coding agents warm, in one pot.</b><br>
A free Mac app for Claude Code and Codex.</p>
<p align="center"><a href="https://github.com/vicnaum/simmer/releases"><b>Download</b></a> · <a href="#install">Install</a> · <a href="#how-it-works">How it works</a></p>

![Simmer: projects and sessions on the left, a conversation on the right](docs/screenshot.png)

- **One app for all your agents.** Claude Code and Codex sessions side by side, with the same buttons. You don't need a
  separate desktop app for each, or twenty terminal windows.
- **Agents that work together.** A Claude session can start a Codex worker, or the other way round, and they message each
  other. You see every worker under the session that started it.
- **You see what's for you.** Agents put questions, to-dos, decisions and short reports on cards beside the chat. Answer
  several at once, in one message. In the list, green means there is something for you, yellow that a session waits for
  your permission, red that it is stuck.
- **Everything in one place.** All projects and sessions with their state, context size and cost, and a search that finds
  anything that was ever said.
- **Every subagent within reach.** See what each one is doing, write to it, or stop just that one.
- **Slim down long conversations.** Cut out old tool output, or plan with the agent what to keep, and go on in a smaller
  copy. The original stays untouched.
- **Several Claude accounts, if you have them.** Add another Claude login in Settings, pick the account for each new
  session, see every plan's usage, and continue a session on another account
  ([how](docs/claude-accounts.md)).
- **The hot pot keeps your cache warm.** 🍲 After an hour without a message, Claude Code has to read a long conversation
  again at full price. Switch on the pot, and small pings keep it warm until you're back.

**Does the pot pay off?** In one heavy week of real use, it avoided 112 cold restarts and saved an estimated 13% of the
weekly limit, after paying for the pings. How much you save depends on how you work: it helps most with long conversations that you
come back to after a break.

**Status: early test version.** Simmer is not made by or connected to Anthropic or OpenAI. Its first test version was called
Sess, and some files still use that name.

## Install

You need a Mac with Apple silicon, macOS 15 or newer, and [Claude Code](https://code.claude.com/docs/en/setup) or
[Codex](https://developers.openai.com/codex/cli).

Download the disk image from [Releases](https://github.com/vicnaum/simmer/releases), drag Simmer to Applications and
start it.

Simmer looks for a new version once a day and offers to install it. You can also use **Check for Updates…** in the Simmer
menu, or turn the daily check off there. Versions before 0.3.1 can't do this yet: replace the app by hand once.

If you tried the earlier version called Sess, delete Sess.app. Your settings stay.

On first start, Simmer checks your agents and asks two things: whether new sessions should ask for permission, and
whether sessions may start workers. If you have many old sessions, the first start can take a minute.

## What it changes on your Mac

- A background service that starts at login (System Settings, General, Login Items & Extensions).
- Its own data in `~/.claude/sess`.
- If you allow workers: the `agent-chat` command in `~/.local/bin` and three skills for Claude and Codex. Anything you
  already have under the same name stays as it is.

- A small mod (a Claude Code plugin) for the Claude sessions it starts or wakes. Through it, Simmer puts your
  messages into Claude's input box and presses Enter there, stops a turn, a subagent or a command at once, writes to
  subagents, and goes back to earlier messages. The mod only talks to Simmer on your Mac. To wake a
  closed background session with it, Simmer adds the mod to the options Claude saved for that session.
  Simmer's own settings file, which every session it starts uses, also names the mod, so a session keeps it
  when Claude restarts it on its own, for example after an update.

Your `~/.claude/settings.json` is never edited to set Simmer up. Changing the model or effort of a session can save
Claude's own default there, the same as in the terminal.

Simmer runs only on your Mac. Its server listens on 127.0.0.1 and sends your data nowhere. The daily update check asks
GitHub for the newest version and sends nothing about you or your sessions. Claude Code and Codex talk to Anthropic and
OpenAI as always.

## Good to know

- Simmer reads files and screens that Claude Code doesn't document. A Claude Code update can break something until Simmer
  is updated too.
- Sessions running in a terminal window are read-only in Simmer until you move them to the background.
- The pot is off until you switch it on for a session, because each ping uses a little of your limit.
- Prices are API prices at first. After one full week of use, Simmer compares them with your plan and shows what you
  really pay.

## Build it yourself

You need Xcode's command-line tools, Node.js, [uv](https://docs.astral.sh/uv/),
[create-dmg](https://github.com/create-dmg/create-dmg) and an unpacked
[Sparkle 2.11.0](https://github.com/sparkle-project/Sparkle/releases/tag/2.11.0).

```sh
git clone https://github.com/vicnaum/vics-agent-skills ../vics-agent-skills
uv python install 3.13
(cd ui && npm ci)
export SESS_SIGN_IDENTITY="Developer ID Application"     # a certificate in your keychain
python3 app/package.py --skills ../vics-agent-skills --sparkle ../Sparkle-2.11.0 --output build
```

Your own build looks for updates of the original Simmer. Pass another address with `--feed`.

`--notarize` also sends the disk image to Apple, with the `notarytool` profile named in `SESS_NOTARY_PROFILE`.
`--trial` builds a separate "Simmer Trial" that runs next to an installed Simmer.

Tests:

```sh
uv venv --python 3.13 && uv pip install -r requirements.txt
SESS_SKILLS_SCRIPTS="$PWD/../vics-agent-skills/skills/sess/scripts" .venv/bin/python -m unittest discover -s tests -t .
(cd ui && npm test)
```

## Run it from a checkout

For working on Simmer itself. A change then needs only a restart, and a UI build if it touched `ui/`. You need Node.js, uv
and the [skills](https://github.com/vicnaum/vics-agent-skills) next to this folder, as above.

```sh
uv venv --python 3.13 && uv pip install -r requirements.txt
(cd ui && npm ci && npm run build)
.venv/bin/python server/server.py --install        # starts now and at every login; --uninstall undoes it
python3 app/window.py                              # builds app/build/Simmer.app, a window for it
launchctl kickstart -k gui/$UID/com.simmer.checkout.web     # restart after a change
```

It uses the same data as the app, so only one of them runs: an installed Simmer sees the checkout and doesn't start its own
service. macOS gives permissions such as Local Network to the program launchd starts, here Python. `--launcher` names
another program to start the jobs through, one that runs its arguments as a command.

## Settings file

The Settings page writes `~/.claude/sess/settings.json`. New users get the first value:

| Key | Values |
|---|---|
| `new_session_permission` | `default` (ask), `acceptEdits`, `plan`, `bypassPermissions` (never ask) |
| `keep_warm` | `chosen` (only sessions you keep warm), `auto` (also those that seem to wait for something) |
| `start_codex` | `true`, `false`: start Codex's background process at login. In a checkout, `--install` again after a change |
| `helpers` | `false`, `true`: agent-chat and the skills for sessions Simmer starts |
| `claude_profile_b`, `claude_profile_c` … | the folders of further Claude accounts |
| `claude_plans` | what an account costs a month in dollars, when it isn't what Claude reports: `{"b": 100}` |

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
| `mod/`, `mod_bridge.py` | The mod inside Claude Code and the connection to it: input box, stop, subagents, going back |
| `driver.py` | Presses Enter in a background session's terminal, and types what the mod can't send, with its safety checks |
| `actions.py`, `hooks/` | Permission cards, background jobs, waking and stopping |
| `transcript.py`, `search_index.py` | Reading and searching conversations |
| `codex_bridge.py`, `codexws.py` | Codex threads through its app server |
| `usage_ledger.py`, `plan_value.py` | Usage, cost, and what your plan makes of it |
| `service.py`, `first_start.py` | The background service and the setup page |
| `checkout.py` | The background jobs when Simmer runs from a checkout |

More: [Claude Code](docs/claude.md), [Codex](docs/codex.md), [messages](docs/messaging.md).

## License

[MIT](LICENSE)
