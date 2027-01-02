# Agent runner

`agent-runner` is a foreground CLI for exactly one immutable YAML task. It starts one headless agent process, Claude Code (`claude -p`) for a `claude-*` model, Antigravity (`agy`) for a `gemini-*` model or Codex (`codex exec`) for a `gpt-*` model, watches it, writes one unique YAML result, prints that result's absolute path to stdout, and exits. `agent-run-manifest` is its companion: it initializes a run with the model policy the main agent passes, validates and caps jobs, starts jobs and chats, and reconciles results. Codex runs jobs; its chats are not tested with a real one, and the tracker is not connected there.

Code layout: `agent_models.py` is the one table of models, tiers, and peers. `vendor_claude.py`, `vendor_gemini.py` and `vendor_codex.py` hold everything that differs between the CLIs (the command line, the stream events, the transcript, the limits), each under the names `agent_vendors.INTERFACE` lists; `cli_supervisor.py` runs any of them. A new vendor is one more `vendor_<name>.py` and one line in `agent_vendors.py`. `review_access.py` holds what a `reviewer` job may read by itself and the address of the running change that a job may reach. The scheme layer above them is described in `SCHEMES.md`.

## Install and run

Requirements: Python 3.10 or newer on POSIX and the CLI of each vendor in use: Claude Code as `claude` on `PATH` (or its path in `AGENT_RUNNER_CLAUDE_BIN`), Antigravity as `agy` (or `AGENT_RUNNER_ANTIGRAVITY_BIN`), Codex as `codex` (or `AGENT_RUNNER_CODEX_BIN`). Advisory locking uses `fcntl`, so Windows is not supported.

```bash
python3.12 -m venv .venv
.venv/bin/pip install ./agent-runner
.venv/bin/agent-run-manifest init --workspace /absolute/worktree/path
# Use the printed run.yaml path in the following calls.
.venv/bin/agent-run-manifest new-job /absolute/path/to/run.yaml /absolute/path/to/task-draft.yaml \
  --role implementation-worker --contract-revision 1 --approved-by-preflight 001-preflight
.venv/bin/agent-runner /absolute/path/to/jobs/002-implementation/task.yaml
.venv/bin/agent-run-manifest reconcile /absolute/path/to/run.yaml
```

The Python dependencies are `PyYAML==6.0.3` and `pillow==13.0.0`. Each invocation resolves the vendor's CLI from `PATH`; a missing CLI produces a failed result with a clear error, and the CLI's own sign-in is reused. stdout contains only the absolute result path. Diagnostics go to stderr. Every successfully finalized, trustworthy result exits 0, regardless of its semantic status. Failure to create or finalize a reliable result exits 3. The YAML result—not the process exit code or console text—is the semantic source of truth.

The main agent or caller must place the task and its derived `results/` directory outside the target workspace and repository, normally under a private temporary job directory. The runner always derives results beside the supplied task and intentionally does not enforce that location policy.

## Task contract

Tasks are strict `agent-task` schema v2 YAML. Every shown field is required except `developer_instructions`. Unknown and duplicate keys are rejected. Strings marked nonempty may not contain only whitespace. Context token limits and attempts must be positive integers. The soft token limit must be 10% to 15% below the hard limit. The optional `supervision.compaction`, with the positive integers `window_tokens` and `finish_tokens`, lets a job compact its history and go on (see [SCHEMES.md](SCHEMES.md)); its summary then carries `compactions`, `null` when the CLI does not say.

```yaml
kind: agent-task
schema_version: 2
job:
  id: fix-widget-test
  prompt: |
    Fix the failing widget unit test without changing the public API.
    Run the focused test and report its result.
workspace:
  cwd: /absolute/path/to/repository
agent:
  model: claude-sonnet-5-6
  reasoning_effort: high
  developer_instructions: "Preserve unrelated worktree changes."
permissions:
  sandbox_mode: read_only
  approval_policy: never
  network_access: false
supervision:
  context:
    soft_limit_tokens: 155000
    hard_limit_tokens: 180000
    checkpoint_grace_seconds: 30
  max_attempts: 3
```

