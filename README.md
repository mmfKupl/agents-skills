# Agents Skills

Personal Codex skills and custom agents backup and sync repository.

## Layout

- `skills/` - skill folders that can be copied into `${CODEX_HOME:-$HOME/.codex}/skills`
- `agents/` - custom agent TOML files that can be copied into `${CODEX_HOME:-$HOME/.codex}/agents`
- `agent-runner/` - one-shot supervised Codex or Claude Code job runner and atomic run-manifest companion used by `develop-task`, the `agent-projects` command that keeps projects, ticket records, and reports for `project-master`, and `agent-run-manifest chat`, which starts or continues a full chat with skills and connections from a script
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
- `develop-task`, `develop-draft`, `review-task`, `brainstorm-task`, `diff-review`, `trim-diff`,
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
- `visual-evidence` - video, screenshots, API logs, and Storybook links that show a change working, posted where the developer sees them; a fresh agent inspects every screenshot and video frame for defects before posting; mockups before code for brainstorm and drafts.
- `brainstorm-task` - repository-grounded Spike, Bounded, or Architectural discovery with proportionate approval and optional delivery-slice contracts. The result is a report in the chat that explains the task to a developer who did not do the research, shaped like a review report (what the task is, why, how it will work, verdict, what is needed from the developer, what has to be done, why this way), and the scope itself in a file under `.agent-reports/` that the report links to. By default it runs in autopilot, without questions (`interactive` or "с вопросами" asks them), and other agents answer the interview in the developer's place: the practice reviewers take the technical questions (three for Architectural work, one or two for Bounded, at most one for a Spike, in one batch) and two `developer-stand-in` jobs the product ones, on Opus and Sonnet; they run on this agent's own vendor, and only under `cross-agent` do the pool and one stand-in run on the other vendor. Before the report is sent, a `first-read-check` job reads it with nothing else to go on, and the author fixes what it could not understand.
- `develop-task` - single-writer repository implementation workflow with one Haiku 5.5 / Sonnet 5.5 / Opus 5.5 / Fable 5.2 routing matrix on the chat's vendor, optional cross-vendor Codex/Claude postflight review, cumulative agent-usage handoffs, model ceilings on one ladder for GPT and Claude models, mandatory preflight/postflight gates with a Reduction Pass between them, a full `review-task` in fresh sessions at the end (Final Review: two reviewers on different models read the change independently, everything they find that needs no decision of the developer is fixed in one round, and a second full review runs only when that round changed production logic; nothing is fixed after it; skipped for a Fast change), questions that do not stop the work and a Follow-ups list in place of asking leave for actions outside the change, supervised runner jobs by default, an explicit direct-subagent fallback, focused validation, logical commits, and draft PR creation.
- `develop-draft` - quick working prototypes with the same model tiers and direct subagents in Codex and Claude Code. Fast changes skip agent preflight; every change gets independent final review. Validation has a small shared budget, allows one relevant existing quick test, and omits new tests and CI waits by default. Delivery defaults to a draft PR linked to the known ticket, with local-only delivery on request. Invoke as `$develop-draft` or `/develop-draft` in Claude Code.
- `diff-review` - independent fresh diff review for local changes.
- `post-findings` - posts what a review asks the author to do, its findings and its simpler code and tests, as one comment on the ticket (or on the pull request when there is no ticket). The title of each finding and why it matters stay visible; what happens, where, the proof, and the fix direction are folded under it, and all of simpler code and tests is one fold, with Linear's `+++` or GitHub's `<details>`. It posts only on the developer's command and changes nothing else.
- `post-findings-return` - does what `post-findings` does and then returns the ticket to whoever did the work: once the comment is posted, it assigns the ticket to the person the developer names, else the pull request's author, else the previous assignee, and moves it to the team's in-progress status. It asks when that person is unknown or the review found nothing.
- `approve-merge-return` - accepts a reviewed change in one command: approves the ticket's pull request, merges it with a squash, and gives the ticket back to whoever did the work in the team's done status. It stops with nothing changed when the pull request is a draft, has conflicts, or a required check is red or running, and asks once when the head is not the commit the last review read or that review was not ready. It never turns on auto-merge and never merges past the repository's rules.
- `post-scope` - posts the scope that `brainstorm-task` made to its ticket. In UI Bakery the whole scope, in English, becomes the ticket's Linear document `Scope`, and the description is fitted to the team's Problem, Solution, Scope and decisions format with a link to it, keeping the status line, media, and chat link; elsewhere it replaces the description's `Scope` section. It never creates a ticket or changes its status.
- `cross-agent` - lets a chat call the other agent: Antigravity (Google's `agy` command line with Gemini 4 Neon and Hydrogen) from Claude Code, Codex when the request names it, and Claude from the others. Alone, it is a second opinion or an independent review; named together with `develop-task`, `review-task`, `develop-draft`, or `trim-diff`, their reviews run on the other agent while the code is written by the chat's own agent. In the Claude app, write the text first: `UIB-123 /develop-task /cross-agent`.
- `cross-review` - reviews a ticket, a pull request, or a diff twice at once, by Claude and by Antigravity (Codex when asked), as two independent reviews, and then gives the chat's own analysis of the two. In a project chat they run as one pair that the board shows a line per review, the worse verdict first.
- `trim-diff` - shrinks an existing diff: a fresh reviewer traces every hunk and test to a requirement and the unjustified parts are removed. `develop-task` runs the same step as its mandatory Reduction Pass.
- `review-task` - deep audit workflow for already implemented tasks, with specialist review, validation reuse, focused checks, and runtime/preview probes when useful. A large change gets two independent diff passes, and a fresh agent tries to disprove each finding before it is reported; the report opens with what the PR does, why, and how, then the verdict and what is needed from the developer. Every review also starts the reduction reviewer and the test reviewer, and the report has a section of its own, Simpler code and tests, for what the change can lose and what its tests do not prove; that section does not enter the verdict.
- `project-master` - one chat that manages a project: takes a ticket, decides whether it needs a review, a plan, or development, and starts that workflow as a run of its own, out of the sidebar, whose chat can be opened afterwards; answers where each task stands. It keeps projects, ticket history, and reports in `~/agent-projects` through the `agent-projects` command, shared by every chat and both hosts on the machine. It can also watch Linear: a trigger file such as `skills/project-master/triggers/my-review.yaml` says which change starts which workflow, a service (`agent-projects watch install`) reads Linear every two minutes with no model, and `agent-projects pause` stops all of it. Requirements and the build plan are in `planning/project-master.md`; the watching reads status changes, Linear comments, and pull request reviews, and a cheap check sorts a comment before anything starts. Ready triggers: `my review` and `my progress`.
- `project-trigger` - shows the triggers a machine has in plain words, writes a new trigger from the developer's words or changes one, checks it with `agent-projects trigger check`, and saves it to this repository so that it moves between machines. The format is in `skills/project-master/references/triggers.md`.
- `project-stop` - stops one project on the machine: `agent-projects project stop` turns off its triggers, drops the events that wait, and ends its runs and checks with every process they started; its files stay, and `$project-stop <project> start` turns the triggers on again.
- `project-remove` - stops a project and, after one question, deletes all the machine keeps for it: its folder with reports and runs, the worktrees of its runs, its events, and the ticket records no other project shares. The tracker, pull requests, and branches stay.
- `project-scope` - wrapper that runs one workflow as part of a project, `$project-scope <project> <command>`: files its report into the project, records the ticket's history, and tells the project chat. `review-task`, `brainstorm-task`, `develop-task`, and `develop-draft` also record which chat works on a ticket when the folder exists.

Custom agents:

- `implementation-worker` - single-writer product-code and test implementation agent selected after preflight.
- `draft-review` - read-only plan and final code gate for prototypes, without importing the full workflow's test requirements.
- `preflight-review` - read-only pre-implementation gate.
- `approach-planner` - read-only planner for `develop-task`'s Two Plans: when the scope has a Technical approach from `brainstorm-task`, one job plans the task anew from the requirements and another checks the scope's plan against the current code, before preflight.
- `postflight-review` - read-only post-implementation gate.
- `repo-practice-review` - repository practice and local pattern review.
- `best-practice-review` - general engineering best-practice review.
- `test-review` - focused test strategy and validation review.
- `code-simplicity-review` - reduction reviewer: traces every hunk and test in a diff to a requirement and returns an exact cut list; runs as `develop-task`'s mandatory Reduction Pass and inside `trim-diff`.
- `diagnosis-review` - read-only root-cause analysis after an attempted fix leaves the same failure unresolved.
- `visual-review` - read-only inspector of screenshots and video frames against a list of what to expect and a basic checklist; `visual-evidence` starts it before anything is posted.
- `finding-verifier` - tries to disprove each finding of a review by running a temporary test or probe in a disposable copy of the change; `review-task` starts it before a finding reaches the report.
- `project-check` - read-only classifier that sorts one tracker event into one outcome of a project trigger, on the cheapest model; it runs before a trigger starts anything.
- `developer-stand-in` - read-only stand-in for the developer in a brainstorm autopilot: it answers the product questions of the interview as the developer would, from the ticket, its comments, and their past decisions, says what each answer rests on and whether the developer must still see it, and names what the questions missed.
- `first-read-check` - read-only first reader of a report: it gets only the task in one line and the draft, answers the developer's questions from the text alone, and lists what the text does not explain; `brainstorm-task` starts it before its report is sent.
