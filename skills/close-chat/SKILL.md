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
- The runs it started. They name it in `parent_chat`. Its id is the first of these that is
  set: `ANTIGRAVITY_CONVERSATION_ID` (Antigravity), `CODEX_THREAD_ID` (Codex),
  `CLAUDE_CODE_SESSION_ID` (Claude Code), since a chat of the first two started from a
  Claude terminal has Claude's too. An empty or `unknown` id claims no run and no stand.

  ```bash
  find ~/agent-projects -maxdepth 5 -name run.yaml -exec grep -Fxl "parent_chat: <id>" {} +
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
own stop. Stopping a run also releases stands. Before you offer it, look in
`~/agent-projects/stands.yaml` for every stand that names one of the `stand_dirs` of the
run, or of a run inside it, as its `worktree` or a holder's `worktree`, or names such a
run's folder as a holder's `run`. When another chat holds one of them, or one has a
`deferred_ephemeral_worktree`, offer only to wait.

## 2. Decide what stays

Move and remove nothing before this.

- A main checkout, or a folder others work in, keeps its dependencies, builds, caches and
  reports.
- A folder a stand runs from (the stand's `worktree` in `~/agent-projects/stands.yaml`)
  stays untouched, dependencies and builds included, when another chat is among its
  `holders` (the stand's own `id` when that list is empty), also after your `stand done`
  only lets go of yours.
- A locked worktree stays while the process named in the lock runs, or when you cannot
  tell.
- A clone may have worktrees of its own (`git -C <clone> worktree list`): remove yours
  first, and keep the clone while any other is left.
- What something outside links to stays, with the worktree around it: runs and temporary
  copies link `node_modules` and `front/dist` from a sibling. For each folder you would
  remove or empty, written as `pwd -P` prints it, this follows every link step by step and
  prints the steps that land in it:

  ```bash
  find <its repository's other worktrees> /tmp ~/agent-projects \( -type d -name node_modules -o -path <folder> \) -prune -o -type l -exec sh -c 'for l; do [ -e "$l" ] || continue; while [ -L "$l" ]; do t=$(readlink "$l"); l=$(cd "${l%/*}" && cd "$(dirname "$t")" && pwd -P)/$(basename "$t"); echo "$l"; done; done' _ {} + 2>/dev/null | grep -E "^<folder>(/|$)"
  ```

  Add `-o -path` for every other folder that goes: its links do not count.
- Work that exists nowhere else, in a worktree or clone:
  - Uncommitted and untracked files. Plain leftovers are what a command makes again, an
    unchanged copy of a file of the main checkout, and the probes and edits in a run's
    disposable `checkout` copy. A report, log, video, screenshot or note there is no
    leftover: step 3 moves it. Anything else is work.
  - Commits. For each remote, `git -C <folder> fetch --prune <remote>
    "+refs/heads/*:refs/remotes/<remote>/*"` drops the branches it no longer has, which
    `fetch --all` can miss. Then `git -C <folder> log --oneline HEAD --not --remotes`. For a
    clone, add `"+refs/tags/*:refs/remotes/<remote>/tags/*"` to that fetch, so that what a
    tag of the remote holds is not listed, and run
    `git -C <folder> log --oneline HEAD --branches --tags --not --remotes`.
    When a remote cannot be fetched, what it held proves nothing: name only the others,
    as `--remotes=<remote>`. A squash merge leaves merged commits in that list: get the
    head of the merged pull request
    (`gh pr list -R <owner>/<repository> --state merged --head <branch> --json number,headRefOid`,
    then `git -C <folder> fetch origin pull/<number>/head`) and add it after
    `--remotes`. What is still listed, such as a commit added after the merge, is held
    nowhere.
  - A stash this chat made (`git -C <folder> stash list`). Never drop one without a yes.

A folder with such work stays until the developer answers; its dependencies and builds may
still go. Name the files, commits and stashes, and ask.

Claude Code, in a chat with its own worktree, refuses `git -C <folder>` into another
worktree or clone. Do not get around that with a script. From your own worktree, the fetch
above, `git worktree list --porcelain`, `git stash list` and
`git log <its branch or head> --not --remotes` answer for its worktrees. What you cannot
check, such as a clone's commits, stays: name it.

## 3. Move what must be reviewable

Reports, Scopes, contracts, findings, run folders with their records (also
`/tmp/codex-agent-run-*`), logs of checks, videos, screenshots, notes and this chat's
transcript are kept.

What of this lives only in a folder that goes away (a worktree or clone you remove, your
own worktree, a temporary folder) is moved first. From a worktree or clone, move ignored
files, such as `front/tmp`, and what lies in `.agent-reports/`; from your own worktree and
a run's `checkout` copy, also untracked reports, logs, videos, screenshots and notes that
are not ignored. Never move a tracked or staged file.
`git -C <folder> status --short --ignored` shows the ignored (`!!`) and untracked (`??`)
ones; look inside a folder it lists as one line. `git worktree remove` deletes ignored
files without a word. Where `git -C` is refused, find them with `find` and copy them
(`cp -n`) instead, tracked or not: a folder git then refuses to remove stays whole.

Move them to `.agent-reports/close-chat-<date>-<folder name>/` of a checkout that stays:
the repository's main checkout, the first entry of `git worktree list` there; for a clone,
the main checkout on this machine of the repository it was cloned from. Keep the file's
path from the folder's root, and overwrite nothing (`-n`; when that folder is already
there, add `-2`). Then fix the paths in the kept reports and notes that point at a moved
file. When there is no such checkout, as for a chat that worked in no repository, the files
stay where they are, and so does their folder.

## 4. Remove

Note the free space first (`df -k <folder>`) and the size of what goes:
`find <what goes> -type f -links 1 -exec du -k {} + | awk '{s+=$1} END {print s+0 " KB"}'`
(a file with more links, as runs copy dependencies, can stay on disk).

1. Stop the background processes and tasks this chat started.
2. Release each stand this chat or its runs hold. `agent-projects stand list` shows only
   the first holder of a stand: read `~/agent-projects/stands.yaml`, where `holders` (the
   stand's own `id` when that list is empty) names each chat's `id`, its `worktree` and its
   `run`. Yours have this chat's id, or the folder of one of its runs as `run`.
   `agent-projects stand done --cwd <worktree of your holder>` removes the stand's
   containers and volumes; when a holder in another folder still runs it, it only lets go
   of yours. Read the file right before each `stand done`, and leave the stand and name it
   when:
   - a holder that is not yours has that same `worktree`, such as a main checkout: the
     command ends the stand for both;
   - another chat holds it and its `state` is not `running`: it is removed for both;
   - its `deferred_ephemeral_worktree.copy` is a folder that stays: the last holder's
     `stand done` deletes it.

   `--name <name>` ignores every holder: use it only when all of them are yours and the
   worktree is gone.
3. Remove your worktrees and `checkout` copies that step 2 does not keep:
   `git -C <main checkout> worktree remove <path>`, or `rm -rf` for a clone or a plain
   folder. `--force` is only for a worktree whose every remaining file you found to be a
   leftover. Where `git -C` is refused, run `git worktree remove <path>` in your own
   worktree, never `--force`: when it refuses changed or untracked files, `<path>` stays,
   step 4.4 applies to it, and the answer asks about it.
4. In a worktree of yours that stays, remove the installed dependencies, builds and caches
   that step 2 does not keep, by their names. Never `git clean -X`: reports and env files
   are ignored too. Of a `node_modules` that is a symlink, remove the link
   (`rm node_modules`), not what it points to.
5. Remove the temporary folders and scratch files this chat made.

The run folders stay; only their `checkout` copies and worktrees go. Local and remote
branches stay.

### The folder you run in

Never remove it or unlock it. When it is a worktree made for this chat, remove what is
heavy and rebuildable in it and move what must be reviewable out of it (step 3): the host
can delete this folder, ignored files included, when the chat is exited or archived. What
another chat's stand or link uses there stays, and the chat is not to be archived yet.
Observed:

- Claude Code with Remote Control: the live session locks its worktree, so
  `git worktree remove` refuses it; on exit a clean one is removed, ignored files
  included.
- Antigravity CLI: the chat can remove its own worktree, and then cannot run any further
  command.

Archiving a Remote Control chat from the web or the mobile app was not tried.

## Answer

A short message in the developer's language:

1. How much space came back: the difference `df` shows. Other chats write to the same
   disk, so when it cannot be yours, give the size step 4 counted for what did go, as
   "at least".
2. What was kept, with links that open: a Markdown link with a `file://` absolute path for
   each report and folder.
3. What stayed and why: the questions of step 2, a folder git refused to remove, what
   another chat made or you could not tell apart, a stand left running.
4. That the chat can be archived, or what has to happen first: an answer to step 2, or
   another chat finishing with this chat's worktree.

Add a last line `Suggestions:` only when this run showed friction, as
[`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
says.