The runner reads the original bytes once, records their SHA-256, and never rewrites the task. `workspace.cwd` must be an absolute existing directory. The optional `workspace.read_dirs` lists absolute existing directories outside the worktree that the job may read, such as the folder of screenshots a `visual-review` job inspects; the Claude engine passes each one as `--add-dir`. The optional `workspace.closed_dirs` lists directories the job may not read, and `workspace.open_dirs` what it still reads inside them besides its cwd, its `read_dirs`, its claims folder and the `node_modules` its copy links to; see [Closed folders](#closed-folders). v2 always uses explicit deny-all approvals; it never silently approves or enables auto-review.

Supported permission combinations are:

| Sandbox | `network_access` | Meaning |
| --- | --- | --- |
| `read_only` | `false` | Safe default: filesystem read-only, network disabled |
| `workspace_write` | `false` | Workspace writes, network disabled by the preset |
| `review_copy` | `false` | Writes in the disposable copy, the claims folder and the scratch folder; reads GitHub with the commands in `host_commands` and reaches the hosts in `read_hosts`, the place where the change runs |
| `danger_full_access` | `true` | Unsandboxed filesystem and network access |

Network-enabled `read_only` or `workspace_write`, and `danger_full_access` with claimed network denial, are rejected: the runner cannot enforce those combinations. Full access is dangerous: it removes filesystem restrictions and necessarily permits network access. Use the read-only example unless the task genuinely needs more.

Every job is a fresh headless session that receives the task model, cwd, reasoning effort, fixed no-delegation instructions, optional task developer instructions, the mapped sandbox, and the universal output schema.

## Worker output contract

Each worker must return one structured object. The CLI supplies it as JSON; the runner validates it and writes the converted object under YAML `outcome` or an attempt checkpoint.

```yaml
status: completed # completed | checkpoint | blocked
summary: Focused summary
report: Detailed handoff for the main agent
completed: [Implemented the requested change]
remaining: []
changed_files: [src/widget.py]
artifacts: []
validation:
  - command: python -m unittest tests.test_widget
    status: passed
    summary: 8 tests passed
warnings: []
questions: []
```

All keys are required, no extra keys are allowed, string-array elements must be strings, and each validation entry contains exactly `command`, `status`, and `summary` strings.

## Result contract

For `/path/to/task.yaml`, every invocation creates a different `/path/to/results/<execution-id>.yaml`, and `<execution-id>.events.jsonl` next to it with the job's messages and tool calls (mode `0600`; it may contain file contents). It first writes status `running`, then rewrites the same result atomically using a same-directory temporary file, file `fsync`, `os.replace`, and directory `fsync`. Milestones and usage events are persisted immediately; noisy progress events use a rate-limited heartbeat. Lock files are always external, but avoiding result artifacts in the repository depends on the caller placing the task outside it as required above.

```yaml
kind: agent-result
schema_version: 1
execution:
  id: 20260818T120000000000Z-12345-a1b2c3d4e5f6
  status: completed
  pid: 12345
  started_at: '2026-08-18T12:00:00.000Z'
  finished_at: '2026-08-18T12:01:00.000Z'
  heartbeat_at: '2026-08-18T12:01:00.000Z'
task:
  path: /path/to/task.yaml
  sha256: 64-hex-digest
  job_id: fix-widget-test
runner:
  version: 1.8.5
  python_version: 3.12.13
  pyyaml_version: 6.0.3
effective_configuration: {}
attempts: []
usage:
  input_tokens: 0
  cached_input_tokens: 0
  cache_write_input_tokens: 0
  output_tokens: 0
  reasoning_output_tokens: 0
  total_tokens: 0
outcome: null
approval:
  policy: never
  mode: deny_all
  requested: false
error: null
```

Attempts record fresh thread and turn IDs, timestamps, status, peak observed context tokens, an optional percentage diagnostic when the model reports its window, last and total token usage, and a structured checkpoint or fallback partial output when rotation is needed. Top-level usage sums the final per-attempt totals. Terminal statuses are `completed`, `blocked`, `failed`, `interrupted`, `worktree_locked`, `invalid_task`, and `context_exhausted`. `needs_approval` is reserved for future schemas and is unreachable under v2 deny-all policy.

## Claude Code engine

A task whose `agent.model` starts with `claude-` (for example `claude-opus-5-6`) runs through `claude -p`; a `gemini-*` model runs through `agy` the same way (`vendor_gemini.py`). The task schema, result schema, worktree lock, and exit codes are the same, so `agent-run-manifest` registers and reconciles these jobs like any other.

The runner passes the model, the effort, the fixed and task developer instructions (`--append-system-prompt`), and the universal output schema (`--json-schema`). It always adds `--permission-prompts none` and `--strict-mcp-config`, and keeps the session, so that a job that runs out of context can be asked for its output in it. The prompt goes to stdin. Claude Code file tools have no OS sandbox, so each permission mode limits the tool list and runs Bash in Claude's own sandbox:

| Sandbox | Tools | Permission mode | Bash sandbox |
| --- | --- | --- | --- |
| `read_only` | Read, Grep, Glob, Bash | `dontAsk` | on, the Git worktree root (or working directory outside Git) write-denied by absolute path, network blocked |
| `workspace_write` | adds Edit, Write, NotebookEdit | `acceptEdits` | on, writes limited to the working directory, network blocked |
| `review_copy` | adds Edit, Write | `acceptEdits` | on, writes limited to the copy, network only to `read_hosts` (`host` or `host:port`, any method, through the sandbox's proxy, as the job is told); the `host_commands` that read GitHub run outside the sandbox |
| `danger_full_access` | adds WebFetch, WebSearch | `bypassPermissions` | off |

The sandbox uses `failIfUnavailable: true` and `allowUnsandboxedCommands: false`: where it cannot start (for example Linux without bubblewrap), the job fails instead of running unsandboxed. User and project settings, hooks, and `CLAUDE.md` still load; MCP servers do not, with one exception below.

Tracker access. A task's `permissions.tracker_access` is `none` (the default) or `read_only`, which only a `read_only` or `review_copy` task may hold. `dispatch` gives `read_only` to a `reader`, a `reviewer` and a `finding-verifier` and `none` to every other role; `dispatch --no-tracker` takes it from any of them and the scheme step key `tracker: false` from a reader, as for brainstorm's `challenge`, which builds a contract from the Scope alone. `AGENT_RUNNER_TRACKER_MCP` is the base name of the tracker's MCP server, `linear` by default. Claude uses the base name as the server name; Antigravity uses the first of `<base>` and `<base>_<base>` that its configs name and that has a cached tool list, or, when its configs name neither, the first with a cached tool list (`agy mcp remove` leaves a server's cached tools behind). The task and its result record only that base name.

- Claude: the runner copies the server's entry from `.claude.json` (`$CLAUDE_CONFIG_DIR`, then `~`), else from the synced plugin's `.mcp.json`, into a `0600` file in a private `0700` temporary directory of the job, outside the worktree, the scratch and the run directory, and passes it with `--mcp-config`. Only an entry with just `type` (`http` or `sse`) and a `url` without a user name, password or query string is copied, since anything else may hold a credential; without a usable entry the job runs with no MCP server. The job gets `ToolSearch` and allow rules for the server's reading tools, under both the names Linear used (`get_*`, `list_*`, `search_*`, `extract_images`, `whoami`) and the ones it uses now (`RetrieveEntities`, `SearchEntities` and the like); `*diff*` tools and every write prefix (`mcp__<name>__save*`, `delete*`, …) are denied, so an allow rule in user or project settings cannot open a write (deny beats allow), and any other tool is refused, since nobody answers a prompt. The wrap-up turn keeps the same server and tools, so the prompt cache holds, and denies them all with `mcp__*`. `MCP_TIMEOUT` and `MCP_TOOL_TIMEOUT` are set for every job.
- Antigravity: every job gets `--settings` with `permissions.deny`, which holds under `--dangerously-skip-permissions`. Only `mcp(*)`, `mcp(<server>/*)` and exact `mcp(<server>/<tool>)` match. A job without tracker access, and every wrap-up turn, is denied `mcp(*)`. A reader, a reviewer or a verifier is denied every other server Antigravity knows (its tool caches under `antigravity-cli/mcp/`, `~/.gemini/config/mcp_config.json`, and each plugin's `~/.gemini/config/plugins/*/mcp_config.json` or Agent Plugins `mcp.json`, under its folder's name and the `name` of its `plugin.json`) and each tracker tool in the caches of both roots that is not a read, plus the `*diff*` tools; without a cache of the tracker's tools, or when `~/.gemini/config/plugins.json` registers external plugins the runner does not read, it is denied `mcp(*)`. Antigravity denies only exact tool names from its cache, so a write tool the tracker adds after the last cache refresh stays open to Gemini readers until agy caches it; this risk is accepted. Antigravity also loads MCP servers from the workspace (`.agents/`, `.agent/`, `_agents/`, `_agent/` from the working directory up to the repository root, with `mcp_config.json`, `plugins/*/mcp_config.json`, `plugins/*/mcp.json` or `plugins.json`); the runner does not list them, so a reader whose worktree has any such file runs with `mcp(*)` and no tracker.
- Antigravity runs a `reviewer` and a `finding-verifier` under `bwrap` on Linux: the disk is read-only but for the copy, the claims folder, Antigravity's own state and a `/tmp` of its own: the job's scratch folder stands in the place of the machine's `/tmp`, so the job neither sees nor writes what other runs keep there. The network is open, so what it may not do there is held by the deny rules and its role.
- Codex: the tracker is not connected. A job is told so and reports in `warnings` what it could not read. A `read_only` job with tracker access, and every `reviewer`, may read GitHub, and a `finding-verifier` may not (it reads the ticket's text from `ticket-text.md`, which the run saves with the machine's Linear key when nobody handed it over): Codex's network proxy passes only GET, HEAD and OPTIONS to GitHub's hosts and to the task's `read_hosts`, so a job there can look at the running change but not sign in or save. `gh api <path>` works; what `gh` reads with GraphQL (`gh pr`, `gh issue`, whether a review thread is resolved) does not. A `reviewer` writes only in its copy, its claims folder and its scratch folder.
- On Linux a Codex job that writes runs under `bwrap` and gets a `/tmp` of its own, its scratch folder in the place of the machine's, as Antigravity's reviewer does: a JVM that attaches an agent to itself needs a writable `/tmp`, whatever `TMPDIR` says, so inline Mockito runs. What the job needs of the machine's `/tmp` (its copy, the packet's folders, the packages its copy links to, the history of the repository) is put back, read-only but for the copy and the claims. The loopback is open; the package caches in the home folder, such as `~/.m2`, are read-only; Docker is closed. Without `bwrap` the job keeps only its scratch folder, and such a test cannot run. The user's and the repository's `AGENTS.md` both load, and the job is told that agents read its answer, so it is written in English.

