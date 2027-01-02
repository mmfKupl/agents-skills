# Schemes: how develop-task, review-task and brainstorm-task run

This file is the architecture of the flow layer.
There is one user of this repository, so nothing here keeps compatibility with the old
commands, flags, state files or run folders.

## Goals

- A skill's flow is a short list of steps in `skills/<skill>/scheme.yaml` that the owner
  can read, reorder, add to and drop, and tune by task size. Reordering steps never means
  editing Python.
- One implementation pass: the reviews happen before the first push, a failed check goes
  straight back to the worker, and a fix is checked in at most two rounds.
- Model tokens are spent on decisions only. Everything deterministic (git, running
  checks, waiting for CI, building packets, validating results, filing reports) is Python.
- Skills are universal. No repository, tracker or posting knowledge lives in the runner
  or in a skill. The repository's own rules (for example a `develop-please` skill) are
  read by the chat at run time. The only per-repository thing on our side is a
  `references/<repo>.md` file with exceptions.

## Fixed rules

- Agents are console runs through the runner (`run_dispatch.dispatch`, `run_chat`), on three
  vendors: Claude, Antigravity (`gemini`) and Codex. The chat and the worker run on the main
  one; what judges their work runs on the others. No native subagents.
- The vendor layer (`agent_vendors.py`, `vendor_*.py`, `run_manifest.py`,
  `run_dispatch.py`, `run_chat.py`) is built on, not redesigned.
- The worker implements what the ticket and the Scope ask for, inside the contract. It never
  decides scope: when the Scope does not hold, it stops with `replan_required` and the run asks.
- A change is judged by the ticket and the Scope. The Scope, the contract and the author's
  notes are material to test too: a defect they prescribe is a defect. Contract criteria never
  reach a review.
- In a review nobody but the verifier may drop a finding. Every claim of a reviewer,
  P3 included, goes to `finding-verifier`, which tries to disprove it by running a check. One
  verifier may take several claims, and gives each its own verdict and evidence.
  Python enforces this, not prose.
- Everything that judges a change runs on T3 at every size, and nothing that judges runs on T1.
- A double review is two full independent review-task runs on two vendors, each with its
  own verifier, plus a comparing run. It is a property of the launch, not of the scheme.
- The jobs of a review inside another run (a develop-task run, a fix round, a pair) cannot read
  the folder of that run: not the other reviews, not the worker's answers, not `fix.md` or
  `not-fixed.yaml`. `closed_folders.py` names what is closed and what a job keeps there: the
  folders its packet names, its claims, and the packages its copy links to. A verifier keeps
  its inputs, the checkout and the full test output; the blind `approach` keeps only packages.
  The chat that writes a pair's report is not held to this.
- project-master keeps starting these skills from tracker events.

## The scheme file

`skills/<skill>/scheme.yaml`, 30–50 lines, only for develop-task, review-task and
brainstorm-task. A flat ordered list. No expressions, no loops, no limits: loops and
limits live in the step's Python.

```yaml
skill: develop-task
sizes: [small, standard, hard, draft]
steps:
  - name: context          # python step: registered function of the same name
  - name: scope
    chat: true             # chat step: a decision by the main chat
    unless: scope_exists   # optional registered condition; also `when:`
    sizes: [small, standard, hard]
    artifact: scope.md
  - name: implement
    agent: implementation-worker   # agent step: role; `vendor: second` runs it on another vendor
    sizes:                 # per size: tier + effort; a size not listed = step is off
      small: {tier: T2, effort: high}
      hard: {tier: T3, effort: high}
  - name: review
    run: review-task       # nested scheme
    sizes: {small: {size: small}, standard: {size: standard}, hard: {size: hard}}
```

- Step kinds: `python` (default; no model of its own, but it may dispatch agents and may
  hand a question to the chat), `agent` (one console job: role + vendor + tier + effort +
  the text in `skills/<skill>/steps/<name>.md`), `chat` (a decision; the packet is
  `skills/<skill>/steps/<name>.md`; the step is done when its `artifact` exists in the run
  folder and passes the registered validator, if any), `run` (a nested scheme).
- `sizes` on a python or chat step is a plain list of sizes it runs on; omitted = all.
- `text: <skill>/steps/<name>.md` on an agent or chat step takes the text of another skill
  instead of the step's own: `approaches` of brainstorm-task runs review-task's `approach.md`.
- `parallel_with: <step name>` runs two neighbouring steps at once (review ‖ approach), and each
  further neighbour linked the same way joins them (tests ‖ review ‖ approach). They change one
  `Run`, under its lock. `parallel_when: <predicate>` on the step that names its neighbour makes
  that link hold only when the predicate does.
- `optional: true` on a chat step: the run can do without its result. A question, a failure or the end of its
  120 minutes does not stop the run; the module's `WITHOUT[step]` writes the artifact that says why. It is never
  delivered together with another chat step.
- `tracker: false` on a `reader` step runs it without the tracker, as `dispatch --no-tracker` does;
  any other reader may read the tracker. Brainstorm's `challenge` has it: it judges the Scope alone.
- `when:` / `unless:` name a registered predicate (`scope_exists`, `visible_change`,
  `visual_choice`, `needs_evidence`, …). Unknown names fail validation at load.
- Tiers are in the table below. T4 only when the developer names it for a run
  (`--tier-ceiling`/trigger `model:`), never from a scheme.
  Under that ceiling a `T3 xhigh` step and a `T3+` step run on T4 at `xhigh`; without it
  `T3+` is T3 at the effort the scheme gives (the `hard` review: `high`).
- A size also selects the runner's budget profile.
- Validation at load: unknown keys, unknown step functions, roles, conditions and sizes
  are errors with the file and the step name.

