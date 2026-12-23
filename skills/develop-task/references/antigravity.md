# Antigravity runtime adapter

Antigravity is Google's `agy` CLI and app; its runner vendor is `gemini`. This file maps
the skill mechanics to Antigravity directly. Read [`claude-code.md`](claude-code.md)'s
`## Model map` section for tier/peer model mapping only — do **not** apply Claude-only
sections of `claude-code.md` (`claude -p`, Bash `run_in_background`, Claude `--worktree`
git-substring ban, or `mcp__hearthbot__*` project threads) in Antigravity. Gates,
ownership, requirements fidelity, and bounded loops stay as the skill says.

## Detection and invocation

- Antigravity sets `ANTIGRAVITY_AGENT=1` for every shell command, together with
  `ANTIGRAVITY_CONVERSATION_ID`, `ANTIGRAVITY_LS_ADDRESS`, `ANTIGRAVITY_CSRF_TOKEN`, and
  `ANTIGRAVITY_PROJECT_ID` (verified on `agy` 1.5.26).
- `$skill-name` in the skill text means `/skill-name`, as in Claude Code.
- Skills are installed for it as copies into `~/.gemini/config/skills` by
  `scripts/install-skills.sh`, not as symlinks: run the script again after a change in
  this repository. `agents/*.toml` roles are read by `agent-runner` from
  `${CODEX_HOME:-$HOME/.codex}/agents/`.

## Delegation backend

- Every job goes through `agent-runner`, the only way to get an exact role, model, and effort: use
  the scheme commands (`agent-dev`, `agent-review`, `agent-brainstorm`) or
  `agent-run-manifest` as in [`references/agent-runner.md`](agent-runner.md). Both
  `agent-run-manifest init --workspace <path>` and `agent-run-manifest usage` / `finish`
  **automatically read** the active Antigravity transcript at
  `~/.gemini/antigravity/brain/$ANTIGRAVITY_CONVERSATION_ID/.system_generated/logs/transcript.jsonl`
  (detecting main's model for `--mode main_ceiling` and reporting `main` token usage).
  Pass `--main-model <model id>` only as a fallback if no transcript file exists on disk.
- Run long-running commands (`agent-dev`, `agent-review`, `agent-brainstorm`, a
  repository wait command) with `run_command` and `NotificationTimeoutSeconds: 900` (15
  minutes). The command's end wakes the chat immediately; if it is still running at 15
  minutes, the notification wakes the chat so the developer does not sit through an hour
  of silence. On that wake-up, read the latest `[HH:MM:SS]` step line (call `manage_task`
  `status` once, or `agent-* status <run folder>`), post one short progress line in the
  developer's language (plain status and elapsed time, no internal step/job names), arm one
  one-shot `schedule(DurationSeconds=900, TimerCondition="<task_id>", ...)` timer if the
  command is still running, and end your turn. The timer cancels itself as soon as the
  command finishes. Never poll in a loop. While a runner command is still working on a
  step, never read partial `findings.yaml` or in-progress job outputs to put a design
  question to the developer before the step finishes or exits 3; and on exit 3, never use
  `--answer` for this chat's own decision — pass `--chat-decision` when the skill's rule
  allows deciding without asking, and ask the developer otherwise. To abort cleanly and
  release ticket and stands, run `agent-dev stop <run folder>` (or
  `agent-review`/`agent-brainstorm stop`).
- Antigravity's own `invoke_subagent` and `define_subagent` are not used: they take no
  effort and cannot pick a role.
- When filtering large MCP tool outputs saved to `.system_generated/steps/<N>/output.txt`,
  use `jq` or a single-quoted heredoc (`python3 - <<'PY'`) — never double-quoted
  `python3 -c "..."` with escaped quotes, which frequently fails with `SyntaxError`.

## Tool map

| Skill text | Antigravity tool |
| --- | --- |
| `spawn_agent`, `Agent` | `agent-dev` / `agent-review` / `agent-brainstorm`, or `agent-run-manifest dispatch` |
| `SendMessage` | `send_message` |
| `AskUserQuestion`, `request_user_input` | `ask_question` |
| Bash `run_in_background`, `TaskStop` | `run_command` (async / background) + `manage_task` |
| MCP tools | `call_mcp_tool` |
| Chat title | the Antigravity row of [`../chat-title/SKILL.md`](../chat-title/SKILL.md) |
| `update_plan` | `update_steps` (and `update_focus` for phase status) |
| `apply_patch` | `edit_file` / `write_file` |

Repository guidance: read `AGENTS.md` files; read `CLAUDE.md` files too if they exist.
