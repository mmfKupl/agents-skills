---
name: brainstorm-task
description: Create or revise a repository-grounded engineering scope or feasibility recommendation from notes, an idea, or a spec. Runs without questions by default (autopilot); `interactive` or "с вопросами" asks the developer. Use only when the user explicitly writes `$brainstorm-task` (or `/brainstorm-task` in Claude Code and Antigravity).
---

# Brainstorm Task

The skill has two results, the first more important than the second:

1. An explanation the developer understands on the first read: how it works today, what
   is wrong, how it will work, what has to be done and why this way. It is the report.
2. A Scope that develop-task builds from: requirements, validation and the technical
   approach, in a file under `.agent-reports/`.

It is read-only: no product code, tests, configuration, tickets or external systems
change, and nothing is implemented. The one exception is a throwaway mockup in a
disposable worktree per [`../ui-mockup/SKILL.md`](../ui-mockup/SKILL.md).
`$post-scope` posts the Scope to its ticket.

In Claude Code read [`../develop-task/references/claude-code.md`](../develop-task/references/claude-code.md)
first; in Antigravity read [`../develop-task/references/antigravity.md`](../develop-task/references/antigravity.md).
Keep the chat title per [`../chat-title/SKILL.md`](../chat-title/SKILL.md) with type
`brainstorm`.

## How to run

- **Main-chat model check (interactive chat only — skip if `AGENT_WORKFLOW_INNER=1` or `AGENT_RUNNER_HEADLESS_CHAT=1`):** run `${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects model-check brainstorm-task` once at entry, before `start`; if `fit != ok`, show its one-line `message` and stop before anything else: ask the developer whether to go on with this model or to wait while they switch it, and do nothing more until they answer. An answer they gave earlier in this chat stands, and after a switch the check runs again. The first packet of the run repeats the line; do not ask twice.

```bash
agent-brainstorm start <ticket | topic> --workspace <repo> \
  [--size small|standard|hard] [--mode autopilot|interactive] \
  [--vendor claude|gemini|codex] [--tier-ceiling T2|T3|T4] \
  [--request-file <the request word for word>] [--notes-file <notes>]
agent-brainstorm next <run folder>     # after writing what a chat step asked for
agent-brainstorm next <run folder> --answer "<text>" | --answer-file <file>          # after the developer's reply
agent-brainstorm next <run folder> --chat-decision "<text>" | --chat-decision-file <file>   # chat's own decision (autopilot only)
agent-brainstorm status <run folder>   # each step, its state, tier and usage
```

The target is a ticket (or a topic when there is no ticket), never a pull request. A bare
number the developer writes is a ticket number, never a pull request: add the repository's
ticket prefix from the repository's own skill or this skill's reference for it (or the
repository reference in `../develop-task/references/`), and ask only when no prefix is
known.

`start` and `next` run until a chat step, print its packet and exit 0; write the
artifacts it names, then run `agent-brainstorm next`. Exit 3 means the run stopped with a
question under `Needs from you` in the run's `report.md`. `agent-brainstorm` accepts
`--chat-decision` / `--chat-decision-file` in `autopilot` and refuses it in `interactive`,
where the developer asked for the questions. In `autopilot`, decide by yourself when one
option meets every written requirement of the ticket and the Scope and its cost is small —
or when this chat repaired an environment failure without changing the task (for example, a
missing file of the tooling) — pass it with `--chat-decision` (or `--chat-decision-file`),
tell the developer in your next message, and list every such decision under
`### Needs from you` starting with `Decided without you:`. Ask the developer and continue
with `--answer` / `--answer-file` in `interactive` mode, or when requirements contradict
each other, when the choice is costly, or when it changes what the ticket asks for. Never
use `--answer` for this chat's own decision, and never put a design question to the
developer while the run is still working on the step that will answer it. A run started
before this change continues on its older version, which does not know `--chat-decision`;
there the chat asks the developer as before. Exit 1 means it failed; `status` shows where.

Modes: `autopilot` is the default and asks nothing; the Scope it returns still waits for
the developer's word before develop-task builds it, except when develop-task itself
started this run for a ticket without a Scope: it goes on by itself. `interactive` (`$brainstorm-task
interactive`, "с вопросами", "спрашивай меня", "давай обсудим") asks the developer each
decision.

Sizes, from the request and the code it touches:

- `small`: a feasibility question or one obvious change; no blind approaches and no
  challenge.
- `standard`: the default; a reader on another vendor plans blind from the goal, and
  another tries to build develop-task's contract from the Scope alone.
- `hard`: a new subsystem, a material restructuring or several consequential interfaces;
  the blind planner works harder.

## What the chat does

- **goal**: the goal as an outcome with no mechanism, the class of the problem, and
  sibling tickets (`goal.md`).
- **research**: how it works today, the repository's own pattern and general practice,
  and whether a visual choice is open (`research.md`).
- **mockup** (only when research says `Visual choice: yes`): variants per
  [`../ui-mockup/SKILL.md`](../ui-mockup/SKILL.md) (`mockup.md`).
- **scope**: the canonical Scope with its header (`scope.md`); the run files it under
  `.agent-reports/<date>-<ticket or slug>-scope.md`, where develop-task and `$post-scope`
  find it.
- **approve**: close every guess the challenge left, then decide (autopilot) or ask
  (interactive) what stays open (`approve.yaml`).
- **report**: the report below (`report.md`); the run copies it next to the Scope as
  `...-brainstorm.md`. Then give the report in the chat.

Every packet names the files to read. A question with no Scope still ends with a report:
the Verdict says what was found and recommended. Revising an existing Scope and cutting
a task into slices follow [`references/revision-and-slices.md`](references/revision-and-slices.md).
Every text the developer reads follows [`references/explaining.md`](references/explaining.md).
When post-report discussion or `ui-mockup` rounds in this chat change or settle any
requirement, visual choice, or open item after the run ends, update the filed
`.agent-reports/...-scope.md` (and `run.dir/scope.md` if present) in that same turn
before `$post-scope` or `$develop-task` — never promise to update it later. Keep
`Base-SHA:`, `Owning-modules:`, and `Fresh-plan-checked:` valid at the top, and flip
`Fresh-plan-checked: no` if the changes add modules or alter architecture beyond what
`approaches` and `challenge` checked.

## Report

The full template and its rules are in
[`references/report-and-scope.md`](references/report-and-scope.md). The sections, in
this order, with `none` where a section has nothing:

```markdown
### Verdict
<readiness, rough size in production and test lines, clickable Scope link>

### Problem and how it will work
<one real example from today through what breaks to how it will work>

### Why this way
<the problem class, sibling tickets, and the ways the developer would ask about>

### Needs from you
<numbered questions with options and recommendation, and the run's own decisions; or none>

### Suggestions
<workflow/tooling friction from this run per `../develop-task/references/suggestions.md`, or none>
```