Usage is counted one way for every vendor: `input_tokens` is uncached input plus cache reads plus cache writes, `cached_input_tokens` is cache reads, `cache_write_input_tokens` is cache writes, and `reasoning_output_tokens` is thinking tokens. The attempt's `thread_id` is the Claude session ID, and `runner.claude_bin` records the CLI path. On SIGINT or SIGTERM the runner forwards SIGINT to the CLI's process group, kills it after the cleanup grace period, and finalizes `interrupted`.

## Closed folders

A scheme closes the whole folder of the surrounding run, or of the pair, to every job of a nested review (`closed_folders.py`), and keeps the job's own task and result files in `jobs/` of its run instead of the machine's temporary folder.

- Claude: `denyRead` and `allowRead` of its Bash sandbox. Its file tools reach a folder that the job was not given only with an approval, and nobody gives one.
- Antigravity and Codex on Linux: the CLI starts under `bwrap` with an empty folder in the place of each closed one. Antigravity has no rule that holds its shell, and Codex 0.179.0 does not give back a folder to read inside one that its profile denies. On another system, or without `bwrap`, only the role keeps these jobs out.
- Not closed: the disposable copies and scratch folders that other jobs keep in `/tmp` while they run (Antigravity's reviewer and a Codex job that writes have a `/tmp` of their own), and the CLIs' own transcripts in the home folder.

`tests/test_closed_folders.py` reads a sibling review through each CLI's real sandbox, without a model.

## Context rotation, signals, and cleanup

The runner follows the job's stream and counts the context each step uses. At the soft token limit it asks a Claude job once for its output, completed if the task is already answerable or a structured checkpoint; at the hard limit, or after the checkpoint grace expires, it stops the session. A `reviewer` or `implementation-worker` job does not end at its context limit: its CLI compacts its history at one point for every size, and the runner asks it to finish or stops it only once the context has filled again after two compactions, or far past that point when the CLI never compacts (`supervision.compaction`, `REVIEWER_COMPACTION` and `REVIEWER_BUDGETS` in the vendor modules; see [SCHEMES.md](SCHEMES.md)). Antigravity takes no message mid-run, so its session is stopped at the soft limit. A stopped session gets one more turn in the same conversation with every tool denied, which asks for the final output or a checkpoint with every finding so far. A completed or blocked answer ends the job; a checkpoint goes to a fresh session; when the wrap-up turn returns no structured output but wrote a whole valid one as text, the runner takes the last such one and says so in `warnings`; when it gives no valid output at all, the fresh session gets a handoff read from the event log: the files read with their line ranges, the commands run, the files edited, the text the session wrote, and `git status --short` for a writer. This goes on up to `max_attempts`, then `context_exhausted`; an attempt that gets such a handoff, reads mostly the same files again, and again gives no output stops the job with `context_exhausted` at once. For every other job Claude's own compaction is set above the hard limit, so the runner's rotation comes first. A read-only job is never continued: at the soft limit Claude is asked to finish with what it read, its wrap-up turn is always the last one, a checkpoint it returns counts as its output when its result is whole, and otherwise the job ends with `context_exhausted`; a reader whose final output fails is also checked for a whole output in its reply. A job with `job.claims_dir`, an absolute existing directory, is told to write each claim the moment it has it as `<n>.json` there, and only that directory is opened for writing to it (Claude: the `Write` tool with an `Edit(//<dir>/**)` allow rule and `--add-dir`; Antigravity: `--add-dir` under its sandbox), so its caller keeps the claims of a job that stopped early. `job.session_task` is the task a job's session works on: it leads the prompt of every session that starts fresh, and a resumed one, which already has it, does not get it again. Antigravity reports the whole conversation's tokens with every result, so a wrap-up turn's usage replaces the work's instead of adding to it. The runner has no wall-clock job timeout; a foreground invocation waits until the job ends or a signal stops it, and a signal stops the child process and writes a terminal result.

## Concurrency and locking

Read-only runs take no lock and can overlap. `workspace_write` and `danger_full_access` take a nonblocking POSIX advisory lock keyed by the canonical Git worktree root, falling back to canonical cwd outside Git. Lock files live under the platform temporary directory. A conflict produces `worktree_locked`. The lock only coordinates cooperating agent-runner processes; it does not stop editors, Git commands, or other programs.

## Run manifest companion

`agent-run-manifest` operates on a strict `develop-task-run` schema v1 `run.yaml`.
Run `init --workspace /absolute/worktree/path` from the main chat. It creates
a unique platform-temporary directory with mode `0700` and prints its absolute
manifest path.

`init` does not read the chat for the model policy. The main agent reads `M`,
`E <model>`, or the user's plain words and passes the result:

- nothing: `adaptive`, no ceiling;
- `--mode main_ceiling`: the ceiling is the model of the main chat, read from its
  transcript (`CLAUDE_CODE_SESSION_ID` or `ANTIGRAVITY_CONVERSATION_ID`), or
  `--main-model <id>` when the transcript is not on disk;
- `--maximum-model <model>` (with or without `--mode explicit_ceiling`): the named
  ceiling.

Ceilings follow the order of `agent_models.py`: `haiku` < `sonnet` < `opus` <
`fable`, with each Antigravity model at the rank of its Claude peer. Short names
(`Haiku`, `Sonnet`, `Opus`, `Fable`, `Helium`, `Hydrogen`, `Neon`, `Carbon`, `Terra`, `Astra`, `T1`–`T4`) resolve
to the IDs. A capped job keeps its vendor: it gets that vendor's strongest model at
or below the ceiling's rank. An unknown ceiling fails before a run is created.

New runs record `run.routing_matrix: D`, `run.model_policy` (`mode`,
`maximum_model`), and `run.main_chat` (`vendor`, `session_id`), which `usage` and
`finish` use to count the main chat's tokens. `new-job` and `dispatch` cap every job
to the recorded policy. This protects the normal helper path, not direct runner or
native-subagent calls that bypass it.

`new-job` also validates a complete `agent-task` v2 draft, requires its workspace
to match the run, caps the requested model when needed, creates the final immutable
`jobs/<job.id>/task.yaml`, and atomically registers the pending entry. Each job
records `requested_model`, `selected_model`, and `limited_by`; the legacy `model`
field equals `selected_model`. Its stdout is the final task path. The companion
later scans that task's sibling `results/` directory, verifies the task path,
SHA-256, job ID, result schema, and execution status, then copies only
`result_path`, `status`, `execution_id`, and `usage` into the job entry.

Use exactly one job directory per runner invocation. Reconciliation rejects multiple result files for one job instead of guessing which execution is authoritative. Updates take a short `fcntl` lock beside `run.yaml` and use a same-directory temporary file, file `fsync`, `os.replace`, and directory `fsync`.

Optional `run.requirements` stores a `revision` and an `amendments` list. Missing
state means revision 1 with no amendments. `new-job` records that revision as
`requirements_revision`, separately from its implementation `contract_revision`.
Existing jobs without the new field remain readable. To record an explicit
developer decision, use:

```bash
agent-run-manifest amend-requirement /absolute/path/to/run.yaml R1 \
  --before 'Temporary report files are permitted with cleanup.' \
  --after 'Generate the report only in memory.' \
  --source 'Developer message <reference>: generate it only in memory.' \
  --reason 'The developer requested no temporary report files.'
```

The command atomically appends the five supplied nonempty strings plus the next
revision, and advances the run's requirements revision. Revisions start at 1
and advance once per amendment. It preserves old jobs and immutable task/result
files. It validates the journal's structure, not the authenticity or meaning
of the developer decision. Exact requirements and per-cycle coverage belong in
the task's `job.prompt` and result's `outcome.report`; the generic runner and
their schemas are unchanged. Stop affected workers before amending, and resume
a terminal run first.

```bash
agent-run-manifest init --workspace /absolute/worktree/path
# Use the printed path below, including for M/E runs; do not hand-write run.yaml.
agent-run-manifest new-job /absolute/path/to/run.yaml /absolute/path/to/task-draft.yaml \
  --role implementation-worker \
  --contract-revision 1 \
  --approved-by-preflight 001-preflight
agent-run-manifest reconcile /absolute/path/to/run.yaml
agent-run-manifest finish /absolute/path/to/run.yaml completed
agent-run-manifest resume /absolute/path/to/run.yaml
```

Do not manually create final job directories or append manifest entries. Omit
`--approved-by-preflight` for the initial preflight. `finish` first reconciles
and refuses to close a run with any `pending` or `running` job or any
unregistered `jobs/*/task.yaml`. Terminal run statuses are `completed`,
`blocked`, `needs_user_input`, and `stopped`. `resume` reconciles, resets the run
to `running`, and clears `finished_at`. The helper does not interpret gate
reports or decide whether earlier failed jobs were semantically resolved.

Matrix selection is pinned independently of the model ceiling. The manifest
helper does not choose a semantic role/profile route; main supplies the
requested model/effort from the default matrix before the helper caps it.
Usage summaries
come from existing job results: count each attempt once, distinguish unavailable
zero-initialized counters from measured usage, and keep the manifest path out of
user-facing handoff/final reports. See develop-task for the report requirements.

## Project checks and full chats

Two commands serve project triggers (`skills/project-master/references/triggers.md`). Neither needs a
run manifest.

A **check** is an ordinary read-only job with the role `project-check`. It sorts one
tracker event into one outcome of a trigger. It runs on the cheapest model whatever
the profile, unless `--model` names another one; `--model` accepts short names such
as `haiku` or `Neon`. The summary carries `check_outcome`, read from the `outcome:`
line of the report, so a script can branch without reading the report. Like every
job it has no tracker and no network: the caller puts the event, the ticket's
history, and the ticket's local record into the packet.

```bash
agent-run-manifest dispatch --no-manifest --workspace /absolute/repository \
  --role project-check --profile fast --vendor claude --prompt-file /absolute/packet.md
```

A **chat** is the opposite of a job: the application's normal session, with its
skills and connections, kept so that it can be continued after a person answers.
Use it to run a whole skill.

```bash
agent-run-manifest chat --workspace /absolute/repository --model opus --effort high \
  --prompt-file /absolute/prompt.md --run-dir /absolute/run --worktree uib-123-review
agent-run-manifest chat-resume /absolute/run --prompt-file /absolute/answer.md
```

- `--vendor auto`, the default, follows the model's own name: a Claude name starts
  `claude -p`, a Gemini name starts `agy`, a GPT name starts `codex exec`. `--vendor claude|gemini|codex`
  moves the model to its peer on that vendor. Set `AGENT_RUNNER_CLAUDE_BIN`,
  `AGENT_RUNNER_ANTIGRAVITY_BIN` or `AGENT_RUNNER_CODEX_BIN` when the application is not on `PATH`.
- `--worktree <name>` gives the chat a worktree of its own. Claude Code makes it
  in `.claude/worktrees/<name>` and leaves it locked when the turn ends; remove it
  with `git worktree unlock` and `git worktree remove`. Antigravity makes none:
  the command makes the worktree itself. Later turns run in that copy.
- Permissions are the application's own defaults on that machine. `--unrestricted`
  turns approvals and the sandbox off, only when the user allowed it. `--access` sets
  what a chat that nobody approves may do, as hard limits of Claude Code: `full`;
  `no_writes`, which forbids `git push` and `commit`, `gh` commands that write,
  `gh api`, and tracker tools that write (Linear's servers and the configured `AGENT_RUNNER_TRACKER_MCP` base); `notes`, which also leaves out the tools that
  change files and runs Bash in Claude's sandbox, writing only in the worktree and
  the project files. Codex runs only `full`. Antigravity runs `full` and `no_writes`; its `no_writes` denies
  the tracker's tools that write under both `<base>` and `<base>_<base>`, and Linear's under `linear` and `linear_linear`, or the whole
  server where it has no tool cache (see Tracker access), and the rest of the level reaches the chat as
  instructions in its prompt.
- The prompt goes to standard input. A chat started this way does not appear in the
  Claude sidebar.
- `--run-dir` holds `chat.yaml` and, for every turn, the prompt (`prompt-1.md`), the
  final message (`result-1.md`), the raw output (`output-1.jsonl`), and the error
  output (`stderr-1.log`); the number is the turn's. A turn that ended by a full context,
  its time or a stop also leaves `handoff-1.md`, what it did, for a chat that goes on. Without it the command makes a
  temporary folder. One turn runs at a time per chat.
- The command prints a summary with `status` (`completed`, `failed`, `timed_out`, or `context_exhausted`),
  `session`, `usage` in the same convention as a job, `cost_usd` when the application
  reports it, and the final message as `report`. It exits with 0 only for
  `completed`. `--timeout-minutes`, 180 by default, stops a turn that runs too long.

## Watching and triggers

`agent-projects` also watches the tracker for the triggers that projects turned on
(`skills/project-master/references/triggers.md`). No model takes part: a loop reads
Linear, matches what it finds against the trigger files, and starts a full chat with
`agent-run-manifest chat` for each match.

```bash
agent-projects trigger list                          # every trigger here, in plain words
agent-projects trigger list --project billing        # split into on and off for a project
agent-projects trigger check /absolute/trigger.yaml  # does the script accept this file
agent-projects project triggers billing --on "my review"
agent-projects watch poll                            # read Linear once; starts nothing
agent-projects watch list                            # events that are not over
agent-projects watch start 3 4                       # let the loop start held events
agent-projects watch add billing UIB-123 <<'EOF'     # queue a step the developer asked for
$review-task UIB-123
EOF
agent-projects watch add billing UIB-123 --trigger "my progress" < /dev/null   # let that trigger's check sort it
agent-projects board billing                         # the state of the project, as text to show as it is
agent-projects board billing UIB-123                 # one ticket in full, with its last report
agent-projects news billing                          # what happened since the project chat last asked
agent-projects watch dismiss 5
agent-projects watch limit 3                         # how many runs may go at once
agent-projects watch digest --at 09:00 --timezone Europe/Warsaw   # daily summary; --off
agent-projects watch install                         # keep the loop running (systemd)
agent-projects pause                                 # and: agent-projects resume
```

`board` and `news` print text that a project chat shows the developer as it is, and
each command that changes something answers with such a line under `say`. The English
texts are in `project_messages.py`. `skills/project-master/messages.yaml` replaces
them with the developer's own language, and `messages.yaml` in the projects folder of
a machine wins over both. A text that names a slot the scripts do not fill is left
out, and `agent-projects init` says so under `messages`. What follows the line
`=== for the chat, not for the developer ===` is for the chat: commands to start or
stop, and the notification to send.

- The format of a trigger file is in `skills/project-master/references/triggers.md`.
- Triggers are read from `agent-projects/triggers/` on the machine, then from
  `skills/project-master/triggers/` as installed. A trigger
  on the machine wins over a ready one with the same name. A file with anything the
  script does not understand is refused whole and reported as a problem, so that a
  misspelled condition never widens what a trigger starts.
- The loop reads Linear every ten minutes; `watch run --interval <seconds>` changes
  that. Starting what waits and closing what ended need only local files, so the loop
  does them every minute. Nothing from Linear is stored except the matches, in
  `agent-projects/watch.yaml`.
- For each project that has triggers on, the loop asks Linear for the tickets of that
  project's scope, so a match belongs to the project it was asked for. A ticket goes
  to one project per trigger: the project that names the ticket by number wins over
  one that covers a whole Linear project, and otherwise the first project by name
  gets it.
- An entry reads one of three events: a Linear status change, a Linear comment, or a
  review or comment on the ticket's pull request. A status change is judged by
  where a ticket is now: the ticket is in the trigger's status, and the move that put
  it there fits the entry (`from`, `actor`), as does the ticket's assignee. One move
  counts once, so a ticket that leaves the status and comes back counts again. The
  move is looked for in the ticket's last 25 changes.
- Comments are read only for tickets that a chat on this machine reviewed or worked
  on, taken from the ticket records, and that are still open. The pull request is
  the GitHub link Linear holds for the ticket, read through `gh`. A comment counts
  from the moment its trigger was turned on, once, and the comments that came in
  since the last reading of a ticket are one event. Agent reports (`$develop-please:`),
  bot commands (`/e2e-preview`), and bots are left out when the entry says
  `skip: agent_comment`. Such a ticket goes to the project where a chat worked on it,
  else to the one that names it, else to the one that covers its Linear project.
- An entry with no `then` goes through the trigger's `check`: the loop writes a packet
  (the event, the ticket, its status history, its record here, the last report) and
  runs the read-only role `project-check` on the check's model. The outcome it picks
  names the run. A run with `quiet: true` only records something, so the project chat
  is not told when it ends. An outcome that is `skip` starts nothing; an answer that is no
  outcome of the trigger fails the event, and `watch start` sends it to the check
  again. The packet and the answer are in `runs/<date>-<ticket>-check-<id>`.
- A move is acted on only after two minutes, so that a chat that took the ticket has
  written its record. A ticket that a chat on this machine holds is recorded as
  `skipped`.
- The first poll after a trigger is turned on, and the first after `resume`, start
  nothing: what matches is recorded as `held`, and `watch start` or `watch dismiss`
  decides. Later matches are `waiting`, and the loop starts them within a minute.
- A run is `agent-run-manifest chat` with the prompt
  `/project-scope <project> <the trigger's command>`,
  in a worktree of its own, with approvals off, because nobody is there to
  approve. Its folder is `agent-projects/project-<name>/runs/<date>-<ticket>-<run>-<id>`,
  which `chat-resume` takes when the developer answers a question. The run files its
  report; it does not message the project chat. When the run ends, the loop builds
  one line (the report is ready, the run failed, or it ended without a report) and
  keeps it for the project chat. That chat runs `agent-projects news <project> --wait`
  in the background: the command ends on the line, and a background command that ends
  starts a turn in the chat that runs it. A script cannot message a chat itself.
- Nothing removes a worktree by itself: not the worktrees of runs and not those of
  chats, whatever the state of their tickets. Removing a project removes the worktrees
  of its runs, without force, and a run removes its own temporary checkout when it
  completes.
- The default branches of the repositories refresh every five minutes: those of the
  projects, and those the machine lists in `repositories.yaml` in the projects' folder
  (`~/agent-projects`), a YAML list whose entries are a path, or `path` with
  `fetch_only: true`; `~` is allowed. `origin`'s default branch is always fetched. A
  checkout that stands on it with no changed tracked files is fast-forwarded, any
  other keeps its branch and files, and in one on another branch the local default
  branch is fast-forwarded. In a fetch-only repository nothing moves. A repository
  that cannot be refreshed is named among the problems of the watching, and the others
  go on. Nothing is installed or restarted.
- `watch install` writes a systemd user service that survives a logout when lingering
  is on for the user. `scripts/install-skills.sh` restarts it; the runs it started
  keep going. Elsewhere, keep `agent-projects watch run` running yourself.
- The loop is built to keep going. `watch.yaml` is saved even when a round fails, so
  a chat that was started is never started twice. An error on one event fails that
  event, with the reason in its note, and the others go on. A run that ends gives its
  ticket back when it did not. An event whose check or run can no longer be reached
  is freed with `watch dismiss`. After a restart of the machine a process number is
  trusted only when its command line names the run's folder.
- Names of people and statuses from the tracker are reduced to plain words before
  they go into a prompt, and the text of a ticket or comment reaches only the check,
  between fences that hold a random word. Removing a project removes a worktree only
  when it is named after the run, as the runner names them.
- The events that wait are a queue. The loop starts the oldest first, and only while
  fewer than the limit run: three unless `watch limit <n>` says otherwise. Checks
  have a queue of their own with the same limit. A reading that adds more events
  than the limit also sends the project chat one line, so that the developer can
  drop part of a burst.
- A line that the project chat has not read yet is listed under `undelivered` in
  `agent-projects status`. The loop starts no chat and wakes none: a project whose
  chat is closed keeps its lines until that chat runs the wait command again, and a
  stopped project keeps none.
- `watch digest --at <HH:MM> [--timezone <name>]` turns on a daily summary: after
  that time of day, each project whose runs did something gets one message with
  what finished, what failed, what waits for the developer, and what the runs cost.
- An event that has been over for thirty days is forgotten with its folders; its key
  stays, so the same move or comment is not taken for news again. Old message
  folders go the same way. An event whose run still has a worktree, beside the
  repository or in the run's folder, is kept with its folders.
- A project has `section: true` unless it was made with `project create --no-section`
  or turned off with `agent-projects project section <name> off`. The script does
  nothing with it: the skills read it and have each chat of the project file itself
  into a sidebar section named after the project.
- `pause` creates `agent-projects/paused`. While it is there, nothing is read from
  the tracker and nothing starts; runs already going finish.
- The Linear key is read from `~/.config/agent-projects/linear-api-key`
  (`AGENT_PROJECTS_LINEAR_KEY_FILE` names another file) and goes only into the request
  header. `agent-projects init` says whether Linear answers and whether the loop runs.
