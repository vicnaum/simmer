# How sess talks to Claude Code sessions

Sessions are normal interactive Claude Code background sessions. You can always open one in a terminal with
`claude attach`.

- **Output:** the transcript JSONL, the session registry and hooks.
- **Dialogs:** answered through documented hooks, with no screen parsing.
- **Prompts:** pasted into the session's terminal. This is the only keystroke step.

Most of this relies on files and screens that Claude Code doesn't document. An update can change them.

## What was tested

First tested on 2026-11-30.

| What | Result |
|---|---|
| Prompt: bracketed paste + Enter into a `claude attach` pty | Lands as `promptSource: typed`, `origin: human`, `entrypoint: cli`. Multi-line, Cyrillic, `/` `@` `!` all work. Sent while busy, it is queued. |
| Image | Paste the image path **alone** (bracketed paste): the input turns into `[Image #1]`. Then paste the text and press Enter. The record holds a real `image/jpeg` block (base64) plus `imagePasteIds`. Path and text in one paste stays text, and Claude then uses Read on the file. |
| Permission dialog | `PermissionRequest` hook fires; the **terminal dialog shows at the same time**. Hook answers `{"behavior":"allow"}` or `deny` + `message`. The terminal prints "Allowed by PermissionRequest hook". |
| AskUserQuestion | Also goes through `PermissionRequest`, alongside the terminal dialog. Answer: `{"behavior":"allow","updatedInput":{...tool_input, "answers":{question: label}}}`. Works in bypass mode too. |
| ExitPlanMode (plan approval) | `PermissionRequest` with `tool_input.plan`. Allow with `updatedInput` set to the same input; the plan then executes. |
| PreToolUse hook on AskUserQuestion | Works, but **blocks**: the terminal shows a spinner instead of the dialog until the hook returns. Use `PermissionRequest` instead. |
| Answered in the terminal while the hook waits | Claude Code does **not** cancel the hook. The hook must notice by itself (registry status leaves `waiting`) and exit. |
| Registry during a dialog | `status: waiting`, `waitingFor: "permission prompt"`, `kind: bg`, `jobId`. |
| Notification hook | `notification_type: permission_prompt`, `message: "Claude needs your permission"`. |
| Stop hook | Carries `last_assistant_message`: a cheap push for "turn finished" with the reply text. |
| Interrupt | Esc key: status goes from busy to idle; the transcript records "interrupted by user". |
| Slash commands | Pasted like text and they run (`/effort low` executed). Careful: `/effort` and `/model` save a per-model default in `~/.claude/settings.json`. |

### Failure paths and edge cases (second round)

| What | Result |
|---|---|
| Hook exits 0 with no output while the dialog is open | The terminal dialog stays up (`status: waiting`). This is a safe fallback. |
| Hook crashes (exception, exit 1) | Terminal dialog stays up. **Not** a deny. |
| Hook exceeds its `timeout` (8 s, hook slept 30 s) | Terminal dialog stays up. Not a deny. |
| Hook prints invalid JSON | Terminal dialog stays up. |
| Two parallel tool calls needing permission | Asked **one after another**: one dialog and one PermissionRequest at a time. |
| AskUserQuestion with 2 questions, one multi-select | `answers: {"Which toppings?": "Cheese, Olives", "Which size?": "Medium, if you can"}`. Multi-select labels are joined with ", "; free text (the "Other" answer) is just any string. |
| Reject a plan with feedback | `{"behavior":"deny","message":"<feedback>"}`. The message becomes the ExitPlanMode tool result and Claude re-plans. (Haiku ignored the content, but it was delivered.) |
| `claude agents` states | `working` (busy), `blocked` (needs input: a dialog, or never prompted yet), `done` (turn ended), `stopped`. A `blocked` job without a pid is a stale record of a process that ended. Attach revives it. |
| Hooks via `--settings` on a bg session | Saved with the job. They survive `claude stop`, then attach or `claude --bg --resume <sid>`. The resume note says "woke session … with its saved options (-n, --settings, --permission-mode, --model)". |
| `claude --bg --resume <sid>` **with flags** on an existing bg job | **Starts a copy** (new session id), with the note "keeps its own saved options, so the flags you passed started a copy". Pass flags only when first turning a session into a bg job; revive later without flags. |

So sess launches its sessions with `--settings <sess hooks file>` and needs no change to `~/.claude/settings.json`.

