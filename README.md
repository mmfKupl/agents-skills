# Agents Skills

Personal agent skills, custom agents, and their runner: backup and sync repository.

## Layout

- `skills/` - skill folders that can be copied into `${CODEX_HOME:-$HOME/.codex}/skills`
- `agents/` - custom agent TOML files that can be copied into `${CODEX_HOME:-$HOME/.codex}/agents`
- `agent-runner/` - one-shot supervised Claude Code, Antigravity and Codex job runner (`agent-runner`), atomic run-manifest companion (`agent-run-manifest`), vendor-agnostic `project-master` manager (`agent-projects`), and the skill scheme interpreter that runs `agent-review`, `agent-dev` and `agent-brainstorm` (see `agent-runner/SCHEMES.md`), with zero-LLM context prefetching and quota-aware multi-vendor routing (`vendor_routing.py`)
- `scripts/install-skills.sh` - install skills, custom agents, and the runner into local Codex
- `scripts/update-machine.sh` - update a machine where project runs go on, at once: the runner is installed as a new version beside the ones in use, a run stays in the version that started it, and a new run starts in the new one
- `scripts/vm/` - the VM's Remote Control launcher `claude-rc` and the watching service's drop-in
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

The runner is installed as versions side by side, so that an update never waits for
the runs that go on:

- `tools/agent-runner/versions/<time>-<commit>/` is one version: the `agent-runner`
  code, the `skills` and the `agents` of that commit. The environment itself holds
  only the dependencies.
- `tools/agent-runner/current` names the version a new run starts in.
- `tools/agent-runner/bin/<command>` is `scripts/agent-launcher.py`. It starts the
  command in the version named by `AGENT_RUNNER_VERSION`, which a run and everything
  it starts pass on, and otherwise in `current`.
- A scheme run writes its version into `run.yaml` (`runner_version`), and `next`,
  `status` and `stop` go on in that version (`agent-runner/installed.py`): the run
  keeps the steps, the texts and the roles it started with. When that version is no
  longer on the machine, the run goes on in `current`; a version stays while it is one
  of the newest 20 or younger than 14 days.
- The installer starts every command with the new version and the new launcher before
  it moves anything, so a version that does not start never replaces one that works.
- A machine that had the runner installed into the environment as a package keeps that
  package until no process from before the first install of versions is left.

What the versions share is not kept apart: the data under `~/agent-projects`, the
dependencies, and the skills that chats read. A change to the format of shared data
must still be readable by the versions that run.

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
  `$skill` to `/skill`, and Haiku/Sonnet/Opus/Fable to `haiku`/`sonnet`/`opus`/`fable`. `develop-task` uses `agent-runner` here too,
  starting `claude -p` for Claude models; there are no native subagents. This needs `install-skills.sh` as well, which installs the runner and role files.
- Every skill except `chat-title` ends its report with `Suggestions`: what
  the run showed could be better in the skill itself, the repository's instructions, or its
  checks. A skill with a report template has the section last, with `none` when there is
  nothing; a skill that only answers adds a `Suggestions:` line when there is something. The
  rules are in `skills/develop-task/references/suggestions.md`.
