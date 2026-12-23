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
  P3 included, goes to `finding-verifier`, which tries to disprove it by running a check.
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
- `parallel_with: <step name>` runs two neighbouring steps at once (review ‖ approach).
- `tracker: false` on a `reader` step runs it without the tracker, as `dispatch --no-tracker` does;
  any other reader may read the tracker. Brainstorm's `challenge` has it: it judges the Scope alone.
- `when:` / `unless:` name a registered predicate (`scope_exists`, `visible_change`,
  `visual_choice`, `needs_evidence`, …). Unknown names fail validation at load.
- Tiers are in the table below. T4 only when the developer names it for a run
  (`--tier-ceiling`/trigger `model:`), never from a scheme.
- A size also selects the runner's budget profile.
- Validation at load: unknown keys, unknown step functions, roles, conditions and sizes
  are errors with the file and the step name.

Editing a file under `skills/` installs at once; a change under `agent-runner/` waits for
idle runs. That is why order and tiers live in the scheme and behaviour in Python.

## The interpreter

One module (`scheme.py`) for all three skills. The steps are Python modules:

| Module | Holds |
|---|---|
| `steps_develop` | the steps of develop-task |
| `develop_work` | the worktree of a run, the worker's session, the contract's checks, commits and merges |
| `develop_fix` | the nested reviews, what of their findings is fixed, and the check of a fix |
| `steps_review`, `findings` | the steps of review-task; the claims and their verdicts |
| `steps_brainstorm` | the steps of brainstorm-task |
| `task_context` | what every scheme shows its jobs of the task (ticket, Scope, decisions), and the "another solution" step |
| `review_access` | what a reviewer may read by itself |
| `vendor_routing` | where reviews run under the reserve |
| `vendor_codex` | Codex, beside `vendor_claude` and `vendor_gemini` |

Commands: `agent-dev`, `agent-review`,
`agent-brainstorm`, each with `start`, `next`, `status`, `promote` (develop only).

- `start` creates the run folder and `run.yaml` (skill, size, target, workspace, vendors,
  mode, ceiling), then behaves like `next`.
- `next` runs every consecutive python, agent and nested step and returns only at a chat
  step, at a stop, or at the end. Consecutive chat steps are delivered together.
- Two modes of the same loop:
  - interactive: a chat called the command. At a chat step the command prints the packet
    (step text + paths of the files to read + the artifact to write) and exits 0. The
    chat does the step, writes the artifact, calls `next` again. Long `next` calls are run
    by the chat as a background command.
  - headless (`--headless`, used by project-master): the interpreter is the parent. At
    the first chat step it starts one chat with `run_chat.start`, at later ones it
    continues it with `run_chat.resume`. No chat process exists while jobs run or while
    Python waits for CI. A chat never parents a long step.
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
  3 needs user input, 1 failed.
- `status` prints the scheme with each step's state, size, tier and usage.
- Stands are taken and released by the step that needs them
  (`agent-projects stand take/done`), and the interpreter guarantees `stand done` at run
  end and on failure.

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

- 15% reserve. A review whose vendor is not installed, is below the reserve or has limits that
  cannot be read goes to the next other vendor with no review of this change yet, and when there is none, to the chat's own
  vendor in a clean session. The own vendor's limit is not asked.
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
  one's vendor (`--main-vendor`) and follows the same rules against it. A pair succeeds only when
  both reviews finished.
- A vendor without the tracker, which is Codex, says in its warnings what it could not read. A
  nested review gets the ticket's text the chat saved (`ticket-text.md`) as well.
- Jobs are told their time and token limits in the task text; the hard limits stay as a
  safety net and end the step with `needs_user_input`.
- Agents in unattended runs have a place in their output to report a problem with the
  harness itself; the interpreter copies these into the report's Details as
  `The harness:` lines, never into Suggestions.
- A review job that stops at its context limit is recorded by the runner
  (`stopped_at_limit`); the report gets a `> Partial review` line on top and its
  Verdict must say `partial review: not read <what>`.
- A reviewer has a context budget of its own (`REVIEWER_BUDGETS`): on `hard` 480k tokens before it
  is asked to finish, where a reader has 420k, and 180 seconds to write its last answer. The
  budget holds the context, not the sum of tokens a job spends.
- The verifier gets the claims of a stopped review's last answer and the claims it saved while it
  worked. A saved claim is one with a final claim when both have the same kind and title, name a common
  file and tell what happens in mostly the same words (`findings.add_saved`); line numbers do not count.
  The final wording wins, and what only the saved one says was run or seen on the base is added to it.
  Any other saved claim stays a claim of its own.

