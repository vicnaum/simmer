# Codex in sess: the app-server daemon

Findings from 2026-12-01, with codex-cli 0.172.0.

## How Codex is built

- **A daemon owns the threads.** One Codex **app-server daemon** per user holds all threads (sessions). Terminal UIs (`codex`, `codex resume`), the IDE extension and `codex agents` are **clients** of it.
  - `codex app-server daemon version` → `{"status":"running","socketPath":"~/.codex/app-server-control/app-server-control.sock",...}`
- **WebSocket over the Unix socket.** The control socket speaks WebSocket (`101 Switching Protocols`), with **JSON-RPC 2.0** on top. `codex app-server proxy` just pipes raw bytes to it. sess connects directly: `codexws.py` (stdlib WebSocket client plus JSON-RPC).
- **The protocol is published.** `codex app-server generate-json-schema --out DIR` writes it:
  - 110 client methods (`thread/list|read|resume|start|archive|fork|turns/list|items/list`, `turn/start|steer|interrupt`, ...)
  - server→client requests for approvals (`item/commandExecution/requestApproval`, `item/fileChange/requestApproval`, `item/permissions/requestApproval`, `item/tool/requestUserInput`, `mcpServer/elicitation/request`)
- **Handshake:** `initialize {clientInfo}`, then the notification `initialized`.

## Tested

| What | Result |
|---|---|
| `thread/list` | All threads: `id, name, preview, cwd, status {idle\|active{activeFlags}\|notLoaded}, model, updatedAt, parentThreadId, agentRole, agentNickname, forkedFromId, source, ...` |
| `thread/start` + `turn/start` (text input) | Typed events: `turn/started`, `item/started\|completed` (userMessage, reasoning, agentMessage, commandExecution), deltas, `turn/completed`. |
| Approval to our client | `item/commandExecution/requestApproval {threadId, turnId, itemId, command, cwd, reason}`. Reply `{"decision":"accept"}` (also `acceptForSession`, `decline`, `cancel`, ...). |
| **TUI attached + sess subscribed (`thread/resume`)** | **Both** get the approval request. Status shows `activeFlags: ["waitingOnApproval"]`. Answer from either one: the server sends `serverRequest/resolved` and the other side's dialog clears. First answer wins. No hooks needed. |
| `turn/start` from sess into a TUI-attached thread | Appears in the TUI as a normal prompt (`› Message from sess…`) and Codex answers. So sess can drive Codex sessions **even while they're open in a terminal window**. |
| `thread/archive` | Removes the throwaway threads. |

## Differences from Claude Code

- No hybrid needed: input is structured and first-class. A message from the protocol is a real user turn (the TUI shows it as yours).
- Approvals are protocol requests, broadcast to the subscribed clients. They're not hooks.
- MCP elicitation uses `mcpServer/elicitation/request` and the same form card as Claude. For URL requests, open the link and choose **Done** to send `accept` with null content to Codex. The card clears on `serverRequest/resolved` when another client answers first. [Codex App Server reference](https://developers.openai.com/codex/app-server/#mcp-server-elicitation-requests)
- Codex sessions in iTerm are still drivable from sess. No "move to background" needed.
- Rate-limit events carry `usedPercent` for the weekly window.

## Notes

- CLI approval flag values: `-a on-request|never` (not `untrusted`); the protocol's `approvalPolicy` field accepts `untrusted` too.
- `codex queue --thread <id> --message "..." --resume` is the one-shot CLI equivalent of `turn/start` (used for agent-chat DMs).