- The chat and the writer run on the vendor that hosts the chat (the main vendor: Claude in
  Claude Code, Gemini in Antigravity); approaches, challenges, and reviews run on
  the other vendors, Codex among them, with a 15% usage reserve (`agent-runner/SCHEMES.md`, Tiers, vendors, limits).
  Both directions go through `agent-runner`, which starts `claude -p` for `claude-*`
  models, so they need both CLIs signed in (Codex is used when it is installed) and the runner installed by `install-skills.sh`.
  Set `AGENT_RUNNER_CLAUDE_BIN` when `claude` is not on `PATH`.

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
- `close-chat` - run before a chat is archived, on `$close-chat` only: removes what the chat and the runs it started took on the machine (worktrees, dependencies, builds, temporary files, dev stands, background processes), keeps reports, run folders, logs, videos and notes, and asks before anything that exists nowhere else.
- `visual-evidence` - video, screenshots, API logs, Playwright assertions, and Storybook links that show a change working in each of its successful and failing cases, posted where the developer sees them; points to `ui-mockup` for mockups before code.
- `ui-mockup` - quick throwaway UI mockups in a disposable detached worktree (narrowed Storybook by default, local app stand fallback), recording screenshots and video of 1–3 variants or interactions via Playwright + HMR, delivered directly in chat or embedded into a `brainstorm-task` plan, with automatic server/stand teardown and shared-VM memory reservation (`agent-projects stand take storybook`).
- `brainstorm-task` - repository-grounded discovery and scope by its scheme (`skills/brainstorm-task/scheme.yaml`): context, goal, research, approaches by a reader on another vendor, an optional mockup, the Scope, a challenge in which a reader writes the develop-task contract from the Scope alone and lists what it had to guess, then approval. Autopilot by default (`interactive` or "с вопросами" asks questions). Produces a 5-section answer-first report in chat and the scope under `.agent-reports/`.
- `develop-task` - single-writer implementation by its scheme (`skills/develop-task/scheme.yaml`): context, a Scope (made with `brainstorm-task` in the same chat when the ticket has none), the contract, the target branch merged into the worktree, one `implementation-worker` session, the contract's verify commands, commit with hooks, two nested `review-task` runs on two other vendors, a fix of the confirmed P0-P2 defects and cuts, push and PR, then the final check of the pushed head while the pull request's checks run (each fixed finding again, reviews of the fix, a recorded walk of the scenarios and of each successful and failing case on the preview or a local stand, made again when it lacks one), with what it finds in one fix per round and three pushes of code at most, and closeout. Sizes `small`, `standard`, `hard` (a third review on the chat's own vendor), and `draft` (no Scope and no review).
- `post-findings` - posts what a review asks the author to do, its findings and its simpler code and tests, as one comment on the ticket (or on the pull request when there is no ticket). The title of each finding and why it matters stay visible; what happens, where, the proof, and the fix direction are folded under it, and all of simpler code and tests is one fold, with Linear's `+++` or GitHub's `<details>`. It posts only on the developer's command and changes nothing else.
- `post-findings-return` - does what `post-findings` does and then returns the ticket to whoever did the work: once the comment is posted, it assigns the ticket to the person the developer names, else the pull request's author, else the previous assignee, and moves it to the team's in-progress status. It asks when that person is unknown or the review found nothing.
- `approve-merge-return` - accepts a reviewed change in one command: approves the ticket's pull request, merges it with a squash, and gives the ticket back to whoever did the work in the team's done status. It stops with nothing changed when the pull request is a draft, has conflicts, or a required check is red or running, and asks once when the head is not the commit the last review read or that review was not ready. It never turns on auto-merge and never merges past the repository's rules.
- `post-scope` - posts the scope that `brainstorm-task` made to its ticket. In UI Bakery the whole scope, in English, becomes the ticket's Linear document `Scope`, and the description is fitted to the team's Problem, Solution, Scope and decisions format with a link to it, keeping the status line, media, and chat link; elsewhere it replaces the description's `Scope` section. It never changes a ticket's status and never creates a ticket, except one per delivery slice.
- `cross-agent` - lets a chat call the other agent: Antigravity (Google's `agy` command line with Gemini 4 Neon and Gemini Helium) from Claude Code, and Claude from Antigravity. Alone, it is a second opinion or an independent review; named together with `develop-task`, `review-task`, `brainstorm-task`, or `trim-diff`, their reviews run on the other agent while the code is written by the chat's own agent. In the Claude app, write the text first: `UIB-123 /develop-task /cross-agent`.
- `cross-review` - reviews a ticket, a pull request, or a diff twice at once, by Claude and by Antigravity, as two independent reviews, and then gives the chat's own analysis of the two. In a project chat they run as one pair that the board shows a line per review, the worse verdict first.
- `trim-diff` - shrinks an existing diff without a scheme: one `reader` review with `skills/review-task/criteria/simplicity.md`, a `finding-verifier` check of every cut (applied in a disposable copy, tests run), then the worker applies the confirmed cuts.
- `review-task` - deep read-only audit by its scheme (`skills/review-task/scheme.yaml`): a disposable copy at the head, a place where the change runs (the pull request's preview by default, or a local stand), the change's tests, a `reviewer` that runs tests and probes in its own copy, beside it a blind approach at the base, `finding-verifier` jobs that check every finding, a few related ones in each disposable copy, a recording of a visible change that is made once more when it lacks a case, and the report with only what held up.
- `triage-review` - compact read-only triage of PR and ticket review comments against actual code, tests, and original `Scope`: sorts feedback into `Точно править`, `Спорно / на твоё решение` (with evidence and ready-to-post decline replies), and `Уже неактуально` before delegating fixes to `develop-task`.
- `project-master` - one chat that manages a project: takes a ticket, decides whether it needs a review, a plan, or development, and starts that workflow as a run of its own, out of the sidebar, whose chat can be opened afterwards; answers where each task stands. It keeps projects, ticket history, and reports in `~/agent-projects` through the `agent-projects` command, shared by every chat and host on the machine. It can also watch Linear: a trigger file such as `skills/project-master/triggers/my-review.yaml` says which change starts which workflow, a service (`agent-projects watch install`) reads Linear every two minutes with no model, and `agent-projects pause` stops all of it. The watching reads status changes, Linear comments, and pull request reviews, and a cheap check sorts a comment before anything starts. Ready triggers: `my review` and `my progress`.
- `project-trigger` - shows the triggers a machine has in plain words, writes a new trigger from the developer's words or changes one, checks it with `agent-projects trigger check`, and saves it to this repository so that it moves between machines. The format is in `skills/project-master/references/triggers.md`.
- `project-stop` - stops one project on the machine: `agent-projects project stop` turns off its triggers, drops the events that wait, and ends its runs and checks with every process they started; its files stay, and `$project-stop <project> start` turns the triggers on again.
- `project-remove` - stops a project and, after one question, deletes all the machine keeps for it: its folder with reports and runs, the worktrees of its runs, its events, and the ticket records no other project shares. The tracker, pull requests, and branches stay.
- `project-scope` - wrapper that runs one workflow as part of a project, `$project-scope <project> <command>`: files its report into the project, records the ticket's history, and tells the project chat. `review-task`, `brainstorm-task`, and `develop-task` also record which chat works on a ticket when the folder exists.

Personal skills (in `skills-personal/`, installed only with `--personal`):
- `pdf-analysis-images` - renders missing PDF page images and thumbnails for the personal medical archive on macOS.

Custom agents (5 roles; a role sets permissions and the output shape, the step text says what to do; see `agent-runner/SCHEMES.md`):

- `implementation-worker` - the only writer, in the task worktree and the contract's owned paths; one live session per run (`--resume-job` inside one contract revision while under its budget's soft limit).
- `finding-verifier` - checks a few findings of one area in a disposable `--ephemeral-copy` worktree, without their severity, and returns for each `confirmed`, `did_not_hold_up`, `needs_a_decision`, or `could_not_check` with its own evidence and the check it ran; reads the tracker itself, read-only.
- `reviewer` - reviews a change in a disposable copy where it may write and run tests; reads the tracker and GitHub itself.
- `reader` - read-only: approaches, comparison, challenge, the recording, diagnosis.
- `project-check` - read-only classifier that sorts one tracker event into one outcome of a project trigger, on the cheapest tier (`T1`); it runs before a trigger starts anything.