## Roles

Five role files in `agents/`. A role sets permissions, not a topic; what to do is the
step text beside the scheme.

| Role | Writes | Reads by itself |
|---|---|---|
| `implementation-worker` | the task worktree, as the only writer | the packet; no tracker |
| `reviewer` | a disposable copy of the change, where it runs tests and probes | the tracker, GitHub (the pull request, its threads and checks, linked ones), the preview the packet names |
| `finding-verifier` | a disposable copy per claim; never sees severity | the packet; no tracker, no network |
| `reader` | nothing: approaches, comparison, challenge, the recording, diagnosis | the tracker, unless the step says `tracker: false` |
| `project-check` | nothing: project-master's classifier | the packet |

Removed: `approach-planner`, `code-simplicity-review`, `test-review`, `diagnosis-review`.
Simplicity rules live in one file, `skills/review-task/criteria/simplicity.md`, given to
the worker before the code and to the reviewer as part of the definition of done. No
per-hunk accounting.

## develop-task

`context → scope → contract → prepare → implement → verify → commit → review → fix → recheck →
push → checks → evidence → closeout`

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
| recheck | python | on | on | on | off |
| push | python | on | on | on | draft PR |
| checks | python | on | on | on | off |
| evidence | chat, `when: visible_change` | on | on | on | off |
| closeout | chat | on | on | on | on |

- `context`: git snapshot, the request, and the newest local Scope of the ticket, however old.
- `scope` (chat): without a local Scope the chat saves the one the ticket holds, whole, or runs
  brainstorm-task in autopilot (its short form for `small`) and goes on by itself. The Scope
  goes whole to the worker and the reviewers, with the files of its modules that changed since
  its `Base-SHA`; a Scope of the ticket without that header is kept too, and the run says that
  those changes could not be listed. `scope.md` is taken from a finished brainstorm-task run, or from the
  ticket with a first line `Scope-source:` that says where it stands there, and then needs a goal and
  requirements. The run stops with a question when a requirement of the ticket or a decision
  of the developer would have to change, or when the Scope proves wrong during the work.
