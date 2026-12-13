# Agent Runner Backend

Read this completely when the backend is `runner`, and before the first job off the
home vendor (the Vendor section of the skill). Without the runner backend, read Resolve The Command,
Dispatch A Job (its `--no-manifest` form), Claude, Antigravity, And Codex Engines, and Wait And Interpret,
and skip every other `agent-run-manifest` step.

The run manifest belongs to a `develop-task` run: `init` reads the latest unquoted
`develop-task` invocation (honoring any `M` / `E <model>` ceiling), and falls back cleanly
to the latest human user message as `adaptive` when the chat did not type `develop-task`
literally. Any other skill that runs alone, such as
`brainstorm-task`, `review-task`, or `trim-diff`,
dispatches each job with `--no-manifest`, also with the runner backend: it reads only
the sections named above for a run without one, and skips every other
`agent-run-manifest` step, such as `init`, `usage`, `reconcile`, and `finish`. Inside a
develop-task run it uses that run's manifest.

## Resolve The Command

Resolve one `agent-runner` once per run, in this order: an exact path the user
supplied, the nonempty `CODEX_AGENT_RUNNER` variable,
`${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-runner`, then `PATH`. Take
`agent-run-manifest`, `agent-projects`, `agent-dev`, `agent-review`, and
`agent-brainstorm` from the same directory, then from `PATH`. Require `--help` on the
required binaries to succeed before starting. Do not install, upgrade, or repair them from
inside the workflow. If `agent-runner` or `agent-run-manifest` is missing, fail closed
and report it; only an explicit user instruction selects direct subagents.

### Blueprint CLI Companion Commands

`agent-dev`, `agent-review`, and `agent-brainstorm` wrap `run_dispatch`, `run_chat`,
`verify_diff`, and quota-aware multi-vendor selection (`vendor_routing.py`) with atomic
`state.yaml` persistence and zero-LLM Linear/GitHub/git prefetching (`workflow_context.py`).
Every inner chat spawned by a Blueprint CLI receives `AGENT_WORKFLOW_INNER=1` (in addition
to `AGENT_RUNNER_HEADLESS_CHAT=1`) via per-call `extra_env` without mutating global
`os.environ`, preventing recursive re-invocation. Outside a live develop-task chat
transcript (shell or `project-master` trigger), `agent-run-manifest init --blueprint-run-id <id>`
records a verifiable stated policy; inside a live chat session with a develop-task
transcript, `init` always verifies and enforces the real transcript ceiling (`M`/`E`).

## Initialize The Run And Model Policy (Manual / Headless Fallback)

Interactive `develop-task` runs use `agent-dev bootstrap` (which calls `init` and writes
`run.yaml` automatically). Use the manual `agent-run-manifest` commands below only when
running without the `agent-dev` Blueprint CLI (manual fallback or direct headless chat):

Once the target worktree is known, before the first job:

```bash
agent-run-manifest init --workspace /absolute/worktree/path
```

Check its exit status before using the output: on failure it prints nothing, and a
later `sed` or `cat` on the empty path waits on stdin forever. On success it prints the
absolute `run.yaml` path in a new private temporary directory; keep it for every later
call.

In Antigravity, `init --workspace <path>` reads the Antigravity session transcript
automatically when `ANTIGRAVITY_CONVERSATION_ID` is set and the transcript is on disk;
if no transcript is available, write the user's `$develop-task` message verbatim to a
file and pass `--invocation-file <file> --main-model <its own model id>`.

`init` reads the latest unquoted develop-task invocation from real user messages, in
the rollouts for `CODEX_THREAD_ID`, the Claude transcript for `CLAUDE_CODE_SESSION_ID`,
or the Antigravity transcript for `ANTIGRAVITY_CONVERSATION_ID`; never delete or move those files. It resolves `D` (an alias for
the single matrix; `A` is rejected), `M` (the model of the invocation turn), and `E
<model>`; without them the policy is `adaptive`. For a plain-language limit, pass your
reading as `--mode main_ceiling` or `--mode explicit_ceiling --maximum-model Haiku`; these
cannot contradict explicit parameters, and never pass an invented or default policy over
a recognized one. Report the resulting policy before the first job. A missing source,
ambiguous invocation, unsupported ceiling, or conflict fails before the run exists:
recover the evidence, not an unconstrained substitute.

