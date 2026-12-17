# Schemes: how develop-task, review-task and brainstorm-task run

This file is the architecture of the flow layer.
There is one user of this repository, so nothing here keeps compatibility with the old
commands, flags, state files or run folders.

## Goals

- A skill's flow is a short list of steps in `skills/<skill>/scheme.yaml` that the owner
  can read, reorder, add to and drop, and tune by task size. Reordering steps never means
  editing Python.
- One implementation pass instead of several rounds: the review happens before the first
  push, a failed check goes straight back to the worker, and there is one fix round.
- Model tokens are spent on decisions only. Everything deterministic (git, running
  checks, waiting for CI, building packets, validating results, filing reports) is Python.
- Skills are universal. No repository, tracker or posting knowledge lives in the runner
  or in a skill. The repository's own rules (for example a `develop-please` skill) are
  read by the chat at run time. The only per-repository thing on our side is a
  `references/<repo>.md` file with exceptions.

## Fixed rules

- Agents are console runs through the runner (`run_dispatch.dispatch`, `run_chat`), on two
  vendors: the main one (chat and worker) and the second one (review, second opinion).
  No native subagents.
- The vendor layer (`agent_vendors.py`, `vendor_*.py`, `run_manifest.py`,
  `run_dispatch.py`, `run_chat.py`) is built on, not redesigned.
- The worker is dumb: it implements what the contract says. It never runs the verify step
  and never decides scope.
- In a review nobody but the verifier may drop a finding. Every claim of a reviewer,
  P3 included, goes to `finding-verifier`, which tries to disprove it by running a check.
  Python enforces this, not prose.
- A double review is two full independent review-task runs on two vendors, each with its
  own verifier, plus a comparing run. It is a property of the launch, not of the scheme.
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
  - name: plan
    agent: reader          # agent step: role
    vendor: second         # main | second
    unless: fresh_scope    # optional registered condition; also `when:`
    sizes:                 # per size: tier + effort; a size not listed = step is off
      standard: {tier: T3, effort: high}
      hard: {tier: T3, effort: xhigh}
  - name: contract
    chat: true             # chat step: a decision by the main chat
    artifact: contract.yaml
  - name: review
    run: review-task       # nested scheme
    sizes: {small: {size: small}, standard: {size: standard}, hard: {size: hard}, draft: {size: small}}
