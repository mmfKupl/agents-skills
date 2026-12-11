---
name: project-stop
description: "Stop one project on this machine: turn off its triggers, drop the events that wait, and end the runs and checks that go, so that nothing of it runs in the background. `$project-stop <project>`, or without a project the one this chat manages; `$project-stop <project> start` turns its triggers on again. Use only when the user writes `$project-stop` (or `/project-stop` in Claude Code and Antigravity)."
---

# Project Stop

At entry in an interactive chat, run `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check project-stop`; if `fit != ok`, show its one-line `message` once in your reply without stopping work.

`$project-stop <project>` stops everything that runs by itself for one project, and
keeps all its files: its reports, its tickets' history, and its worktrees. To remove
those too, the command is `$project-remove`.

The command is the developer's permission to end the project's runs, also those
in the middle of their work: a run that ends this way files no report.

## Which project

The first word after the command is the project. Without it, run
`agent-projects project list`: take the project it gives as `this_chat`, the one this
chat manages; else, with one project, take it; with several, ask which one
and stop nothing. A lone `start` is the subcommand, not a project: `$project-stop start`
turns on the triggers of that same project.

`agent-projects` is `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects`,
else the one on `PATH`. When neither is there, say so and stop.

## Stop

Run `agent-projects project stop <project>`. In one call it:

- turns off every trigger of the project and remembers which were on;
- drops the events that wait, are held, or wait for their check;
- ends each run and check that goes, with every process it started, and releases the
  ticket the run held;
- stops the project's chat after 90 seconds, when Claude Code keeps it as a background
  chat: the answer's `chat` line says so. Its conversation stays, and `start` wakes it.
  Claude Code's own service brought such a chat back online at every restart, so a
  stopped project kept a live chat in the sidebar.

The machine's other projects and the watching service keep going. A dev stand that an
ended run took is stopped by the watching service within a minute, as for any chat
that ended.

## Start again

`$project-stop <project> start` runs `agent-projects project start <project>`: the
triggers that were on before the stop are on again. A trigger starts from that moment
and does not catch up on what came in while it was off. The dropped events do not come
back.

## Output

In the developer's language, two lines:

1. What was stopped: the triggers turned off, the runs ended as ticket and step, and
   how many waiting events were dropped, and that the project chat stops in a minute and a half when the answer has a `chat` line; or that nothing was on. Then how to start it
   again: `/project-stop <project> start`. For example: "**billing** остановлен:
   триггеры `my review`, `my progress` выключены, остановлены запуски UIB-6788 review и
   UIB-6806 develop, снято из очереди 2. Включить снова: `/project-stop billing start`."
2. `Suggestions:` what this run showed could be better in this skill or in
   `agent-projects`, as
   [`../develop-task/references/suggestions.md`](../develop-task/references/suggestions.md)
   says, or `none`.
