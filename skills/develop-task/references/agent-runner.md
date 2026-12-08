# Agent Runner Backend

Read this completely when the backend is `runner`, and before the first job off the
home vendor (the Vendor section of the skill). Without the runner backend, read Resolve The Command,
Dispatch A Job (its `--no-manifest` form), Claude And Codex Engines, and Wait And Interpret,
and skip every other `agent-run-manifest` step.

The run manifest belongs to a `develop-task` run: `init` needs the develop-task call in
the user's messages and refuses without it. Any other skill that runs alone, such as
`brainstorm-task`, `review-task`, `diff-review`, `trim-diff`, or `develop-draft`,
dispatches each job with `--no-manifest`, also with the runner backend: it reads only
the sections named above for a run without one, and skips every other
`agent-run-manifest` step, such as `init`, `usage`, `reconcile`, and `finish`. Inside a
develop-task run it uses that run's manifest.

## Resolve The Command

Resolve one `agent-runner` once per run, in this order: an exact path the user
supplied, the nonempty `CODEX_AGENT_RUNNER` variable,
`${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-runner`, then `PATH`. Take
`agent-run-manifest` from the same directory, then from `PATH`. Require both `--help` to
succeed before preflight. Do not install, upgrade, or repair them from inside the
workflow. If either is missing, fail closed and report it; only an explicit user
instruction selects direct subagents.

## Initialize The Run And Model Policy

Once the target worktree is known, before the first job:

```bash
agent-run-manifest init --workspace /absolute/worktree/path
```

Check its exit status before using the output: on failure it prints nothing, and a
later `sed` or `cat` on the empty path waits on stdin forever. On success it prints the
absolute `run.yaml` path in a new private temporary directory; keep it for every later
call.

In Antigravity there is no log to read, so main writes the user's `$develop-task` message
verbatim to a file and runs `agent-run-manifest init --workspace <path> --invocation-file
<file> --main-model <its own model id>`; both flags are required there, the runner takes
them on trust, and it refuses them in Claude and Codex.