```

- Step kinds: `python` (default; no model of its own, but it may dispatch agents and may
  hand a question to the chat), `agent` (one console job: role + vendor + tier + effort +
  the text in `skills/<skill>/steps/<name>.md`), `chat` (a decision; the packet is
  `skills/<skill>/steps/<name>.md`; the step is done when its `artifact` exists in the run
  folder and passes the registered validator, if any), `run` (a nested scheme).
- `sizes` on a python or chat step is a plain list of sizes it runs on; omitted = all.
- `parallel_with: <step name>` runs two neighbouring steps at once (review ‖ approach).
- `tracker: false` on a `reader` step runs it without the tracker, as `dispatch --no-tracker` does;
  any other reader may read the tracker. Brainstorm's `challenge` has it: it judges the Scope alone.
- `when:` / `unless:` name a registered predicate (`fresh_scope`, `visible_change`,
  `visual_choice`, `fix_changed_logic`, …). Unknown names fail validation at load.
- Tiers: T2 = Sonnet / Hydrogen, T3 = Opus / Neon. T4 (Fable / Neon xhigh) only when the
  developer names it for a run (`--tier-ceiling`/trigger `model:`), never from a scheme.
- A size also selects the runner's budget profile.
- Validation at load: unknown keys, unknown step functions, roles, conditions and sizes
  are errors with the file and the step name.

Editing a file under `skills/` installs at once; a change under `agent-runner/` waits for
idle runs. That is why order and tiers live in the scheme and behaviour in Python.

## The interpreter

One module (`scheme.py`) for all three skills. Commands: `agent-dev`, `agent-review`,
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

- Vendor order: Claude first, Gemini second; `main` = the chat's vendor, `second` = the
  other one.
- 15% reserve. When the second vendor is below reserve:
  - a single review runs on the main vendor in a clean session, with a mark in the report;
  - in a pair, the second review runs on the same vendor on a different model not higher
    than the first one (first on Opus → second on Sonnet), with a mark on the board and
    in the report. Never silently.
- Jobs are told their time and token limits in the task text; the hard limits stay as a
  safety net and end the step with `needs_user_input`.
- Agents in unattended runs have a place in their output to report a problem with the
  harness itself; the interpreter copies these into the report's Details as
  `The harness:` lines, never into Suggestions.
- A review job that stops at its context limit is recorded by the runner
  (`stopped_at_limit`); the report gets a `> Partial review` line on top and its
  Verdict must say `partial review: not read <what>`.

## Roles

Four role files in `agents/`. A role sets permissions, not a topic; what to do is the
step text beside the scheme.

- `implementation-worker` — the only writer in the task worktree.
- `finding-verifier` — writes checks in a disposable copy; never sees severity.
- `reader` — read-only: reviewer, planner, approach, challenge, diagnosis.
- `project-check` — project-master's classifier.

Removed: `approach-planner`, `code-simplicity-review`, `test-review`, `diagnosis-review`.
Simplicity rules live in one file, `skills/review-task/criteria/simplicity.md`, given to
the worker before the code and to the reviewer as part of the definition of done. No
per-hunk accounting.

## develop-task

`context → plan → contract → implement → verify → commit → review → fix → recheck →
push → checks → evidence → closeout`

| Step | Kind | small | standard | hard | draft |
|---|---|---|---|---|---|
| context | python | on | on | on | on |
| plan | agent reader, second vendor | off | T3 high | T3 xhigh | off |
| contract | chat | on | on | on | on |
| implement | agent worker, main vendor | T2 medium | T2 high | T3 high | T2 medium |
| verify | python | on | on | on | on (lint, types, one fast test) |
| commit | python | on | on | on | on |
| review | nested review-task | small | standard | hard: two runs, one per vendor | small, report only |
| fix | python (worker session) | on | on | on | off |
| recheck | python | on | on | on | off |
| push | python | on | on | on | draft PR |
| checks | python | on | on | on | off |
| evidence | chat, `when: visible_change` | on | on | on | off |
| closeout | chat | on | on | on | on |

- `context`: git snapshot, the request, a fresh Scope from brainstorm-task if one exists.
- `plan` is skipped when a fresh Scope exists (`unless: fresh_scope`).
- `contract` (chat) writes `contract.yaml`: `criteria` (definition of done), `owned_paths`,
  `verify` (list of `{name, cwd, argv}`; argv lists only, no shell, cwd inside the
  repository; includes the existing specs of the files to change), `commit_message`,
  `branch`, `base`, `pr` (`title`, `body_file`, `draft`), `wait` (optional argv of the
  repository's own wait command), `setup` (optional argv run once in a new worktree),
  `visible_change`. Before writing it the chat reads the
  repository's rules. One precedence sentence governs: our skill owns implement, verify,
  review and fix; everything that touches the remote and the tracker is done the way the
  repository says. `contract.py` validates the file.
- `implement`: one worker session per run; the packet is the contract, the plan or Scope,
  and the simplicity, tests and cost criteria files.
- `verify`: runs the contract's commands. A failure goes back to the same worker session
  with the raw output, twice; then stop.
- `commit`: python, with hooks. Never `--no-verify`.
- `review`: nested review-task on the local branch, on the second vendor. On `hard`: two
  nested runs, one per vendor, union of confirmed findings, no comparing run.
- `fix`: one round, same worker session, confirmed findings only; then commit.
- `recheck`: reruns `verify`, the specs of touched files and each finding's own check;
  when the fix changed production logic, one fresh review of only the fix diff and the
  callers of changed code. No second full review. Anything still open → stop.
- `push`: python; push and PR with the contract's settings.
- `checks`: python waits at zero tokens with a deadline and a cap on wake-ups. With no
  `wait` command it polls `gh pr checks` and decides itself. With a repository `wait`
  command each exit's raw output is handed to the chat, which answers
  `wait | fix | sync | done | stop`. Red checks → one fix round → stop. `sync` merges
  `origin/<base>` with the hooks, runs `verify` and pushes; conflicts get one worker turn.
- `evidence`: chat step with the visual-evidence skill, when something is visible to the
  eye. After `checks`, before handoff.
- `closeout`: the report goes to a file and to the chat always; plus whatever the
  repository's rules require.
- `promote`: turns a finished draft run into `standard` (or the named size); it re-enters
  at `verify`, and the review runs before the push that makes the PR ready.

## review-task

`context → checkout → tests → review → approach → evidence → watch → verify-findings → report`

| Step | Kind | small | standard | hard |
|---|---|---|---|---|
| context | python | on | on | on |
| checkout | python (disposable copy at the head) | on | on | on |
| tests | python: runs the change's tests, attaches the output | on | on | on |
| review | agent reader, the run's vendor | T2 high | T3 high | T3 xhigh |
| approach | agent reader, blind to the diff, at the base | off | T3 high | T3 high |
| evidence | chat (visual-evidence skill), `when: needs_evidence`, `unless: reused` | on | on | on |
| watch | agent reader on the recording's frames, `when: evidence_media`, `unless: reused` | T2 medium | T2 high | T2 high |
| verify-findings | python → finding-verifier jobs | T2 high | T3 high | T3 high |
| report | chat | on | on | on |

- One run = one reviewer on the run's own vendor + its own verifier.
- `review` returns numbered claims by JSON schema: `title`, `severity`, `where`, `what
  happens`, `why it matters`, `how to check`, `fix direction`, and `visible_change`:
  whether a user can see the change.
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
- `approach` gets the requirement and the base, not the diff, and says how it would solve
  the task; a material difference from the diff becomes a claim.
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
- A review is keyed by the diff hash, the inputs, the size, the vendor and whether it is the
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
| approaches | agent reader, second vendor | off | T3 high | T3 xhigh |
| mockup | chat (ui-mockup skill), `when: visual_choice` | on | on | on |
| scope | chat | on | on | on |
| challenge | agent reader, second vendor | off | T3 high | T3 high |
| approve | chat (autopilot: decide and mark; interactive: ask) | on | on | on |
| report | chat | on | on | on |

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
| pre-code cost check | `plan` on standard and hard |
| second full Final Review after the fix | `recheck` |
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
