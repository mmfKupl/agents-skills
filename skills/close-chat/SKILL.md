---
name: close-chat
description: "Before this chat is archived, free what it took on this machine: its worktrees, dependencies, builds, temporary files, dev stands and background processes. Reports and everything else needed to review its work are kept. Use only when the user writes `$close-chat` (or `/close-chat` in Claude Code and Antigravity): a request to clean up, or a finished task, does not select it."
---

# Close Chat

The developer is about to archive this chat. Free what it took on this machine and keep
what somebody needs to review its work later. The command is the permission to delete:
ask only when work still goes on, or when something exists nowhere else.

## What is yours

Only what this chat, or a run this chat started, made. What another chat, run or person
made stays, and so does what you cannot tell apart: name it in the answer. Many chats
share one machine, so a name, an age, or a clean or merged state proves nothing. A record
does:

- This chat's history: the worktrees, folders, stands and processes it made itself. When
  the earlier part was summarized, search the transcript on disk.
- The runs it started. They name it in `parent_chat`; its id is in
  `CLAUDE_CODE_SESSION_ID` (Claude Code), `ANTIGRAVITY_CONVERSATION_ID` (Antigravity) or
  `CODEX_THREAD_ID` (Codex):

  ```bash
  find ~/agent-projects -maxdepth 5 -name run.yaml -exec grep -l "parent_chat: <id>" {} +
  ```

  A run's folder holds what the run made, nested runs too.

`agent-projects`, `agent-dev`, `agent-review` and `agent-brainstorm` are in
`${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/`, else on `PATH`.

## 1. Remove nothing while work goes on

Look for:

- a run of this chat that has not ended: `agent-dev status <run folder>` (`agent-review`
  or `agent-brainstorm`, by the `skill` in its `run.yaml`) says `running`, `waiting` or
  `needs_user_input`;
- a background agent, job or command of this chat that still does work. A server or a
  watcher left running is not work: it goes in step 4;
- a pull request this chat opened or pushed whose checks still run
  (`gh pr checks <number>`).

When there is one, remove nothing: say what goes on and ask whether to wait or to stop
it. A run is stopped with the same command's `stop <run folder>`, a background task with
the host's own stop.

## 2. Move what must be reviewable

Reports, Scopes, contracts, findings, run folders with their records (also
`/tmp/codex-agent-run-*`), logs of checks, videos, screenshots, notes and this chat's
transcript are kept.

What of this lives only in a folder that goes away (a worktree, also the one you run in,
a `checkout` copy, a temporary folder) is moved first. That includes what git ignores,
such as `front/tmp` or `.agent-reports/`: `git worktree remove` deletes ignored files
without a word. `git -C <folder> status --short --ignored` shows them; look inside a
folder it lists as one line.

Move it to `.agent-reports/close-chat-<date>-<folder name>/` of the repository's main
checkout (the first entry of `git worktree list`), with its path from the folder's root,
and overwrite nothing (`mv -n`; when that folder is already there, add `-2`). Then fix
the paths in the kept reports and notes that point at a moved file. When the chat worked
in no repository, such files stay where they are, with their folder.

## 3. Find work that exists nowhere else

Check every worktree and clone before it goes:

- Uncommitted and untracked files. Plain leftovers are what a command makes again, an
  unchanged copy of a file of the main checkout, and the probes and edits in a run's
  disposable `checkout` copy. Anything else is work.
- Commits: `git fetch --prune origin`, then
  `git -C <folder> log --oneline HEAD --not --remotes` (`--branches` in place of `HEAD`
  for a clone). A squash merge leaves merged commits in that list: get the head of the
  merged pull request
  (`gh pr list --state merged --head <branch> --json number,headRefOid`, then
  `git fetch origin pull/<number>/head`) and add it after `--remotes`. What is still
  listed, such as a commit added after the merge, is held nowhere.
- A stash this chat made (`git stash list`). Never drop one without a yes.

A folder with such work stays until the developer answers; its dependencies and builds may
still go. Name the files, commits and stashes, and ask.

## 4. Remove

Note the free space first (`df -k <folder>`) and the size of what goes (`du -shc`).

1. Stop the background processes and tasks this chat started.
2. Release each stand this chat or its runs took (`agent-projects stand list`):
   `agent-projects stand done --cwd <the worktree it was taken in>` removes its containers
   and volumes. When another chat shares it, this only lets go of yours, and the folder in
   its `worktree` stays, with its dependencies. Leave, and name, a stand that another chat
   took from that same folder, such as a main checkout: the command would end it for both.
   `--name <name>` ignores every other holder: use it only for your own stand whose
   worktree is already gone.
3. Remove your worktrees and `checkout` copies: `git worktree remove <path>`, or `rm -rf`
   for a clone or a plain folder. `--force` is only for a worktree whose every remaining
   file you found to be a leftover. A locked worktree stays while the process named in the
   lock runs, or when you cannot tell.
4. In a worktree of yours that stays, remove installed dependencies, builds and caches by
   their names. Never `git clean -X`: reports and env files are ignored too. Of a
   `node_modules` that is a symlink, remove the link (`rm node_modules`), not what it
   points to. Leave a main checkout and a folder others work in as they are.
5. Remove the temporary folders and scratch files this chat made.

The run folders stay; only their `checkout` copies and worktrees go. Local and remote
branches stay.

### The folder you run in

Never remove it or unlock it. Remove what is heavy and rebuildable in it, and move what
must be reviewable out of it (step 2): the host can delete this folder, ignored files
included, when the chat is exited or archived. Observed:

- Claude Code with Remote Control: the live session locks its worktree, so
  `git worktree remove` refuses it; on exit a clean one is removed, ignored files
  included.
- Antigravity CLI: the chat can remove its own worktree, and then cannot run any further
  command.

Archiving a Remote Control chat from the web or the mobile app was not tried.

## Answer

A short message in the developer's language:

1. How much space came back: the difference `df` shows. Other chats write to the same
   disk, so when it cannot be yours, give the `du` size.
2. What was kept, with links that open: a Markdown link with a `file://` absolute path for
   each report and folder.
3. What stayed and why: the questions of step 3, what another chat made or you could not
   tell apart, a stand left running.
4. That the chat can be archived, or what has to be answered first.

Add a last line `Suggestions:` only when this run showed friction, as
[`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
says.