Editing a file under `skills/` installs at once; a change under `agent-runner/` waits for
idle runs. That is why order and tiers live in the scheme and behaviour in Python.

## The interpreter

One module (`scheme.py`) for all three skills. The steps are Python modules:

| Module | Holds |
|---|---|
| `scheme_chat` | the chat of a headless run: which chat gets the next packet, and what a fresh one is told of the full one before it |
| `steps_develop` | the steps of develop-task |
| `develop_work` | the worktree of a run, the worker's session, the contract's checks, commits and merges |
| `develop_fix` | the nested reviews, what of their findings is fixed, and the check of a fix |
| `replacing` | a judging job that its vendor did not carry out, given to another vendor |
| `develop_final` | the rounds after the push: the place, the check of the fix, the walk, the pull request's checks, the next fix |
| `steps_review`, `findings` | the steps of review-task; the claims, their groups and their verdicts |
| `verification` | the verifier jobs of one set of claims, for a review and for the check of a fix |
| `stand_place` | the place where the change runs: `stand.yaml`, what a job is told of it, what its sandbox opens |
| `pr_preview` | `agent-review wait-preview`: waits for a pull request's preview at zero tokens and asks for a build |
| `verified_checks` | shared results of the contract's checks across sibling nested reviews and `settle` on one clean commit |
| `steps_brainstorm` | the steps of brainstorm-task |
| `task_context` | what every scheme shows its jobs of the task (ticket, Scope, decisions), and the "another solution" step |
| `review_access` | what a reviewer may read by itself, and the address a job may reach |
| `vendor_routing` | where reviews run under the reserve |
| `vendor_codex` | Codex, beside `vendor_claude` and `vendor_gemini` |

Commands: `agent-dev`, `agent-review`,
`agent-brainstorm`, each with `start`, `next`, `status`, `promote` (develop only).

- `start` creates the run folder and `run.yaml` (skill, size, target, workspace, vendors,
  mode, ceiling), then behaves like `next`.
- `next` runs every consecutive python, agent and nested step and returns only at a chat
  step, at a stop, or at the end. Consecutive chat steps are delivered together.
- The first packet of an interactive run carries the advice about the chat's model (`vendor_routing.SKILL_MAIN_MODEL_POLICIES`)
  with the order to show it to the developer. By then develop-task knows whether its chat has a Scope to write.
- Two modes of the same loop:
  - interactive: a chat called the command. At a chat step the command prints the packet
    (step text + paths of the files to read + the artifact to write) and exits 0. The
    chat does the step, writes the artifact, calls `next` again. Long `next` calls are run
    by the chat as a background command.
  - headless (`--headless`, used by project-master): the interpreter is the parent. At
    the first chat step it starts a chat with `run_chat.start`, at later ones it
    continues it with `run_chat.resume` while it has room. No chat process exists while jobs run or while
    Python waits for CI. A chat never parents a long step.
- A headless run's chat and its context (`scheme_chat`). One turn of a chat takes several sessions, each going on from
  the last one's handoff (`CHAT_BUDGETS` of the vendor).
  - A chat that used more than half of a session's budget does not get the next chat step: a fresh one does. A question
    answered or an artifact refused goes back to the chat that worked on it.
  - When every session of a turn filled up (`context_exhausted`), the run does not stop. An artifact that is whole ends
    the step; else a fresh chat finishes it, once for each thing the chat is asked, and the run warns of it. The second
    time on the same step the run stops with `needs_user_input`, and `next` starts with a fresh chat.
  - The folder of a chat set aside becomes `chat-full/`, and `chats_aside` in `run.yaml` keeps what it was asked for. Its
    `handoff-<n>.md` holds its last checkpoint, what it wrote, its files, its commands and the tools of servers it called,
    such as a comment it posted. The chat that gets the same step, also after a stop or another step between, is
    told of every such folder, the files of the run folder written since, and the stands the run holds, which it uses or gives back.
  - A stand records the run whose chat took it (`run` of its holder), so one taken for a folder outside `stand_dirs` is
    told too and given back at the run's end, unless another live chat holds it for the same folder.
- One record per step: `steps/NN-name.yaml` with `status` (`done | skipped | failed |
  stopped | needs_user_input`), `started`, `finished`, `head_sha`, `usage`, `jobs`,
  `question`. `next` resumes from the first step without a `done`/`skipped` record; a
  step recorded as `done` or `skipped` stays so even if the skill's files change mid-run.
- The run folder holds: `run.yaml`, `steps/`, `ticket.md` (the request and the
  context), `contract.yaml`, `findings.yaml`, `report.md`, the manifest the runner needs,
  and job folders.
- Any stop ends with run status `needs_user_input` and the question under
  `### Needs from you` in `report.md`. The interpreter files the report at the end of
  every run, including stops and failures. Exit codes: 0 done or waiting for the chat,
  3 needs user input, 1 failed, 2 bad arguments or refused decision.