`init` reads the latest unquoted develop-task invocation from real user messages, in
the rollouts for `CODEX_THREAD_ID` or the Claude transcript for
`CLAUDE_CODE_SESSION_ID`; never delete or move those files. It resolves `D` (an alias for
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
  --profile standard --contract-revision 1 --approved-by-preflight 001-preflight \
  --prompt-file /absolute/packet.md
```

It routes the model and effort from the matrix, picks the vendor and its peer
model, applies the run's ceiling, builds the task from the canonical role file
`${CODEX_HOME:-$HOME/.codex}/agents/<role>.toml` with the runner output envelope, sets
permissions and context budgets for the role and profile, registers the job, runs it,
reconciles the manifest, and prints the job, route, model, status, summary, result path,
and the full role report. When a safety refusal stops a routed Fable job, it reruns the
job on Opus xhigh and prints the rerun, with the refused job under `refused`; Fable's own
usage limit reruns it the same way, under `fable_limit`. `agent-run-manifest route` takes the role, profile, and routing
flags (and `--ceiling`) and prints the route without running anything.

- `--role`: `preflight-review`, `implementation-worker`, `postflight-review`,
  `repo-practice-review`, `best-practice-review`, `test-review`, `code-simplicity-review`,
  `diagnosis-review`, `visual-review`, `finding-verifier`, `approach-planner` (Two
  Plans), `first-read-check` (the first reader of a brainstorm report, always on
  one cheap model), or `developer-stand-in` (the developer's stand-in in a brainstorm
  autopilot, always on Opus high), or `diff-review` (the fresh diff pass of
  `review-task`). Composed discovery uses these
  roles too, with no approving preflight.
- A `finding-verifier` job is the only reviewer that may write: it adds temporary tests
  and probes to check a review finding. It therefore runs only with `--no-manifest` and a
  `--workspace` that is a disposable copy of the change, never a run's worktree or the
  checkout you are in; the helper refuses both. It has no network. Two writing jobs cannot
  share one copy: the second fails with `worktree_locked`, so give each verifier that
  runs at the same time its own copy. It takes the postflight route of the profile.
- `--read-dir <directory>`: a directory outside the worktree the job may read, repeatable.
  A job reads only its worktree, so pass the folder of every file that the packet names
  and that lies outside it: a saved diff, a log, a report, a file in the chat's
  scratchpad. Without it the job answers "permission denied" and reviews without the
  file. Name the files by absolute path in the packet, or put them inside the worktree
  instead. A `visual-review` job needs it for the folder that holds the screenshots and
  video frames, and takes the postflight route of the profile.
- `--profile`: the confirmed Execution Profile. Specialists use the requesting gate's. For
  `diagnosis-review`, it is the profile of the unresolved cause, not of the task.
- `--slice visual|prose|critical-combined|exceptional`: the slice type preflight named.
- `--for postflight` or `--for diagnosis`: a specialist that gate requested, and the
  Reduction Pass (`code-simplicity-review --for postflight`). Under `--vendor cross` these go
  to the other vendor.
- `--lookup [low|medium|high]`: a specialist's bounded factual lookup on Haiku; high to
  correlate several sources, low to pick a check or classify a log.
- `--vendor auto|cross|codex|claude|gemini`: the run's vendor choice; pass it to every job. `gemini` is Google's Antigravity (the `agy` CLI), called `antigravity` before. `auto`
  (default) keeps every job on the home vendor, `cross` sends postflight, diagnosis, and
  their specialists to the other vendor, and a vendor name sends every job there. The
  usage-limit fallback reruns a job with `auto`.
- `--model` and `--effort` with `--reason`: a promotion or another route preflight required;
  the ceiling still applies.
- `--contract-revision` is required; `--approved-by-preflight` is required for
  `implementation-worker` and `postflight-review`, and names the approving preflight for
  every other job when one exists. Increment the revision before each fresh preflight for a
  `substantive` or `replan` fix; `mechanical` and `reduction` fixes stay on it.
- `--runner <path>`: an exact runner path the user supplied.
- `--unrestricted`: full access and network for a writer, only when the user explicitly
  allowed unrestricted execution. Never broaden a job because it needs network or an
  approval; ask the user instead.

The packet holds what the role needs: requirements revision, IDs, exact excerpts, sources,
and amendments apart from the hypothesis, the contract revision, and for the writer the
Implementation Contract. Final postflight gets the complete requirement set. Every retry,
gate challenge, specialist interpretation, fix, and postflight cycle is a new dispatch; a
runner process never resumes a conversation, so "the same gate" means the same role, route,
and responsibility with the prior reports in the packet. Exceptional raises the reasoning
tier, not the job size: keep an Fable job bounded. A changed profile or a materially larger
packet needs a new preflight decision.

Without the runner backend, use `dispatch --no-manifest --workspace /absolute/worktree
[--ceiling <model>]` with the same role and routing flags. It writes a private task, runs it,
and prints the same summary, with no manifest.

## Claude And Codex Engines

A `claude-*` model runs through the runner's Claude Code engine, every other model through
Codex, with the same schemas, permissions, worktree lock, and results. The Claude engine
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

## Start A Review Chat

The Final Review runs as a chat of its own, not as a job: it has no manifest, role file,
or packet. Write the prompt to a file outside the worktree, then run one foreground
command:

```bash
agent-run-manifest chat --workspace /absolute/repository --model <postflight model> \
  --effort <postflight effort> --prompt-file /absolute/review-prompt.md \
  --run-dir /absolute/final-review-<n> \
  --worktree <ticket>-final-review-<n> --name "<ticket> final review <n>" --timeout-minutes 90
```

- The prompt is the review command and its target alone: `/review-task <PR or branch>`
  for Claude Code, `$review-task <PR or branch>` for Codex, then the ticket. The second
  review adds the path of the first report.
- `--workspace` is the repository's main folder, so that `--worktree` makes a fresh
  worktree beside it at the review's head; `<n>` is 1 or 2. Under `cross-agent`
  start two such commands in parallel, one per vendor, as Final Review says: the names
  end in `-claude` and `-codex`, and `--model` is the postflight model for one and its
  peer for the other.
- `--run-dir` is a folder outside the worktree where the chat keeps its record, one
  folder per review; the command makes it. The review report is the file `result-1.md`
  in it. Without `--run-dir` the record goes to a temporary folder.
- The answer prints the chat's folder as `chat`, its status, the report's file as
  `result`, and the report itself as `report`. Read the report from the file: a command
  that ran in the background, or whose output was cut, shows only part of it.
  `status: failed` or `timed_out` means no report: see Final Review for what follows.
  A review that Fable's usage limit stopped has already run again on Opus by itself, and
  its answer names the stopped turn under `fable_limit`; say so in the report.
- Clean up after each review: it commits nothing, so remove its worktree and its
  branch. For Claude Code they are `.claude/worktrees/<name>` and `worktree-<name>`;
  for Codex, the worktree the answer's chat record names under `cwd`. Claude Code leaves
  its worktree locked, and git removes a locked one only with `--force` twice:

  ```bash
  git -C /absolute/repository worktree remove --force --force .claude/worktrees/<name>
  git -C /absolute/repository branch -D worktree-<name>
  ```

  Remove the branch only when `git log <base>..worktree-<name>` is empty.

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
model and effort, status, attempts, uncached, cached, cache-write, and output tokens, totals
that say when they are partial, and a main row from this session. Put it in handoffs and the
final report as printed, with the fix/review cycle count.

Once the terminal state is clear and no job is `pending` or `running`, close the run with
`agent-run-manifest finish /absolute/run.yaml completed` (or `blocked`, `needs_user_input`,
`stopped`). It reconciles the manifest and prints the Agent Usage table, so call neither
`reconcile` nor `usage` before it: `dispatch`, `usage`, and `finish` each reconcile by
themselves, and `dispatch` prints the route, so `route` is only for a job you do not
start. Every extra runner call carries the whole conversation; in one week 141 calls were
such bookkeeping. Use `completed` only after postflight approval and the required lifecycle
actions. To continue a terminal run after a user reply, call `agent-run-manifest resume`
first. The helper does not decide whether a failed job was resolved; main and the gates do.
