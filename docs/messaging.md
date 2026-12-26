# Messaging: send, queue, edit, cancel, rewind

How sess handles a message from the moment you press Enter.

sess owns an **outbox** per session, and uses Claude's own queue only when you ask for mid-turn delivery.

1. **Idle session:** Send delivers at once (as today). Confirmed when the transcript has the user record.
2. **Busy session:** Send puts the message in the sess outbox (server-side, persisted in
   `~/.claude/sess/outbox.json`, survives a sess restart). It shows as a "queued" bubble under the
   conversation with **Edit**, **Cancel** and **Send now**.
   - When the turn ends (registry status back to idle, no dialog open), sess delivers queued messages in
     order, joined into one prompt (the CLI does the same with several queued prompts).
   - **Send now** pushes it into Claude's own queue immediately, so Claude sees it at the next tool
     boundary (the "while you were working" behaviour). From then on it is "in Claude's queue" (no edit),
     confirmed by the transcript's `queue-operation enqueue` record, and "delivered" once absorbed.
3. **Never type while a dialog is open.** Delivery waits; the bubble says "waiting for the dialog".
4. **Every send is verified** against the transcript (`enqueue`, `queued_command` or the user record, matched by
   text, after an offset taken before submitting). A send that is not confirmed within a few seconds turns
   into an error bubble with **Retry** / **Copy text**: nothing is silently lost.
5. **Rewind / edit an earlier message** ("Edit and resend from here"): sess forks the transcript just before
   that user message (a new session id, `forkedFrom` set, original untouched), wakes the fork, and sends the
   edited text. Non-destructive, unlike Esc Esc. The fork becomes the current branch.
6. **Token:** the page re-fetches its token after a "bad token" reply (sess restarts mint a new one) and
   retries once, so a restart never breaks an open page.
7. **Claude slash commands** run when the background session is idle. If Claude opens a picker, sess shows
   **Press Esc** and keeps it out of the outbox. The model and effort menus apply to the current session.
   sess restores saved defaults after Claude finishes a menu command and reports restoration failures.
   Typed commands keep Claude's behavior. In an isolated Claude Code 2.1.333 background job,
   `/model haiku` set the current model and saved `"model": "haiku"` as the default in `settings.json`.

## Not doing

- Editing a prompt that is already in Claude's own queue (would need Up-arrow surgery in the TUI).
- Typing Esc Esc into the TUI.

## Questions to the user (`<ask>` blocks)

- `hooks/sess_hook.py` gives every session Simmer starts the rule at SessionStart (`ASK_RULE`), without the server.
- `ask_blocks.py` finds the blocks; the server is the only parser (a row with blocks carries `parts`). Code, quotes, inline
  mentions, unclosed blocks and the rule's own example id don't count.
- `asks.py` reads the main conversation incrementally and keeps the state in `~/.claude/sess/asks.json` by branch id, next to
  the outbox. Conversations untouched since the first run are never read. `asks-seen.json` is only a reading position.
- Known: rewinding only the user's answer away (the question itself stays) leaves the question answered; Reopen brings it back.
- An answer is one normal message with the question ids in its request. Until that message is handed over or delivered the
  store only points at its outbox item: failed, cancelled or missing means the question is open again with its answer prepared.