The helper owns `run.yaml`; never write it, add job entries, or create job directories by
hand. Its fields are in [`run-manifest-schema.md`](run-manifest-schema.md), read only when
you need one. Workers never receive orchestration paths. The matrix, policy, and source
are fixed for the run; do not copy a manifest to another chat to bypass them.

## Dispatch A Job

Write the job packet to a file outside the worktree, with the file tool and not with a
shell here-document, then run one foreground command per job:

```bash
agent-run-manifest dispatch /absolute/run.yaml --role implementation-worker \
  --profile standard --contract-revision 1 \
  --prompt-file /absolute/packet.md
```

To continue the same worker in a live session for a Reduction Pass cut, lint/test fix, or
Final Review delta-fix inside the same `contract_revision`:

```bash
agent-run-manifest dispatch /absolute/run.yaml --role implementation-worker \
  --profile standard --contract-revision 1 --resume-job 001-implementation \
  --prompt-file /absolute/followup-packet.md
```

It routes the model and effort from the matrix, picks the vendor and its peer
model, applies the run's ceiling, builds the task from the canonical role file
`${CODEX_HOME:-$HOME/.codex}/agents/<role>.toml` with the runner output envelope, sets
permissions and context budgets for the role and profile, registers the job, runs it,
reconciles the manifest, and prints the job, route, model, status, `session_id`,
`context_peak_tokens`, summary, result path, and role report. When a safety refusal stops a routed Fable job, it reruns the
job on Opus xhigh and prints the rerun, with the refused job under `refused`; Fable's own
usage limit reruns it the same way, under `fable_limit`. `agent-run-manifest route` takes the role, profile, and routing
flags (and `--ceiling`) and prints the route without running anything.

- `--role`: the 7 active roles — `implementation-worker`, `approach-planner` (brainstorm
  discovery, Two Plans, `Standard+` Rev 1 blind planning without a fresh Scope, and blind
  PR Architecture & Scope Sanity),
  `code-simplicity-review` (conditional Reduction Pass and `review-task` / `trim-diff`),
  `test-review` (`review-task` and validation audits), `finding-verifier`,
  `diagnosis-review`, and `project-check` (`project-master` triggers).
- `--resume-job <job_id>` (`implementation-worker` with `run.yaml` only): reuses the prior
  worker's persisted session (`--resume` on Claude, `--conversation` on Antigravity,
  `thread_resume` on Codex) when it is inside the same `contract_revision`, on the same
  model, and its prior `context_peak_tokens < 200,000`. Otherwise `dispatch` cleanly falls
  back to a fresh session and reports `resume_fallback_reason` in stdout YAML.
- A `finding-verifier` job is the only reviewer that may write: it adds temporary tests
  and probes to check a review finding. Pass `--role finding-verifier --profile <p>
  --no-manifest --workspace /absolute/repo --ephemeral-copy` (optionally with
  `--ref <sha|branch>` to check out a specific commit or `origin/dev` instead of overlaying
  uncommitted `HEAD` edits) — **never pass `--for`** to `finding-verifier` (`--for` applies
  only to specialists, and `finding-verifier` already routes to the review tier and onto
  the other vendor under `--vendor cross` automatically). `dispatch` creates an isolated
  detached git worktree copy (with `node_modules` linked and `front/dist` created as a real
  writable directory with donor outputs linked inside, excluding `test-out`/`out-tsc` so
  Karma writes stay inside the copy), preserves any `probes/` scripts under `probes_dir`,
  and removes the copy automatically on exit (or pass a separate manual disposable copy as
  `--workspace`). It has no network and takes the review tier of the profile.
