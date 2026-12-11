---
name: project-remove
description: "Remove one project from this machine: stop it, then delete all the machine keeps for it, its folder with reports and runs, the worktrees of its runs, its events, and the ticket records no other project shares. Without a project it takes the one this chat manages. Asks once before deleting. Use only when the user writes `$project-remove` (or `/project-remove` in Claude Code and Antigravity)."
---

# Project Remove

At entry in an interactive chat, run `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check project-remove`; if `fit != ok`, show its one-line `message` once in your reply without stopping work.

`$project-remove <project>` removes a project from this machine as if it had never been
made here. The tracker, the pull requests, and the repository's branches stay as they
are: they are the team's, not this machine's.

## Which project

The first word after the command is the project. Without it, run
`agent-projects project list`: take the project it gives as `this_chat`, the one this
chat manages; else, with one project, take it; with several, ask which one.

`agent-projects` is `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects`,
else the one on `PATH`. When neither is there, say so and stop.

## Ask once

Removing cannot be undone, so ask once before it, in one message, with what goes. Read
it from `agent-projects project show <project>` and
`agent-projects status --project <project>`:

- the project's folder, with how many reports it holds;
- the runs that go now, by ticket and step, which end without a report;
- the tickets whose history goes, and those that stay because another project or a
  chat still has them;
- that the worktrees of its runs go, except one with changes that are not committed.

Offer `$project-stop <project>` as the way that keeps the files. Remove only on a clear
yes in the next message. When the developer's command already says to delete without
asking, such as "без вопросов", ask nothing.

## Remove

Run `agent-projects project remove <project>`. It stops the project as
`$project-stop` does, removes the worktrees of its runs, drops its events and what the
watching service remembers of it, removes it from each ticket's record and deletes the
records it alone had, and deletes the project's folder. When Claude Code keeps the
project's chat as a background chat, it also stops that chat after 90 seconds and takes
it off Claude Code's list, as the answer's `chat` line says: without that the chat came
back in the sidebar each time Claude Code's service restarted. The conversation's file
stays.

Then the sidebar, best effort: in the Claude desktop app, when
`mcp__ccd_sidebar__list_sections` shows a section named after the project, delete it
with `mcp__ccd_sidebar__delete_section`; the chats in it stay. Elsewhere skip it. Stop
or delete no chat yourself: the command stops the project's own background chat, and
any other chat is the developer's to archive.

## Output

In the developer's language, two lines:

1. What was removed: the project, the runs ended, how many worktrees went and which
   stayed and why, the tickets whose records went and those kept; then whether the
   project chat stops by itself (the `chat` line) or is still there to archive. For example: "**billing** удалён: остановлен запуск
   UIB-6806 develop, удалено 4 worktree, один остался, в нём есть незакоммиченные
   изменения (`…/uib-6806-develop-12`), записи UIB-6788 и UIB-6806 удалены, UIB-6809
   осталась у проекта other. Чат проекта не трогал, его можно архивировать."
2. `Suggestions:` what this run showed could be better in this skill or in
   `agent-projects`, as
   [`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
   says, or `none`.
