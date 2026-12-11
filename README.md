# Agents Skills

Personal Codex skills and custom agents backup and sync repository.

## Layout

- `skills/` - skill folders that can be copied into `${CODEX_HOME:-$HOME/.codex}/skills`
- `agents/` - custom agent TOML files that can be copied into `${CODEX_HOME:-$HOME/.codex}/agents`
- `agent-runner/` - one-shot supervised Antigravity, Claude Code, and Codex job runner (`agent-runner`), atomic run-manifest companion (`agent-run-manifest`), vendor-agnostic `project-master` manager (`agent-projects`), and stateful Blueprint CLIs (`agent-dev`, `agent-review`, `agent-brainstorm`) with zero-LLM context prefetching and quota-aware multi-vendor routing (`vendor_routing.py`)
- `scripts/install-skills.sh` - install skills, custom agents, and the runner into local Codex
- `scripts/update-machine.sh` - update a machine where project runs go on: skills, roles, and texts at once, agent-runner and trigger changes once nothing runs
- `scripts/vm/` - the VM's Remote Control launcher `claude-rc`, the watching service's drop-in, and `restart-rc.sh`, which restarts Remote Control and its chats with Claude Code's low-memory stop of background commands off and tells each chat to go on
- `scripts/backup-local-skills.sh` - copy local non-system skills and custom agents back into this repository

System skills from `.system` are intentionally not stored here.

## Install on a machine

```bash
git clone git@github.com:mmfKupl/agents-skills.git
cd agents-skills
./scripts/install-skills.sh
```

Use `CODEX_HOME` to install into a non-default Codex home:

```bash
CODEX_HOME=/path/to/.codex ./scripts/install-skills.sh
```

The installer creates a dedicated runner virtual environment at
`${CODEX_HOME:-$HOME/.codex}/tools/agent-runner`. Set `AGENT_RUNNER_PYTHON` when
the preferred Python 3.10+ interpreter is not discoverable as `python3.12`,
`python3.11`, `python3.10`, or `python3`.

## Install into Claude Code

```bash
./scripts/install-claude.sh
```

- Symlinks every skill into `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills`, so `git pull` updates them.
- Generates Claude Code subagents in `~/.claude/agents/` from `agents/*.toml`
  (`scripts/codex_agents_to_claude.py`). Read-only roles get read-only tools.
  Re-run the script after changing a TOML file.
- Adds a `UserPromptSubmit` hook to `~/.claude/settings.json` that reminds every chat to apply
  the `chat-title` skill (`scripts/hooks/chat-title-reminder.sh`). Claude Code otherwise applies
  that skill only when the model thinks a task needs it. The hook also repeats two of the
  global rules, to check before answering and to write Russian with the developers' words:
  it is the only text that reaches a chat that was already running when a rule was added.
  `agent-runner` jobs set `AGENT_RUNNER_JOB`, so the hook stays silent in them.
- Links `global/AGENTS.md` as `~/.claude/CLAUDE.md` (and `install-skills.sh` copies it to
  `~/.codex/AGENTS.md`): check serious, non-trivial answers against code, docs, or reliable
  sources instead of answering from memory. The same hook repeats it on every prompt. The
  file also says to follow a skill's output format exactly, and how to write answers and
  reports: the result first, plain words, a before and after example, and questions for the
  developer in the visible text. An existing non-empty file of your own is kept, with a
  warning.
- `develop-task`, `review-task`, `brainstorm-task`, `triage-review`, `ui-mockup`, `trim-diff`,
  `project-master`, and `project-scope` read
  `skills/develop-task/references/claude-code.md` when they run in Claude Code. It maps
  `$skill` to `/skill`, and Haiku/Sonnet/Opus/Fable to `haiku`/`sonnet`/`opus`/`fable`. `develop-task` uses `agent-runner` by default here too,
  starting `claude -p` for Claude models; asking for subagents ("используй сабагентов") switches it to
  Claude subagents. This needs `install-skills.sh` as well, which installs the runner and role files.
- Every skill except `chat-title` and `ticket-title` ends its report with `Suggestions`: what
  the run showed could be better in the skill itself, the repository's instructions, or its
  checks. A skill with a report template has the section last, with `none` when there is
  nothing; a skill that only answers adds a `Suggestions:` line when there is something. The
  rules are in `skills/develop-task/references/suggestions.md`.