- `--include-diff <base | base..head>`: attaches `git diff --stat` and splits the filtered
  patch into `### Production Diff` and `### Test Diff` (working tree + untracked new files
  against `<base>`, or committed `<base>..<head>`, excluding lockfiles/snapshots). When a
  large test suite pushes the combined diff past `60 KB`, production hunks (`<= 60 KB`) stay
  inline in the prompt while `test-diff.patch` (and `prod-diff.patch` if production alone
  exceeds `60 KB`) spills to an attached `--read-dir` folder so reviewers inspect production
  changes immediately without drowning in spec boilerplate.
- `--requirements-file <path>` and `--attach-report <job_id_or_path>` (repeatable): attach
  source requirements and prior job reports directly in Python without reading or
  rewriting 20–40 KB reports through main's context. Note that `dispatch` saves each full
  report to `report_path` (`.report.md`), extracts decision fields under `decisions`,
  and truncates stdout `report` past 1,200 chars unless `--print-report` is passed.
- `--read-dir <directory>`: a directory outside the worktree the job may read, repeatable.
  A job reads only its worktree, so pass the folder of every file that the packet names
  and that lies outside it: a saved diff, a log, a report, a file in the chat's
  scratchpad. Without it the job answers "permission denied" and reviews without the
  file. Name the files by absolute path in the packet, or put them inside the worktree
  instead.
- `--profile`: the confirmed Execution Profile. For `diagnosis-review`, it is the profile
  of the unresolved cause, not of the task.
- `--slice visual|prose|critical-combined|exceptional`: the slice type for `implementation-worker`.
- `--for review` (legacy alias `--for postflight`) or `--for diagnosis`: applies **only** to
  the two specialists (`code-simplicity-review` and `test-review`). Never pass `--for` to
  `finding-verifier`, `diagnosis-review`, `approach-planner`, or `implementation-worker` —
  `finding-verifier` and `diagnosis-review` already take the review/diagnosis tier (and move
  to the other vendor under `--vendor cross`) automatically. Specialists route to `T2 high`
  (`sonnet` / `hydrogen` / `terra`) on `standard` and `deep` (`T2 medium` on `fast`, review
  tier on `critical`/`exceptional`, and diagnosis tier under `--for diagnosis`).
- `--lookup [low|medium|high]`: a specialist's bounded factual lookup on T1 (`haiku` / `hydrogen` / `luna`).
- `--vendor auto|home|cross|codex|claude|gemini`: the run's vendor choice; pass it to every job. `gemini` is Google's Antigravity (the `agy` CLI). `auto`
  (default) keeps every job on the home vendor, `cross` sends `finding-verifier`, `diagnosis-review`, and `--for review|diagnosis` specialists to the other vendor (with automatic 15% usage-reserve fallback), and a vendor name sends every job there.
- `--model` and `--effort` with `--reason`: a promotion or explicit override; the ceiling still applies.
- `--contract-revision` is required with `run.yaml`; `--approved-by-preflight` is optional legacy metadata (pass an `approach-planner` job ID when one ran, or omit when skipped). Increment `--contract-revision` only on a true `replan` or major scope change.
- `--runner <path>`: an exact runner path the user supplied.
- `--unrestricted`: full access and network for a writer, only when the user explicitly
  allowed unrestricted execution. Never broaden a job because it needs network or an
  approval; ask the user instead.

After every implementation or fix job, run deterministic verification at zero LLM cost:

```bash
agent-projects verify-diff --base origin/dev --cwd /absolute/worktree [--title "<PR title>"] [--record-ticket UIB-123]
```

It reports `status: pass|fail`, `base_behind`, prod vs test diff sizing, `bloat_warning`
(`total_changed > 400`, `files_total > 12`, or `test_changed >= 150` and `> 2× prod_changed`),
`reduction_pass_recommended` (`prod_changed > 80`, `prod_files_count > 3`, `test_changed > 200`,
or `bloat_warning`), commitlint, UI Bakery `lint:ts` (chunked per project
with 6 GB heap), `lint:styles`, `chat:tsc`, Storybook `tsc`, and Python syntax checks.