- `next --answer` / `--answer-file` records the developer's answer (`by` omitted, meaning
  developer). `next --chat-decision` / `--chat-decision-file` records a decision the chat
  took without asking (`by: chat` in `run.yaml` answers), accepted by `agent-dev`,
  `agent-review` (where a chat decision never changes a verdict), and `agent-brainstorm` in
  `autopilot`, and refused in `interactive` brainstorms. Job packets show the two under
  separate headings; nested reviews put chat decisions in `author-notes.md` (not
  `decisions.md`), and `develop_fix.check_again` lets only the developer's answers dismiss
  a claim. Every chat decision (including decisions taken without asking in an inner
  brainstorm run) is marked `> Decided without you: ...` and required under
  `### Needs from you` (or `### Decided without you`) in `report.md`, and `Decided without
  you:` lines do not count as pending questions for the developer. Chat decisions never
  reset developer-answer counters (pushes, rounds, waits; at the limit of the waits one buys a single more look at
  the checks, and a second one is refused, exit 2); in `develop-task` they are
  refused (exit 2) at a fix stop (needs_user_input, failed, or stopped) while `fix.md`
  holds a confirmed P0–P2 defect (for a pure environment repair there, plain `next`
  continues), when an open final-check or settle round holds an unclosed P0–P2 claim (a
  final-check round open only for red checks or a skipped walk repeats the poll or walk
  without pushing), when trying to dismiss a confirmed P0–P2 finding by its id (including
  `also_ids`), on an active push limit, or while `scope.md` is missing or invalid. A hash
  of `scope.md` is compared at every `next` whether or not a chat decision is recorded: any
  change the runner did not make stops the run (exit 3) with the diff, and the baseline
  moves only when the developer answers that Scope question starting with `approve-scope`.
- `status` prints the scheme with each step's state, size, tier and usage.
- A stand is taken by the step that needs it (`agent-projects stand take`), and the interpreter
  guarantees `stand done` at run end, at a stop and on failure. The stand of a headless run belongs to the
  run's process, not to its chat, which ends between the steps. A step whose stand went with a stopped run
  is done again by `next` (`scheme.forget`): its `stand.yaml` is set aside, unless it names a preview that was ready, which is
  asked whether it still answers, or says that nothing needs one. A chat that gives up a place gives its stand back at once.
- An address answers when the answer is its own and below 500; one of this machine is asked past any proxy.

## Tiers, vendors, limits

| Tier | Claude | Antigravity | Codex |
|---|---|---|---|
| T1 | Haiku 5.5, low | Helium, low | Terra 6.1, low |
| T2 | Sonnet 5.6, high | Helium, high | Astra 6.3, medium |
| T3 | Opus 5.6, high | Neon, high | Astra 6.3, high |
| T4, only when asked | Fable 5.2, high | Carbon, high | Astra 6.3, xhigh |

- A scheme names the tier and the effort; on Codex the tier sets the reasoning, whatever effort
  the scheme names. `agent_models.py` is the table.
- `main` = the chat's vendor. `vendor_routing.review_seats` is the one place that chooses where
  a review, or a step with `vendor: second`, runs: the other vendors in the order claude,
  gemini, codex, then the chat's own.

  | Chat runs in | Review 1 | Review 2 | Review 3, `hard` only |
  |---|---|---|---|
  | Claude | Antigravity | Codex | Claude |
  | Antigravity | Claude | Codex | Antigravity |
  | Codex | Claude | Antigravity | Codex |

- 15% reserve. A standalone `review-task` without `--vendor` starts on the first other vendor
  than the chat's own (`caller_vendor` is saved in `run.yaml`), under the same reserve rules as
  reviews inside develop-task. A `--cross` pair without `--vendor` keeps the default first vendor
  (`vendor_routing.normalize_order()[0]`), so the chat's own vendor is not reserve-checked. A review
  whose vendor is not installed, is below the reserve or has limits that cannot be read goes to the
  next other vendor with no review of this change yet, and when there is none, to the chat's own
  vendor in a clean session. The own vendor's limit is not asked; it is the vendor of the chat, also
  when the developer starts a review from it on another one.
- `verify-findings` runs on another vendor than the one that really ran the step that raised the
  claims (and avoids all vendors tried for a step when saved claims from a replaced job were
  kept), chosen only when there are claims to check. Inside develop-task
  and in a standalone review of a local diff, it prefers a vendor that is neither the raiser's nor
  the coder's or caller's, falling back to another than the raiser's before the raiser's own. A
  cross-vendor verifier is never lowered by `lower_models`; when the chosen verifier falls back to
  the review run's own vendor under `lower_models`, its model is lowered. A verifier that fails
  moves to the next non-raiser vendor before trying the raiser's own.
- A vendor gets a run only when it can do every step of it. A headless run has a chat, and Codex
  holds a chat only at `full` access, so a headless review-task or brainstorm-task and both runs
  of a pair go to the next vendor that is installed and has its limit (that of the chat's own vendor is
  not asked), with a mark. The second run of a pair is told the vendor the first one really runs on. Reviews inside develop-task have no chat step and
  keep Codex. A trigger's vendor order follows the same rule.
- Two reviews of one run never share a model: a second one on the same vendor takes a lower
  model of it. A model that serves only T1 is never taken, so on Codex, whose next model is
  Terra, that review does not run.
- Every move and every review that did not run is a mark in the report. When no review can run,
  the run fails and pushes nothing.
- In a pair the first run stays where the developer started it. The second is told the first
  one's vendor (`--main-vendor`) and follows the same rules against it.
- Reviews that run beside each other, of a pair or inside develop-task, know each other's run folder and the vendor it
  was started on (`--beside-run`, `--beside-vendor`; `beside` for nested runs). The second of a pair at its start, and
  any review that moves in the middle, reads in those folders where the others run by now. They choose one after the
  other, also when they are processes of their own (`replacing.choosing`). A pair succeeds only when
  both reviews finished.