- `develop-task` runs every job on the vendor that hosts the chat: Claude in Claude Code, GPT in
  Codex. Only the user's words send the run elsewhere: "матрица Codex" moves every job to that
  vendor, and "с кросс-ревью" sends postflight and diagnosis to the other vendor. Both
  directions go through `agent-runner`, which starts `claude -p` for `claude-*` models, so
  those modes need both CLIs signed in and the runner installed by `install-skills.sh`. Set `AGENT_RUNNER_CLAUDE_BIN` when `claude` is
  not on `PATH`.

## Back up local skills into this repo

```bash
./scripts/backup-local-skills.sh
git status
git add README.md agents planning scripts skills
git commit -m "chore: update personal skills"
git push
```

`backup-local-skills.sh` copies only immediate local skill directories that contain `SKILL.md`. It skips `.system`.
It also skips Codex-managed or superseded skills that should not be backed up here, currently `linear` and `develop-loop`.
It also copies custom agents from `${CODEX_HOME:-$HOME/.codex}/agents/*.toml`.

`install-skills.sh` removes the superseded local `develop-loop` skill before installing, because `develop-task` fully replaces it.

## Current development workflow bundle

Skills:

- `chat-title` - one title format for every chat: `<status> <type>: <ticket> <description>`.
- `ticket-title` - one title format for tracker tickets: `<Type>: <clear title>`. Not in UI Bakery, whose own `linear-issue-writing` skill names tickets.
- `visual-evidence` - video, screenshots, API logs, Playwright assertions, and Storybook links that show a change working, posted where the developer sees them; points to `ui-mockup` for mockups before code.
- `ui-mockup` - quick throwaway UI mockups in a disposable detached worktree (narrowed Storybook by default, local app stand fallback), recording screenshots and video of 1–3 variants or interactions via Playwright + HMR, delivered directly in chat or embedded into a `brainstorm-task` plan, with automatic server/stand teardown and shared-VM memory reservation (`agent-projects stand take storybook`).
- `brainstorm-task` - repository-grounded Spike, Bounded, or Architectural discovery with proportionate approval and optional delivery-slice contracts. Produces a condensed 6-section answer-first report in chat and the canonical scope under `.agent-reports/`. Runs in autopilot by default (`interactive` or "с вопросами" asks questions), using `approach-planner` as a blind challenger, `test-review` and `code-simplicity-review` where justified, and explicit `Assumptions` + `+1/+2 (Skipped by default)` for developer confirmation.
- `develop-task` - single-writer repository implementation workflow across Claude, Antigravity, and Codex: adaptive model routing and ceilings, optional `approach-planner` (for `Deep`/`Critical` Rev 1 without a fresh Scope or true `replan`), live `implementation-worker` session reuse via `--resume-job` (<200k context), deterministic `agent-projects verify-diff` (diff sizing, base sync, commitlint, chunked `lint:ts` with 6 GB heap, strict `tsc`), conditional Reduction Pass (`>80` prod lines or `>3` prod files), blind Final Review (paired cross-vendor with 15% usage-reserve protection), and compact `$develop-task draft` mode for quick prototypes.
- `post-findings` - posts what a review asks the author to do, its findings and its simpler code and tests, as one comment on the ticket (or on the pull request when there is no ticket). The title of each finding and why it matters stay visible; what happens, where, the proof, and the fix direction are folded under it, and all of simpler code and tests is one fold, with Linear's `+++` or GitHub's `<details>`. It posts only on the developer's command and changes nothing else.
- `post-findings-return` - does what `post-findings` does and then returns the ticket to whoever did the work: once the comment is posted, it assigns the ticket to the person the developer names, else the pull request's author, else the previous assignee, and moves it to the team's in-progress status. It asks when that person is unknown or the review found nothing.
- `approve-merge-return` - accepts a reviewed change in one command: approves the ticket's pull request, merges it with a squash, and gives the ticket back to whoever did the work in the team's done status. It stops with nothing changed when the pull request is a draft, has conflicts, or a required check is red or running, and asks once when the head is not the commit the last review read or that review was not ready. It never turns on auto-merge and never merges past the repository's rules.
- `post-scope` - posts the scope that `brainstorm-task` made to its ticket. In UI Bakery the whole scope, in English, becomes the ticket's Linear document `Scope`, and the description is fitted to the team's Problem, Solution, Scope and decisions format with a link to it, keeping the status line, media, and chat link; elsewhere it replaces the description's `Scope` section. It never creates a ticket or changes its status.
- `cross-agent` - lets a chat call the other agent: Antigravity (Google's `agy` command line with Gemini 4 Neon and Hydrogen) from Claude Code, Codex when the request names it, and Claude from the others. Alone, it is a second opinion or an independent review; named together with `develop-task`, `review-task`, `brainstorm-task`, or `trim-diff`, their reviews run on the other agent while the code is written by the chat's own agent. In the Claude app, write the text first: `UIB-123 /develop-task /cross-agent`.
- `cross-review` - reviews a ticket, a pull request, or a diff twice at once, by Claude and by Antigravity (Codex when asked), as two independent reviews, and then gives the chat's own analysis of the two. In a project chat they run as one pair that the board shows a line per review, the worse verdict first.
- `trim-diff` - shrinks an existing diff: a fresh reviewer traces every hunk and test to a requirement and the unjustified parts are removed. `develop-task` runs the same step as its conditional Reduction Pass.
- `review-task` - deep read-only audit workflow for already implemented tasks, with `code-simplicity-review`, `test-review`, `finding-verifier` (in disposable `--ephemeral-copy` worktrees), validation reuse, focused checks, and runtime/preview probes.
- `triage-review` - compact read-only triage of PR and ticket review comments against actual code, tests, and original `Scope`: sorts feedback into `Точно править`, `Спорно / на твоё решение` (with evidence and ready-to-post decline replies), and `Уже неактуально` before delegating fixes to `develop-task`.
- `project-master` - one chat that manages a project: takes a ticket, decides whether it needs a review, a plan, or development, and starts that workflow as a run of its own, out of the sidebar, whose chat can be opened afterwards; answers where each task stands. It keeps projects, ticket history, and reports in `~/agent-projects` through the `agent-projects` command, shared by every chat and host on the machine. It can also watch Linear: a trigger file such as `skills/project-master/triggers/my-review.yaml` says which change starts which workflow, a service (`agent-projects watch install`) reads Linear every two minutes with no model, and `agent-projects pause` stops all of it. Requirements and the build plan are in `planning/project-master.md`; the watching reads status changes, Linear comments, and pull request reviews, and a cheap check sorts a comment before anything starts. Ready triggers: `my review` and `my progress`.
- `project-trigger` - shows the triggers a machine has in plain words, writes a new trigger from the developer's words or changes one, checks it with `agent-projects trigger check`, and saves it to this repository so that it moves between machines. The format is in `skills/project-master/references/triggers.md`.
- `project-stop` - stops one project on the machine: `agent-projects project stop` turns off its triggers, drops the events that wait, and ends its runs and checks with every process they started; its files stay, and `$project-stop <project> start` turns the triggers on again.
- `project-remove` - stops a project and, after one question, deletes all the machine keeps for it: its folder with reports and runs, the worktrees of its runs, its events, and the ticket records no other project shares. The tracker, pull requests, and branches stay.
- `project-scope` - wrapper that runs one workflow as part of a project, `$project-scope <project> <command>`: files its report into the project, records the ticket's history, and tells the project chat. `review-task`, `brainstorm-task`, and `develop-task` also record which chat works on a ticket when the folder exists.

Personal skills (in `skills-personal/`, installed only with `--personal`):
- `pdf-analysis-images` - renders missing PDF page images and thumbnails for the personal medical archive on macOS.

Custom agents (7 active roles — 6 core + `project-check`):

- `implementation-worker` - single-writer product-code and test implementation agent (supports live `--resume-job` continuation inside one contract revision while context <200k).
- `approach-planner` - read-only technical planner and repository/best-practice challenger for brainstorm discovery, Two Plans, and `Deep`/`Critical` Rev 1 planning without a fresh Scope.
- `code-simplicity-review` - reduction reviewer: traces every hunk and test in a diff to a requirement and returns an exact cut list; runs as `develop-task`'s conditional Reduction Pass, inside `review-task`, and inside `trim-diff`.
- `test-review` - focused test strategy and validation review.
- `finding-verifier` - tries to disprove each finding of a review by running a temporary test or probe in a disposable `--ephemeral-copy` worktree; `review-task` starts it before a finding reaches the report.
- `diagnosis-review` - read-only root-cause analysis after an attempted fix leaves the same failure unresolved.
- `project-check` - read-only classifier that sorts one tracker event into one outcome of a project trigger, on the cheapest tier (`T1`); it runs before a trigger starts anything.
