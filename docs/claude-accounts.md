# A second Claude account

Simmer can run sessions of two Claude subscriptions side by side, for example a personal and a work login. The
second account is optional; without one, nothing about it shows.

## Setting it up

1. In Simmer's Settings, under "Second Claude account", give a folder for it, for example `~/.claude-work`, and
   choose "Use this folder". Simmer makes the folder if it doesn't exist.
2. Log in there once, in Terminal: `CLAUDE_CONFIG_DIR=~/.claude-work claude auth login` (Settings shows the command
   with your folder). Then "Check again".

Claude Code keeps everything of a login in its config folder: the login itself, settings, background jobs. The first
account uses the usual one (`~/.claude`), the second its own. Simmer saves the folder as `claude_profile_b` in its
`settings.json`.

## What Simmer does with it

- A new, empty folder shares conversations with the first account: its `projects`, `history.jsonl`, `plans`,
  `tasks` and similar folders are links to the first account's. Then a session can continue on either account
  ("Continue on A/B…" in a session's menu), as the same session or as a slimmed copy. A folder that already has its
  own sessions is used as it is: they show in the list, but they can't move to the other account.
- A folder without a `settings.json` of its own follows the first account's settings (model, permissions, hooks
  and so on), apart from login and provider settings. A folder that has one keeps it as it is. Either way Remote
  Control at startup is off for the second account, and Claude's non-essential network traffic is turned off for its
  sessions. Simmer changes Remote Control in its config only while none of its sessions is open: if one is, close it
  and choose Check again.
- New sessions let you choose the account. The sidebar shows each account's weekly plan usage, and prices are shown
  at each account's own plan value once a full week of it has been measured.
- Claude ties a conversation to the login that started it. When a session continues on the other login, Simmer gives
  the copy to that login the way Claude's own "Copy to … and continue" does, and never changes the original. An
  organization that restricts where its conversations may go gets no copy.

## Stopping

"Remove" in Settings stops using the second account. Its folder and login stay as they are; sessions of it can't be
woken from Simmer until the folder is set again.
