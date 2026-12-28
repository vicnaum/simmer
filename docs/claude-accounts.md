# More Claude accounts

Simmer can run sessions of several Claude subscriptions side by side, for example a personal and a work login. Each
account has a letter: the usual one is A (shown as "Claude"), further ones are Claude B, Claude C and so on. They are
optional; without one, nothing about them shows.

## Setting one up

1. In Simmer's Settings, under "Claude accounts", choose "Add account". Simmer proposes a folder, for example
   `~/.claude-b`, and makes it if it doesn't exist.
2. Choose "Log in". Simmer opens your terminal with Claude's own login, and Claude opens your browser. If the browser is
   still signed in as another account, copy the link from the terminal into a private window. If Claude asks for a
   code, paste it in the terminal. The page notices when the login is there. Simmer never sees a password or a code.

Claude Code keeps everything of a login in its config folder: the login itself, settings, background jobs. The first
account uses the usual one (`~/.claude`), each further one its own. Simmer saves the folders as `claude_profile_b`,
`claude_profile_c` and so on in its `settings.json`. From a checkout, `server/accounts.py add c ~/.claude-c` does the
same as the page.

The same login can't be used under two letters: Simmer says so and starts no sessions on the second one.

## The plan

Simmer shows prices at what a plan costs you. It takes the plan from Claude. If that is wrong, or you pay another
price, choose it on the account's card; it counts at once.

## What Simmer does with an account

- A new, empty folder shares conversations with the first account: its `projects`, `history.jsonl`, `plans`, `tasks`
  and similar folders are links to the first account's, and so are your `CLAUDE.md` and skills. Then a session can
  continue on any of these accounts ("Continue on B…" in a session's menu), as the same session or as a slimmed copy. A
  folder that already has its own sessions is used as it is: they show in the list, but they can't move to another
  account.
- Claude deletes conversations older than `cleanupPeriodDays` (30 days without the setting), also through such a link.
  So Simmer links a folder only after its settings keep conversations at least as long as the first account's do, and
  checks that at every start.
- A folder without settings of your own follows the first account's settings (model, permissions, hooks and so on),
  apart from login and provider settings. A folder where you made settings keeps them. Either way Remote Control at
  startup is off for a further account, and Claude's non-essential network traffic is turned off for its sessions.
  Simmer changes Remote Control in its config only while none of its sessions is open: if one is, close it and choose
  Check again.
- New sessions let you choose the account. The sidebar shows each account's weekly plan usage, and prices are shown
  at each account's own plan value once a full week of it has been measured. Before the first session there is no
  reading; after a login, or when you choose "Read usage", Simmer asks Claude one very short question to get it.
- Claude ties a conversation to the login that started it. When a session continues on another login, Simmer gives
  the copy to that login the way Claude's own "Copy to … and continue" does, and never changes the original. An
  organization that restricts where its conversations may go gets no copy.
- Workers: `agent-chat spawn <name> --worker --bg --account c`, or ask your agent for a worker on Claude C.

## An account that already worked by itself

To share the conversations of a folder that has its own, add it, stop its sessions, and run this from a checkout. The
first command only prints what it would do:

    python server/share_claude_work.py --account c
    python server/share_claude_work.py --account c --apply

Conversations and history move to the first account's folder and keep their owner. When both accounts have a memory note
of the same name, the first account's stays and the other is added beside it. What was replaced is kept in the folder's
`pre-link-backup`.

## Stopping

"Remove" in Settings stops using an account. Its folder and login stay as they are; its sessions can't be woken from
Simmer until the folder is added again. It then gets its old letter back, and no other folder gets that letter. If you
go on using a removed folder by hand, keep its `cleanupPeriodDays` at least as high as in `~/.claude/settings.json`:
its conversations are still the shared ones.