The packet holds what the role needs: requirements revision, IDs, exact excerpts, sources,
and amendments apart from the hypothesis, the contract revision, and for the writer the
Implementation Contract. Every job gets its own immutable job directory; read-only reviewers
always start fresh, while `implementation-worker` reuses its live session via `--resume-job`
when inside the same revision and `< 200k` context.

Without the runner backend, use `dispatch --no-manifest --workspace /absolute/worktree
[--ceiling <model>]` with the same role and routing flags. It writes a private task, runs it,
and prints the same summary, with no manifest.

## Claude, Antigravity, And Codex Engines

A `claude-*` model runs through the runner's Claude Code engine, a `gemini-*` model runs
through the Antigravity (`agy`) engine, and a `gpt-*` model runs through Codex, all with
the same schemas, permissions, worktree lock, and results. The Claude engine
needs a signed-in `claude` on `PATH` or `AGENT_RUNNER_CLAUDE_BIN`. Its Bash runs in Claude's
sandbox, which blocks writes and network for read-only jobs and fails the job when it cannot
start (for example on Linux without bubblewrap). A Claude writer may use Unix sockets and
`/tmp`, so Karma and JVM tests with Mockito run, but it cannot reach Docker, its own run
directory, or the network, including services on the machine's own ports. The sandbox denies
shell expansions such as `$?` and `VAR=value` prefixes, so the runner tells Claude jobs to run
plain commands and gives a writer a scratch directory for scripts. Claude and Antigravity jobs
keep the profile's context budget as Codex jobs do: past the soft limit the runner asks a Claude
job for a checkpoint (Antigravity cannot take a message mid-run, so it gets none), past the hard
limit or the grace it stops the session, and a fresh one continues from the checkpoint or the
last progress, up to the attempt limit, then `context_exhausted`; Claude's own compaction is set
above the hard limit. A chat (`agent-run-manifest chat`) gets the same per turn with the `deep`
budget, or `--profile`, and keeps the newest session for `chat-resume`. Run `agent-runner`
outside the Codex sandbox: both engines need network access.

## Wait And Interpret

Dispatch runs in the foreground and prints only when the job ends; silence is expected.
In Claude Code, `references/claude-code.md` says which jobs to start in the background
and which in the foreground, and the rest of this paragraph does not apply. In Codex,
apply the Silent Long-Poll Discipline. When the host exposes the `functions.exec` wrapper,
start the command with this first line:

```javascript
// @exec: {"yield_time_ms": 300000}
```

If the transport yields, stay on the same handle with the longest accepted wait:
`write_stdin` with empty `chars` for a `session_id`, or `functions.wait` for a `cell_id`. Do
not read partial results, repository state, or runner files during the wait.

A nonzero `runner_exit` means no reliable result: stop and report stderr. A
`reconcile_error` or `result_error` is an orchestration error: keep the task and result, fix
only main-owned metadata in a new safe action, and do not claim completion. Otherwise read
`execution_status`:

- `completed`: interpret the role report. It is never approval or success by itself;
- `blocked`: the role could not execute or the writer returned `replan_required` or
  `blocked`; read the report and stop or replan;
- `failed`, `interrupted`, `context_exhausted`: keep the artifacts and decide whether the
  evidence permits a new job;
- `worktree_locked`: never bypass the lock; wait for the known owner or stop;
- `invalid_task`: fix the packet or flags and dispatch again;
- `needs_approval`: stop for user input.

The `.events.jsonl` file next to the result is the job's own log, for diagnosing why it
stopped. It may contain file contents; do not copy it into reports. Give later jobs compact
reports and raw specialist evidence, never a whole prior result. Run independent read-only
reviews as separate parallel calls when the tool layer allows, otherwise in sequence; never
use shell `&`, a daemon, or a scheduler, and keep one implementation job per worktree.