- `contract` (chat) writes `contract.yaml`: `criteria` (the definition of done of a
  draft; refused beside a Scope, which holds the requirements), `owned_paths`,
  `verify` (list of `{name, cwd, argv}`; argv lists only, no shell, cwd inside the
  repository; includes the existing specs of the files to change), `commit_message`,
  `branch`, `base`, `pr` (`title`, `body_file`, `draft`), `wait` (optional argv of the
  repository's own wait command), `setup` (optional argv run once in a new worktree),
  `visible_change`. Before writing it the chat reads the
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
  with the raw output, twice; then stop.
- `commit`: python, with hooks. Never `--no-verify`.
- `review`: full nested review-task runs on the local branch, each on its own vendor, in
  `review/`, `review-2/` and `review-3/`; no comparing run. A `small` run whose diff has 600
  changed lines or more is reviewed as `standard`. On an open pull request only this run's
  changes are reviewed.
- `fix`: the same worker session gets the confirmed findings that are new in this change: defects
  P0-P2 and `simpler` cuts, in the reviewer's words. A suggested fix is advice, and the worker may
  answer `not reproduced` with what it ran. P3 defects, `test` claims and older problems go to
  `not-fixed.yaml`, and the report must name each by its id, such as `review-2/F3`.
- `recheck`: a round is the contract's checks, each finding's own check again on T3, and, when
  the fix changed production code (every file that is not certainly a test), a review of the fix by the vendors of reviews 1 and 2:
  the diff of the fix and everyone who uses what it changed, against the behaviour before the fix
  and before the pull request. A finding still there, or a new confirmed P0-P2 defect, gets a
  second fix and a round of its own; a new cut goes to `not-fixed.yaml`. What is open after that stops the run, and nothing is pushed.
- `push`: python; push and PR with the contract's settings.
- `checks`: python waits at zero tokens with a deadline and a cap on wake-ups. With no
  `wait` command it polls `gh pr checks` and decides itself. With a repository `wait`
  command each exit's raw output is handed to the chat, which answers
  `wait | fix | sync | done | stop`. Red checks → one fix → stop. `sync` merges
  `origin/<base>` with the hooks, runs `verify` and pushes; conflicts get one worker turn. A fix
  of red checks goes through the rounds of `recheck` before it is pushed. So does a merge of the target
  in which the worker changed production code, in a file that conflicted or in any other, also when the
  target's version won. Its reviewers and verifiers compare with the head before the merge too, so what
  a resolution lost is not taken for an older problem. The state holds this duty from before the merge
  commit until the review is done, and nothing is pushed while it does. When nothing of the change is left, the run stops.
- `evidence`: chat step with the visual-evidence skill, when something is visible to the
  eye. After `checks`, before handoff.
- `closeout`: the report goes to a file and to the chat always; plus whatever the
  repository's rules require.
- `promote`: turns a finished draft run into `standard` (or the named size); it re-enters
  at `verify`, and the reviews run before the push that makes the PR ready. They judge by the
  ticket and by a Scope it has by then; the draft's `criteria` do not reach them, and leave
  the contract when a Scope comes.

## review-task

`context → checkout → tests → review → approach → evidence → watch → verify-findings → report`

| Step | Kind | small | standard | hard |
|---|---|---|---|---|
| context | python | on | on | on |
| checkout | python (disposable copy at the head) | on | on | on |
| tests | python: runs the change's tests, attaches the output | on | on | on |
| review | agent reviewer in its own copy, the run's vendor | T3 high | T3 high | T3 xhigh |
| approach | agent reader, blind to the diff, at the base | off | T3 high | T3 high |
| evidence | chat (visual-evidence skill), `when: needs_evidence`, `unless: reused` | on | on | on |
| watch | agent reader on the recording's frames, `when: evidence_media`, `unless: reused` | T2 medium | T2 high | T2 high |
| verify-findings | python → finding-verifier jobs | T3 high | T3 high | T3 high |
| report | chat | on | on | on |

- One run = one reviewer on the run's own vendor + its own verifier. A run inside develop-task is
  the same run: only the recording and the report are left out, which develop-task makes itself.
- The reviewer reads the ticket, its comments, the linked tickets and the pull request itself, and
  gets the Scope whole and the owner's decisions; a request file never replaces the ticket.
- `review` returns numbered claims by JSON schema: `title`, `severity`, `where`, `what
  happens`, `why it matters`, `how to check`, `check run` (the check with its output, or why none was run), `base
  behaviour` (what the base revision does), `fix direction`, and `visible_change`: whether a user
  can see the change.
- `evidence` (chat) runs only when `visible_change` is true, and not for develop-task, the
  secondary run of a pair, or a reused review. It takes a stand from the run's
  `checkout/`, records each scenario with Playwright assertions, a video and screenshots,
  writes `evidence.yaml` (`status: done | skipped` + `reason`, and per scenario `name`,
  `expected`, `video`, `screenshots`, `assertions`), and releases the stand. No stand is
  `skipped`, never a question.
- `watch` runs when `evidence.yaml` has media. Python cuts each video into frames
  (`steps_common.video_frames`, ffmpeg: scene changes, at least every 2 s, at most 24);
  the job compares the frames and screenshots with the request and the expected states,
  never timing or animation, and returns `defect` claims with `media: <video> @ mm:ss`,
  `where` as file:line or empty, and `same_as` for a review claim. The verifier of such a
  claim gets the frames around that moment, the screenshots and `evidence.yaml` in its
  inputs, and no stand.
- `approach` is the "another solution" step it shares with brainstorm-task
  (`task_context.dispatch_solution`, one text). It gets the requirement, the Scope without its
  solution, mockup and history sections and without the places in the code its technical approach names (the five
  points of that approach stay), and the base, not the diff, and says how it would solve the task; a material
  difference from the diff becomes a claim.
- `findings.py` owns the findings: assigns ids, strips severity, builds one verifier
  packet per claim, validates one verdict per id (`confirmed | did_not_hold_up |
  needs_a_decision | could_not_check`), renders the Findings block the board parses, and
  refuses to file a report while an id has no result.
- Claims of review, approach and watch at one place, or a watch claim named by `same_as`, share one
  card that says who found it.
- `report` (chat): runtime, stand and visual checks that jobs cannot run, and the human
  parts of the report, with each video and its scenario and each watch finding with its
  moment under Visual evidence. A defect reproduced by a failed Playwright assertion in
  this step needs no verifier; a live re-check of a watch claim on the chat's own stand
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
| second full Final Review after the fix | `recheck`: reviews of the fix alone |
| Final Review after the push | `review` before `push` |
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
