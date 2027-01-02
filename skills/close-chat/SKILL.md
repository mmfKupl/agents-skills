---
name: close-chat
description: "Before this chat is archived, free what it took on this machine: its worktrees, dependencies, builds, temporary files, dev stands and background processes. Reports and everything else needed to review its work are kept. Use only when the user writes `$close-chat` (or `/close-chat` in Claude Code and Antigravity): a request to clean up, or a finished task, does not select it."
---

# Close Chat

The developer is about to archive this chat. Free what it took on this machine and keep
what somebody needs to review its work later. The command is the permission to delete:
ask only when work still goes on, or when something exists nowhere else.

Go on only when the developer wrote `/close-chat` or `$close-chat` to run it. A request to
clean up, a finished task, archiving, or a question about the command or a quote of it is
not that: remove nothing and say that the command does it.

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

- a run of this chat that has not ended: its `run.yaml` says `waiting`,
  `needs_user_input`, or `running` with a `pid` that `ps -p <pid>` still finds. Only read
  the file: `agent-dev status` on a run whose process is gone marks it stopped and
  releases its stands at once;
- a background agent, job or command of this chat that still does work. A server or a
  watcher left running is not work: it goes in step 4;
- a pull request this chat opened or pushed whose checks still run
  (`gh pr checks <number> -R <owner>/<repository>`).

When there is one, remove nothing: say what goes on and ask whether to wait or to stop
it. A run is stopped with `agent-dev stop <run folder>` (`agent-review` or
`agent-brainstorm`, by the `skill` in its `run.yaml`), a background task with the host's
own stop.

## 2. Move what must be reviewable

Reports, Scopes, contracts, findings, run folders with their records (also
`/tmp/codex-agent-run-*`), logs of checks, videos, screenshots, notes and this chat's
transcript are kept.

What of this lives only in a folder that goes away (a worktree, also the one you run in,
a `checkout` copy, a temporary folder) is moved first. That includes what git ignores,
such as `front/tmp` or `.agent-reports/`: `git worktree remove` deletes ignored files
without a word. `git -C <folder> status --short --ignored` shows them; look inside a
folder it lists as one line.

Move it to `.agent-reports/close-chat-<date>-<folder name>/` of a checkout that stays:
the repository's main checkout, the first entry of `git -C <folder> worktree list`. A
clone lists only itself: take the main checkout on this machine of the repository it was
cloned from. Keep the file's path from the folder's root, and overwrite nothing (`mv -n`;
when that folder is already there, add `-2`). Then fix the paths in the kept reports and
notes that point at a moved file. When there is no such checkout, as for a chat that
worked in no repository, the files stay where they are, and so does their folder.

## 3. Find work that exists nowhere else

Check every worktree and clone before it goes:

- Uncommitted and untracked files. Plain leftovers are what a command makes again, an
  unchanged copy of a file of the main checkout, and the probes and edits in a run's
  disposable `checkout` copy. Anything else is work.
- Commits: `git -C <folder> fetch --all --prune`, then
  `git -C <folder> log --oneline HEAD --not --remotes` (`HEAD --branches` for a clone).
  When a remote cannot be fetched, what it held proves nothing: name only the others, as
  `--remotes=<remote>`. A squash merge leaves merged commits in that list: get the head of
  the merged pull request
  (`gh pr list -R <owner>/<repository> --state merged --head <branch> --json number,headRefOid`,
  then `git -C <folder> fetch origin pull/<number>/head`) and add it after `--remotes`.
  What is still listed, such as a commit added after the merge, is held nowhere.
- A stash this chat made (`git -C <folder> stash list`). Never drop one without a yes.

A folder with such work stays until the developer answers; its dependencies and builds may
still go. Name the files, commits and stashes, and ask.

## 4. Remove

Note the free space first (`df -k <folder>`) and the size of what goes (`du -shc`).

Another worktree may link into yours: runs link `node_modules` and `front/dist` from a
sibling. Before a worktree, its dependencies or its builds go, look through the other
worktrees of its repository (`git -C <folder> worktree list`):
`find <other worktree> -maxdepth 4 -type l -lname '<folder>/*'`. When a folder that stays
has such a link, what it points to stays, with the worktree around it; name it.

1. Stop the background processes and tasks this chat started.
2. Release each stand this chat or its runs hold. `agent-projects stand list` shows only
   the first holder of a stand: read `~/agent-projects/stands.yaml`, where `holders` (the
   stand's own `id` when that list is empty) names each chat's `id`, its `worktree` and its
   `run`. Yours have this chat's id, or the folder of one of its runs as `run`.
   `agent-projects stand done --cwd <worktree of your holder>` removes the stand's
   containers and volumes; when a holder in another folder still runs, it only lets go of
   yours, and the folder in the stand's `worktree` stays, with its dependencies. When a
   holder that is not yours has that same `worktree`, such as a main checkout, do not run
   it, since it ends the stand for both: leave the stand and name it. `--name <name>`
   ignores every holder: use it only when all of them are yours and the worktree is gone.
3. Remove your worktrees and `checkout` copies:
   `git -C <main checkout> worktree remove <path>`, or `rm -rf` for a clone or a plain
   folder. `--force` is only for a worktree whose every remaining file you found to be a
   leftover. A locked worktree stays while the process named in the lock runs, or when you
   cannot tell.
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
   disk, so when it cannot be yours, give the `du` size as "at most": a file hard-linked
   from a folder that stays, as runs copy dependencies, frees nothing.
2. What was kept, with links that open: a Markdown link with a `file://` absolute path for
   each report and folder.
3. What stayed and why: the questions of step 3, what another chat made or you could not
   tell apart, a stand left running.
4. That the chat can be archived, or what has to be answered first.

Add a last line `Suggestions:` only when this run showed friction, as
[`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
says.