- A vendor without the tracker, which is Codex, says in its warnings what it could not read. A
  review given `--ticket-file` (including every nested review) keeps the saved ticket text in
  `ticket-text.md` (and a copy in each verifier's input folder) and names that file in the packet
  for targeted search instead of inlining it; judging jobs (`review-task`) also omit the local
  ticket record (`~/agent-projects/tickets/<TICKET>.md`).
- Jobs are told their time and token limits in the task text; the hard limits stay as a
  safety net and end the step with `needs_user_input`.
- Agents in unattended runs have a place in their output to report a problem with the
  harness itself; the interpreter copies these into the report's Details as
  `The harness:` lines, never into Suggestions.
- A review job (`review`, `approach-compare`, `watch`) that stops at its context limit is recorded
  by the runner (`stopped_at_limit`). Its output has a `not_read` list of short items skipped for
  lack of context room (while stand, sandbox or tracker limits stay in `warnings`): when it
  returns a valid answer with an empty `not_read`, the review is treated as whole (no partial
  mark, ordinary verdict rules, warnings stay warnings, and Details gets one line that the step
  was asked to finish at its context limit). With a non-empty `not_read`, without the field, or
  without a valid answer (`context_exhausted`), the report gets a `> Partial review` line on top
  (listing only `not_read` when the field is present) and its Verdict must say
  `partial review: not read <what>`. A multi-claim verifier that stops at its context limit is
  split and retried one claim at a time; a single-claim verifier keeps its verdict and adds a
  `Partial verification:` mark.
- A reviewer (role `reviewer`) or a worker (`implementation-worker`) does not end where its context
  fills: its CLI compacts its history and it goes on with the same task (`compaction.py`). The
  point is one for both and for every size (`REVIEWER_COMPACTION`): a window of 500k tokens on Claude, which compacts near 467k, 650k on
  Gemini and 210k on Codex; a window set in the CLI's own settings does not change it. The task
  keeps it in `supervision.compaction`. A compaction alone changes nothing about the task. After
  two of them, when the context fills again (430k on Claude, 600k on Gemini), Claude is asked to
  finish (with 180 seconds to write its answer) and Gemini, which takes no mid-run message, is
  stopped and answers in one more turn; a third compaction in one step ends it the same way. That
  is the context limit the lines above speak of; a worker stopped there hands over to a fresh
  session as any stopped worker does. The turn that only answers gets a window above its
  room, so it does not compact instead. The soft and hard limits of `REVIEWER_BUDGETS` (600k/680k
  on Claude, 760k/860k on Gemini) only stop a CLI that does not compact; no context is reported for
  Codex. The budget holds the context, not the sum of tokens a job spends.
- Next to its claims a reviewer finds `task.md`, its whole task, and keeps `progress.md`: what it
  has checked, what is left and what it suspects. After a compaction it reads both and its claim
  files again. A worker keeps both in its job's scratch folder, so its `progress.md` lasts one
  turn; its `task.md` holds the whole task in a resumed turn too.
- The report says under Details how often the reviewer's history was compacted, 0 too, and the
  worker's for each of its turns; for Codex, whose CLI does not say, that it is not known.
- The verifier gets the claims of the last answer of a review that was stopped or compacted (or ran
  on Codex) and the claims it saved while it worked. A saved claim is one with a final claim when both have the same kind and title, name a common
  file and tell what happens in mostly the same words (`findings.add_saved`); line numbers do not count.
  The final wording wins, and what only the saved one says was run or seen on the base is added to it.
  Any other saved claim stays a claim of its own.
- Any scripts the reviewer put in `probes/` are copied into a folder per attempt under
  `run.dir/probes/<attempt>` (skipping symlinks and build/dependency folders, up to 50 files and
  2 MB; copy errors warn without losing claims), then copied into each verifier's own input folder
  and listed in its packet for review claims, naming the attempt the claims come from and how many
  files were left out. In `develop_fix.check_again`, probes from each review whose claims are in
  the group are copied under `probes/<review-folder>/`.

## Roles

Five role files in `agents/`. A role sets permissions, not a topic; what to do is the
step text beside the scheme.

| Role | Writes | Reads by itself |
|---|---|---|
| `implementation-worker` | the task worktree, as the only writer | the packet; no tracker |
| `reviewer` | a disposable copy of the change, where it runs tests and probes | the tracker, GitHub (the pull request, its threads and checks, linked ones), and the place where the change runs, when the packet names one |
| `finding-verifier` | a disposable copy per group of claims; never sees severity | the packet, the tracker (only to read, when a verdict depends on the ticket) and the place where the change runs; no GitHub, no other network |
| `reader` | nothing: approaches, comparison, challenge, the recording, diagnosis | the tracker, unless the step says `tracker: false` |
| `project-check` | nothing: project-master's classifier | the packet |

Removed: `approach-planner`, `code-simplicity-review`, `test-review`, `diagnosis-review`.
Simplicity rules live in one file, `skills/review-task/criteria/simplicity.md`, given to
the worker before the code and to the reviewer as part of the definition of done. No
per-hunk accounting.

## develop-task

`context → scope → contract → prepare → implement → verify → commit → review → fix → push →
final-check → closeout`

| Step | Kind | small | standard | hard | draft |
|---|---|---|---|---|---|
| context | python | on | on | on | on |
| scope | chat, `unless: scope_exists` | on | on | on | off |
| contract | chat | on | on | on | on |
| prepare | python | on | on | on | on |
| implement | agent worker, main vendor | T2 high | T2 high | T3 high | T2 medium |
| verify | python | on | on | on | on (lint, types, one fast test) |
| commit | python | on | on | on | on |
| review | nested review-task runs | two, small | two, standard | three, hard | off |
| fix | python (worker session) | on | on | on | off |
| push | python | on | on | on | draft PR |
| final-check | python, asks the chat for the place, the walk and the wait | on | on | on | off |
| closeout | chat | on | on | on | on |

- `context`: git snapshot, the request, and the newest local Scope of the ticket, however old.
- `scope` (chat): without a local Scope the chat saves the one the ticket holds, whole, or runs
  brainstorm-task in autopilot (its short form for `small`) and goes on by itself. The Scope
  goes whole to the worker and the reviewers, with the files of its modules that changed since
  its `Base-SHA`; a Scope of the ticket without that header is kept too, and the run says that
  those changes could not be listed. `scope.md` is taken from a finished brainstorm-task run, or from the
  ticket with a first line `Scope-source:` that says where it stands there, and then needs a goal and
  requirements. Earlier rule S3 stopped for the developer whenever a requirement of the
  ticket or a decision of theirs had to change, or whenever the Scope proved wrong during
  the work; the second part no longer always stops for the developer — when the Scope
  proves wrong during the work but one small option still meets every written requirement
  of the ticket and the Scope, the chat may decide it with `--chat-decision` and list it
  under `Decided without you`, while changes to a ticket requirement, a developer
  decision, `scope.md` itself, or leaving a confirmed P0–P2 finding unfixed still stop for
  the developer.
- `contract` (chat) writes `contract.yaml`: `criteria` (the definition of done of a
  draft; refused beside a Scope, which holds the requirements), `owned_paths`,
  `verify` (list of `{name, cwd, argv}`; argv lists only, no shell, cwd inside the
  repository; includes the existing specs of the files to change), `commit_message`,
  `branch`, `base`, `pr` (`title`, `body_file`, `draft`), `wait` (optional argv of the
  repository's own wait command), `setup` (optional argv run once in a new worktree),
  `visible_change`, `tracker` (what the chat set in the tracker at the start of work, or why
  the repository's rules ask for nothing; required for a run with a ticket). Before writing it the chat reads the
  repository's rules. One precedence sentence governs: our skill owns implement, verify,
  review and fix; everything that touches the remote and the tracker is done the way the
  repository says. It saves the ticket and its comments word for word to `ticket-text.md`; a
  contract of a ticket without that file is refused. `contract.py` validates the contract.
- `prepare`: the worktree, with the fresh target branch merged into it before any code is
  written, so that a review's diff holds only this run's change; on an open pull request the
  start is the head after that merge.
- `implement`: one worker session per run; the packet is the request, the ticket, the Scope, the
  contract, how to treat remarks, the media, and the simplicity, tests and cost criteria files. Whenever a
  later turn, or a conflict before this step, starts a new session, that session gets the same packet first.
- `verify`: runs the contract's commands. A failure goes back to the same worker session
  with the raw output, twice; then stop. A pass in a worktree that is clean before and
  after the checks is recorded in `verified-checks.yaml` as a `worktree` entry for
  `settle` to reuse on the same commit; reviews never reuse `worktree` entries, so one
  clean-checkout run per commit always stays.
- `commit`: python, with hooks. Never `--no-verify`.
- `review`: full nested review-task runs on the local branch, each on its own vendor, in
  `review/`, `review-2/` and `review-3/`; no comparing run. A `small` run whose diff has 600
  changed lines or more is reviewed as `standard`. On an open pull request only this run's
  changes are reviewed. Sibling reviews of one commit share passed check results under a
  lock (`verified-checks.yaml`) instead of each rerunning the contract's commands, copying
  the full logs into each review's own `tests-output/` so `closed_folders.py` stays closed.
- `fix`: the same worker session gets the confirmed findings that are new in this change: defects
  P0-P2 and `simpler` cuts, in the reviewer's words. A suggested fix is advice, and the worker may
  answer `not reproduced` with what it ran. P3 defects, `test` claims and older problems go to
  `not-fixed.yaml`, and the report must name each by its id, such as `review-2/F3`, its severity and its title. The
  report's whole verdict is the line the run counts from what is open, given to the chat in `final-review.md`.
- `push`: python; push and PR with the contract's settings.
- `final-check` is the only step after the push. The preview builds and the pull request's checks run meanwhile,
  so nothing in it waits for them to end first. It is one Python step (`develop_final`) and not several steps of
  the scheme, because a fix leads back to its beginning; the chat gets its parts one at a time through
  `scheme.ask_chat`, so the walk and the wait never ask for it together. One round, in `final-<n>/`:
  1. The place (chat, `stand.yaml`), before the check of a fix and before the walk; a place that is there is asked whether
     it answers. A walk or a question of the walk that the chat already wrote is taken first, whatever became of the
     place. The preview of the pushed head is the
     default; a local stand when the preview did not come up or cannot give what a scenario needs. Without a place
     the round goes on.
  2. At once: each finding given to a fix gets its own check again on T3, grouped as in a review; and, when the fixes
     changed production code (every file that is not certainly a test), the fixes are reviewed by the vendors of
     reviews 1 and 2: the diff from the head the reviews of the change saw, without what the target branch brought,
     and everyone who uses what it changed, against the behaviour before the fix and before the pull request. The jobs
     and the nested reviews get the place's address. When this leaves a confirmed finding that a fix is made for and a
     push is left, the round ends here with the fix: no walk, no recording review and no wait, and what is red on the
     pull request already goes into it. The head is named in the report, and the next one is walked and waited for.
     A round the developer answered, about what is open or anything else after its check, goes on as below.
  3. The walk (chat, `evidence.yaml`), when the change is visible or a review wrote a warning with `Scenario:`, which
     are collected in `review-warnings.md`. Each scenario says `ran_on` and, on a local stand, `why`. The recording is
     judged by a nested review-task run with the option `recording`, which runs only `watch` and `verify-findings`.
     A recording nobody could judge (no frames, or no vendor finished the job) is a mark in the report.
     A later walk holds every scenario and case of the earlier one, and replaces what that one showed. A confirmed
     claim about the recording itself is not the worker's: the chat walks again, told what is missing
     (`missing-from-recording.md`), with no push, twice at most, and then the run stops with a question. One its check
     did not confirm is a warning of the run.
  4. The stand is given back, and the checks are waited for at zero tokens, with a deadline and a cap on wake-ups.
     With no `wait` command Python polls `gh pr checks` until none goes on; once the developer
     answered about a red check, the chat judges what is red with that answer. With one, each exit's raw output is handed to the
     chat, which answers `wait | fix | sync | done | stop`. Six `wait` answers for the checks of one pushed head stop
     the run with a question; a new pushed head or the developer's answer starts the count again, and a chat decision
     given after the stop has the chat look at fresh output once more.
- A head of the worktree that the run did not push, such as a commit made by hand, is never handed over as it is. While no
  fix or merge of the run is under way, the round is closed, the contract's checks run on that head as after a merge, it
  is pushed, and a new round reviews it (also with no fix to check; one that changed nothing has nothing to review),
  walks and waits for it; the rounds after it check what that review found, as after a fix. The report names the commits
  and which of their files lie outside `owned_paths`.
- What a round finds (a finding still there, a new confirmed P0-P2 defect, a failed assertion of a scenario, a red
  check) goes to the worker in one turn, `fix-<n>`, then the contract's checks, a push and the next round. A new cut goes
  into it like any other. A run pushes code three times at most, and a fix that changed nothing counts too; what is open
  then, a walk that was skipped, or a check nobody could decide stops the run with a question. The `next:` lines the chat
  writes under the developer's answer say what follows:
  - `record`: the walk is made again before any check, and what it shows replaces what the walks of this head showed;
    claims about the code are checked again on the round's place while it answers. A walk that is still `skipped` buys
    no push. An answer without a `next:` line does the same, but walks again only when the walk was `skipped`, lacks a
    case or showed something.
  - `skip walk`: `not_needed` with the answer, and what the walk showed is listed as not checked on this head.
  - `fix`: the fix at once, with no walk before it.
  - `leave <id>`: the finding stays closed for the rest of the run: after a later push too, when a later review reports
    it anew, and when a later walk shows it again. A failed scenario stays left only while the same checks of it fail.
  An answer with a line the run would not follow is refused before it counts: any other `next:` line or a directive in
  the middle of a line, an id that is not open, `fix` with no finding and no red check left after the other lines, and
  `skip walk` with `record` or with no open walk, and `record` with `leave <id>` or on a change that was never walked,
  where the question does not offer it. Only `fix` and `record` allow one
  more push. Only cuts stop no run: at a limit, or when their check could not decide
  them, they go to `not-fixed.yaml` with that reason. Before the run finishes, each finding left before a later fix is
  checked once more, and one that the fix closed leaves the list. Nothing else is handed over while open.
- `sync` merges `origin/<base>` with the hooks, runs `verify` and pushes; conflicts get one worker turn. A merge of the target
  in which the worker changed production code, in a file that conflicted or in any other, also when the
  target's version won, is reviewed before its push (`develop_fix.settle`: the reviews, the checks of what they found, two fixes at
  most). Its reviewers and verifiers compare with the head before the merge too, so what
  a resolution lost is not taken for an older problem. The state holds this duty from before the merge
  commit until the review is done, and nothing is pushed while it does. When nothing of the change is left, the run
  stops. Such a push counts as one of the three and starts the final check again; a merge without the worker's
  code does neither.
- `closeout`: the report goes to a file and to the chat always; plus whatever the
  repository's rules require. The report of a run with a ticket says in `State`, on a `- **Tracker:**` line, what
  the ticket shows.
- The ticket: the skill and the runner know no tracker. The chat is told the moment (the start of work in the `contract`
  packet, the decision on the checks of a contract with `wait`, a stop with a question in the output of an interactive run's exit 3 from
  `steps/stop.md`, the closeout) and takes what to set from the repository's rules.
- `promote`: turns a finished draft run into `standard` (or the named size); it re-enters
  at `verify`, and the reviews run before the push that makes the PR ready. They judge by the
  ticket and by a Scope it has by then; the draft's `criteria` do not reach them, and leave
  the contract when a Scope comes.

## review-task

`context → checkout → stand → tests → review ‖ approach → approach-compare → evidence → watch → verify-findings → report`

| Step | Kind | small | standard | hard |
|---|---|---|---|---|
| context | python | on | on | on |
| checkout | python (disposable copy at the head) | on | on | on |
| mode | agent reader, `tracker: false`, `when: size_open` (no `--size` was given): chooses the size by what a mistake in the change would cost | T1 low | T1 low | T1 low |
| stand | chat, `optional`, `when: needs_stand` | on | on | on |
| tests | python: runs the given checks and the tests `stand.yaml` names, attaches the output; inside develop-task beside `review` (`parallel_when: tests_beside`) | on | on | on |
| review | agent reviewer in its own copy, the run's vendor | T3 high | T3 high | T3+ high |
| approach | agent reader, blind to the diff, at the base, beside `review` | off | T3 high | T3 high |
| approach-compare | agent reader, `when: approach_made` | off | T3 high | T3 high |
| evidence | chat (visual-evidence skill), `when: needs_evidence`, `unless: reused` | on | on | on |
| watch | agent reader on the recording's frames, `when: evidence_media`, `unless: reused` | T2 medium | T2 high | T2 high |
| verify-findings | python → finding-verifier jobs | T3 high | T3 high | T3 high |
| report | chat | on | on | on |

- One run = one reviewer on the run's own vendor + verifiers on another vendor than the one that
  raised the claims (when available). A run inside develop-task is
  the same run without its chat steps: the recording and the report, which develop-task makes itself, and `stand`.
- `stand` (chat) makes one place where the change runs, before any job. The default is the repository's
  preview of the pull request, waited for and brought up again when it is not active or serves another change; a
  local stand of `checkout/` when the preview cannot do what the check needs: it did not come up, or the change shows only
  under a condition a local stand can give (with a pull request Python refuses a local one with no `why`); else `none` with the reason, and the run goes on. How to bring one up is the
  repository's rule. `stand.yaml` holds `status`, `kind`, `url`, `also`, `head`, `sign_in`, `notes`, `why`, `reason`;
  `also` names every other address of the place the product uses; which they are is told by the repository's
  rules and `references/<repo>.md`. When a job's warning says that it was refused an address of the same place that is not
  there, the run warns that `stand.yaml` does not name it (`stand_place.missed`), and opens nothing by itself.
  Python checks that it serves the head under review and answers. The reviewer and the verifiers get the
  address and may use it as a user's browser does; `approach` does not, since it would show the change.
- What a sandbox opens for the place: Claude's, the hosts and ports of `url` and `also` with every method, through its proxy; Antigravity's on Linux
  has the whole network anyway; Codex's lets only reads through (GET, HEAD, OPTIONS).
- `stand.yaml` also names, in `tests`, the tests of the change that need what no job has, such as Docker. The
  `tests` step runs them on the machine, and the reviewer reads the output. A reviewer names in its `warnings` a
  test it wanted run and could not run. In a review nested in `develop-task`, `tests` reuses a passed `checkout`
  entry from `verified-checks.yaml` (under a lock that checks for stop signals) only when `checkout/` is clean
  (no open merge, no tracked or staged edits, and no untracked files apart from `__pycache__`) and the commit,
  tree, ordered command list, and environment match — where the environment is a hash of `command_env()` minus
  shell, terminal, and session variables (only the hash is stored, never a value) plus `stand.yaml` — and never a
  `worktree`, red, partial, interrupted, or older-than-commit entry. When the lock holder ends red, it leaves a
  no-wait mark for that key so waiting sibling reviews run immediately in parallel instead of waiting for each
  other (the red result is never reused). A failure to save the shared file warns and leaves the result unshared,
  and an unreadable file counts as empty. Reused logs are copied into `<review-dir>/tests-output/` and `tests.md`
  names where the result came from. Standalone reviews and both runs of a `--cross` pair always run their commands
  fresh.
- In a review nested in `develop-task`, `tests` runs beside `review` and `approach`, so no reviewer waits
  for it, nor for a sibling's run under the lock. The tests write into `checkout/`, so the reviewer's copy
  is made from the repository at the head commit. Of that repository the reviewer reads only what its copy
  links to, the dependency folders and the built libraries. In every disposable copy, not only this one, a
  package of the repository that a dependency folder links (npm workspaces) resolves in the copy, so that an
  edit there is what runs. The package's own `node_modules` is linked only when the folder the copy is made
  from has one; the runner gives `checkout/` and the develop-task worktree none, so without an install there a
  version that differs from the root's is not found. The package has none of its ignored build output, and the
  review and verify steps tell their jobs to build it. The limit: the packages and `front/dist` of `checkout/` are
  hardlinks of the files the reviewer's copy links to, so a check that rewrites one of them in place changes it
  under the reviewer, and one that builds a folder no other checkout has may be linked to from that copy.
  The reviewer's packet then has no `tests.md`, only the commands, and a test of the change that none of them
  runs is still the reviewer's to run. The run itself claims a check that does not pass
  (`claims-tests.yaml`), and verifiers, who get `tests.md`, check that claim like any other. It also warns
  of the check, so `develop-task` is told of it whatever the verdict.
- The reviewer reads the ticket, its comments, the linked tickets and the pull request itself
  (HTML-comment-delimited bot blocks `<!-- NAME:start -->` … `<!-- NAME:end -->` in the PR
  description are replaced in the packet by a one-line note pointing to the pull request), and
  gets the Scope whole (with its `Base-SHA:` header stripped from job packets so only the run's real
  base and head revisions are used; the file on disk keeps `Base-SHA:`) and the owner's decisions;
  a request file never replaces the ticket.
- `review` returns numbered claims by JSON schema: `title`, `severity`, `where`, `what
  happens`, `why it matters`, `how to check`, `check run` (the check with its output, or why none was run), `base
  behaviour` (what the base revision does), `fix direction`, `not_read` (short items skipped for
  lack of context room), and `visible_change`: whether a user
  can see the change.
- `evidence` (chat) runs when `visible_change` is true or the review named a scenario in its warnings (`Scenario:`), and
  not for develop-task, the secondary run of a pair, or a reused review. On a change no user can see it may answer
  `not_needed` with a reason, which does not block `ready`. It uses the place of `stand`, or for a scenario that
  one cannot show a local stand, records each scenario with Playwright assertions, a video and screenshots,
  writes `evidence.yaml` (`status: done | skipped` + `reason`, and per scenario `name`, `ran_on`,
  `why`, `expected`, `video`, `screenshots`, `assertions`), and leaves the place to the verifiers. No place is
  `skipped`, never a question. With `done` it also holds `cases`, written before anything is recorded: for every
  surface the change touches its successful and failing ones (`surface`, `outcome`, `case`), each with the `file`
  that shows it or the `reason` it cannot be recorded.
- `watch` runs when `evidence.yaml` has media. Python cuts each video into frames
  (`steps_common.video_frames`, ffmpeg: scene changes, at least every 2 s, at most 24);
  the job compares the frames and screenshots with the request and the expected states,
  never timing or animation, and returns `defect` claims with `media: <video> @ mm:ss`,
  `where` as file:line or empty, and `same_as` for a review claim. It does not take `cases` for complete: a missing
  surface or case, a reason that does not hold, or a file that shows something else than it says is a claim with
  `about: recording`, which is not a finding against the code. In a review a confirmed one has the chat record
  once more, watched and checked again; what is still missing stands under `Not checked`, and the report cannot
  say `ready`. The verifier of such a
  claim gets the frames around that moment, the screenshots and `evidence.yaml` in its
  inputs. A watch claim that repeats a review claim is not checked alone (`findings.repeats`):
  the verifier of that claim gets it as what the recording shows of the same failure, with its
  frames, and the one verdict holds for both. Only a claim of its kind is a repeat: `same_as`
  that names a cut or a test gap is dropped, and the claim is checked as one of its own.
- `approach` is the "another solution" step it shares with brainstorm-task
  (`task_context.dispatch_solution`, one text). It gets the requirement, the Scope without its
  solution, mockup and history sections and without the places in the code its technical approach names (the five
  points of that approach stay; its `Base-SHA:` header is stripped from job packets), and the base, not the diff,
  and says how it would solve the task; a material
  difference from the diff becomes a claim, in `approach-compare`, which waits for the review and skips what it already claimed.
- `findings.py` owns the findings: assigns ids, strips severity, builds one verifier
  packet per claim, puts the claims in groups by the area of the code (about four in each, at most four
  groups), validates one verdict per id (`confirmed | did_not_hold_up |
  needs_a_decision | could_not_check`), renders the Findings block the board parses, and
  refuses to file a report while an id has no result.
- A judging job whose vendor did not carry it out, such as one that hit its usage limit in the middle, goes to another
  vendor (`replacing.py`): the next other one that is not under its reserve, then the author's own, with a mark in the
  report. This holds for the review, the independent solution, the comparison, `watch`, the verifiers, the check of a fix, and
  brainstorm-task's readers. A review that moves keeps the claims its first job wrote down, and shares no model with the
  review beside it. A verifier that failed or gave no usable answer is no verdict: when no vendor is left, the run stops with the
  reason and goes on later with the claims that wait. `could_not_check` is only what a verifier itself answers.
- Claims of review, approach and watch at one place, or a watch claim named by `same_as`, share one
  card that says who found it.
- `report` (chat): runtime, stand and visual checks that jobs cannot run, and the human
  parts of the report, with each video and its scenario and each watch finding with its
  moment under Visual evidence. A defect reproduced by a failed Playwright assertion in
  this step needs no verifier; a live re-check of a watch claim on the run's place
  is noted on its line and does not move it out of its verdict's section.
- A reused review carries `evidence.yaml` and its media.
- A review is keyed by the ticket, the base, the diff hash, the inputs, the size, the vendor and whether it is the
  second run of a pair, which records nothing: the same diff is not reviewed twice.
- Pair: `--pair-role primary|secondary`, `--no-analysis`, the comparing run, `second:
  true` in a trigger and the cross-review skill stay as launch properties.

## brainstorm-task

`context → goal → research → approaches → mockup → scope → challenge → approve → report`

| Step | Kind | small | standard | hard |
|---|---|---|---|---|
| context | python | on | on | on |
| goal | chat | on | on | on |
| research | chat | on | on | on |
| approaches | agent reader, second vendor, the text of review-task's `approach` | off | T3 high | T3 xhigh |
| mockup | chat (ui-mockup skill), `when: visual_choice` | on | on | on |
| scope | chat | on | on | on |
| challenge | agent reader, second vendor | off | T3 high | T3 high |
| approve | chat (autopilot: decide and mark; interactive: ask) | on | on | on |
| report | chat | on | on | on |

`approaches` is the shared "another solution" step: the same text and builder as in review-task,
with the goal added.

`challenge`: a reader writes develop-task's `contract.yaml` from the Scope alone and
lists everything it had to guess. Each guess is a hole in the Scope.

## No scheme

ui-mockup (an interactive loop around a build or Storybook), trim-diff (one review with
the simplicity file → verifier → fix), visual-evidence, triage-review, cross-review and
the posting skills stay plain skills.

## Removed, and what replaces it

| Removed | Replaced by |
|---|---|
| Reduction Pass and the `code-simplicity-review` role | the simplicity file for worker and reviewer; a simplification claim is verified like any other (apply the cut in a copy, run the tests) |
| pre-code cost check, the `plan` step | the Scope, which every size but `draft` has |
| second full Final Review after the fix | `final-check`: reviews of the fix alone |
| Final Review after the push | `review` before `push`; after it only the fix is reviewed |
| `test-review` role | a tests criteria file and "which tests are needed" in the Scope/contract |
| UI Bakery hardcode in `verify_diff.py` and `workflow_context.py` (`detect_uibakery`, `fetch_linear_context`) | commands in the contract; the chat reads the tracker with its own tools and writes `ticket.md` |
| the chat running commit, push, PR and the CI wait | python steps |
| verification rituals and emphasis in skill and role texts | goal, reason and criteria |

## project-master

- Starts `agent-dev|agent-review|agent-brainstorm start --headless …`.
- Knows run status `needs_user_input` and shows the question as a question, not as a
  failure.
- Reads run folders by the new layout; no hardcoded subfolder names beyond what
  `scheme.py` exports.
- Triggers keep their meaning: `second: true` starts a pair; prototype stays
  `$develop-task draft`.

## Order of work

1. review-task end to end: interpreter, findings, board status, pair.
2. develop-task.
3. brainstorm-task.
4. Delete the removed roles; rewrite skill and role texts; README.