## Start A Review Chat (Manual / Non-Blueprint Fallback)

Interactive `develop-task` runs use `agent-dev review-cycle` (and standalone reviews use
`agent-review`). When invoking a blind Final Review chat manually, it runs as a chat of
its own, not as a job: it has no manifest, role file, or packet. Write the prompt to a file
outside the worktree, then run one foreground command:

```bash
agent-run-manifest chat --workspace /absolute/repository --model <review model or tier> \
  --effort <review effort> --vendor <home|cross> --access no_writes \
  --prompt-file /absolute/review-prompt.md --run-dir /absolute/final-review-<n> \
  --worktree <ticket>-final-review-<n> --ephemeral-worktree \
  --name "<ticket> final review <n>" --timeout-minutes 90
```

- Pass `--vendor home` for the primary (home-vendor) review and `--vendor cross` for the
  secondary (cross-vendor) review. Never pass `--vendor auto` with a Claude model ID when
  meaning the home vendor (`auto` follows the model ID prefix, whereas `home` translates
  any model ID or tier `t1`–`t4` to the caller's own vendor).

- The prompt is the review command and its target alone (`/review-task <PR or branch>`
  for Claude Code and Antigravity, `$review-task <PR or branch>` for Codex), then
  `For: develop-task`, `Paired review: primary` (or `secondary`), and any settled
  `Decisions`.
- `--ephemeral-worktree` creates the worktree in Python (so Claude runs in `cwd` without
  the `--worktree` Bash git-substring guard) and removes the worktree and branch
  automatically on exit. Pass `--ref <sha|branch>` when the review should check out a
  specific PR commit or branch instead of `--workspace`'s current `HEAD`.
- `--vendor cross` automatically checks the machine's usage reserve (`15%` by default):
  if the other vendor has less than the reserve left, `chat` returns exit `0` with
  `status: skipped_reserve` and starts nothing there. Read the full report of completed
  reviews from `result` (`result-1.md`), since stdout `report` is truncated past 2,000
  chars.

## Record Approved Requirement Changes

Recover an actual explicit developer decision first; a gate conclusion, existing code, or a
stale-ticket claim is not enough. Stop any affected writer, resume a terminal run, then:

```bash
agent-run-manifest amend-requirement /absolute/run.yaml R1 \
  --before 'Temporary report files are allowed with cleanup.' \
  --after 'Generate reports only in memory.' \
  --source 'Developer message <reference>: "Generate reports only in memory."' \
  --reason 'The developer requested no temporary report files.'
```

Use the exact wording, the real message reference, and the reason, or say none was given.
One amendment advances one revision. Keep history intact; later packets carry the original
excerpts and confirmed amendments, and say when the ticket still differs.

## Usage And Finish

`agent-run-manifest usage /absolute/run.yaml` prints the Agent Usage table: every job with
`<tier> <effort> (<exact model id>)`, status, attempts, uncached, cached, cache-write, and output tokens, totals
that say when they are partial, and a main row from this session. Put it in handoffs and the
final report as printed, with the fix/review cycle count.

Once the terminal state is clear and no job is `pending` or `running`, close the run with
`agent-run-manifest finish /absolute/run.yaml completed` (or `blocked`, `needs_user_input`,
`stopped`). It reconciles the manifest and prints the Agent Usage table, so call neither
`reconcile` nor `usage` before it: `dispatch`, `usage`, and `finish` each reconcile by
themselves, and `dispatch` prints the route, so `route` is only for a job you do not
start. Every extra runner call carries the whole conversation; in one week 141 calls were
such bookkeeping. Use `completed` only after Final Review (when required) and all required lifecycle
actions finish. To continue a terminal run after a user reply, call `agent-run-manifest resume`
first. The helper does not decide whether a failed job was resolved; main and the gates do.