A running session keeps the hook commands it was started with: Claude reads the `--settings` file again only when the
session wakes up (tried on 2.1.358). So the commands name a copy in `~/.claude/sess/hooks`, which every start of Simmer
brings up to date, and not the place Simmer runs from.

## Driver rules learned

- **Enter is an approval key.** If a dialog pops up between the paste and the Enter, Enter picks the highlighted option ("Yes"). After pasting, check the screen and the registry: send Enter only if the text is in the input box, no dialog footer shows, and the status isn't `waiting`.
- **Sanitize composer text.** Strip ESC and other control characters (keep `\n`, `\t`) so the text can't end the bracketed paste early. One send per job at a time.

- **Readiness:** after `claude attach`, wait for the `❯` prompt (or a dialog footer) instead of a fixed sleep. Always `waitpid` the attach child. Detach with Ctrl+Z, then SIGTERM.
- **Refuse to type while `status == waiting`:** typed text would answer the dialog. Answer dialogs through the hook instead.
- **Confirm delivery** by finding the new `origin.kind == "human"` record in the JSONL. Never auto-retry a send.
- **Ghost text:** a suggested prompt can show greyed out in the input box. It isn't real input; a paste replaces it.
- **Sessions in a terminal window** have no attach pty. sess can move them to the background.

The implementation is `driver.py`, `hooks/sess_hook.py` and `actions.py`.

### Menus opened by slash commands

`/help` (and other pickers) put the registry into `status: waiting, waitingFor: "dialog open"`. No hook fires for them, so sess can't answer them. The send guard then refuses further prompts, and the UI offers **Press Esc**, which closes the menu. Note: `/effort` and `/model` sent from sess save your per-model defaults, exactly as when typed.

## The mod inside Claude Code

Simmer starts Claude with `--plugin-dir ~/.claude/sess/mod`. That mod (`server/mod/hooks/register.ts`) keeps one request open
to a unix socket only you can read, gets a command as the answer, and posts the result back (`server/mod_bridge.py`).

| What | Call | Notes |
|---|---|---|
| Your message | `$.prompt.fill({ text })`, then Enter in the terminal | Read back first: Enter only if the box holds exactly your text. |
| Stop | `$.turn.abort({ turnId })` | A few milliseconds. Stopped before any answer, the message is taken out again. |
| Stop a subagent or command | `$.tool.call({ tool: "TaskStop", task_id })` | Claude records nothing for a stopped command, so the mod adds a note. |
| Write to a subagent | `$.session.send({ to: { agentId }, text })` | A finished one wakes up again. |
| Go back to a message | `$.session.load({ id, messages })` | At least one row has to stay. |

Rules learned:

- Once a command was handed to the mod, never type it as well. The transcript decides whether it arrived.
- Claude Code tells the API who started a turn (`cc_turn_origin`). A message entered in its box counts as the person's,
  one submitted with `$.prompt.submit` as the system's, even if a hook leaves its origin out. So Enter is pressed in the
  terminal. Images, `/`, `!` and `#` are typed.
- After Enter, never try a second way unless the text is still in the box and not in the transcript.
- Over 10,000 characters Claude can show a message shortened (`[...Truncated text...]`). It still sends all of it.
- The mod reports whether a turn runs. The transcript can't: a taken-back message looks like an open turn. Versions 0.3.0 and 0.3.1 sent them through the mod;
  those are recorded as a plugin's with `asUser: true` and still shown as yours (`transcript.origin_kind`).
- If the mod isn't connected, stopping falls back to Esc.
- A closed session leaves its request open. The newest connection of a session takes over, and a dead one gets nothing.
- Options saved with a job are in `~/.claude/jobs/<job>/state.json` (`respawnFlags`). Adding the mod there before waking
  keeps the same session.

## The check for new Claude versions

`server/claude_check.py` runs inside Simmer, once per Claude Code version (looked up every 10 minutes): about a minute
with one Haiku session that tries the mod, sending (exact, through the box, recorded as the person's), typing, stopping,
going back, permission and question cards, background commands, subagents, waking up and the trust question. A failed
step is tried again after 15 minutes; only then the page says what broke. If Claude doesn't answer at all (offline,
usage limit) it tries again after an hour. The session is hidden and deleted with its conversation. It never uses
`/model`, which would save a default for all sessions. Result: `~/.claude/sess/claude-check/state.json`; delete the
file to run it again. Its prompts stay in `~/.claude/history.jsonl`.
