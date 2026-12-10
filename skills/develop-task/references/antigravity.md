# Antigravity runtime adapter

Antigravity is Google's `agy` CLI and app; its runner vendor is `gemini`. This file
maps the skill text to it. Read it first, then [`claude-code.md`](claude-code.md) for
everything this file does not change: the model map, the routes, and the rules for
gates, ownership, and bounded loops stay as the skill says.

## Detection and invocation

- Antigravity sets `ANTIGRAVITY_AGENT=1` for every shell command, together with
  `ANTIGRAVITY_CONVERSATION_ID`, `ANTIGRAVITY_LS_ADDRESS`, `ANTIGRAVITY_CSRF_TOKEN`, and
  `ANTIGRAVITY_PROJECT_ID` (verified on `agy` 1.5.26).
- `$skill-name` in the skill text means `/skill-name`, as in Claude Code.
- Skills are installed for it as copies into `~/.gemini/config/skills` by
  `scripts/install-skills.sh`, not as symlinks: run the script again after a change in
  this repository. `agents/*.toml` roles are not installed for Antigravity.

## Delegation backend

- `runner` is the default and the only way to get an exact role, model, and effort:
  `agent-run-manifest` and `agent-run-manifest dispatch` as in
  `references/agent-runner.md`. Both `agent-run-manifest init --workspace <path>` and
  `agent-run-manifest usage` / `finish` **automatically read** the active Antigravity
  transcript at `~/.gemini/antigravity/brain/$ANTIGRAVITY_CONVERSATION_ID/.system_generated/logs/transcript.jsonl`
  (decoding `/develop-task` to `$develop-task`, detecting main's model, and reporting
  `main` token usage). Pass `--invocation-file <file> --main-model <model id>` only as a
  fallback if no transcript file exists on disk.
- Antigravity's own `invoke_subagent` takes only `Model` (`inherit`, `flash_lite`,
  `flash`, `pro`) and no effort, and cannot pick a role. Use it only as the `subagents`
  backend fallback: `define_subagent` from `${CODEX_HOME:-$HOME/.codex}/agents/<role>.toml`
  with Model `pro`. The exact model and effort of the route are then not enforced; say so
  in the report.
- When filtering large MCP tool outputs saved to `.system_generated/steps/<N>/output.txt`,
  use `jq` or a single-quoted heredoc (`python3 - <<'PY'`) — never double-quoted
  `python3 -c "..."` with escaped quotes, which frequently fails with `SyntaxError`.

## Tool map

| Skill text | Antigravity (names as the audit found them; not all verified) |
| --- | --- |
| `spawn_agent`, `Agent` | `agent-run-manifest dispatch` (default); `invoke_subagent` or `define_subagent` only as the fallback above |
| `SendMessage` | `send_message` |
| `AskUserQuestion`, `request_user_input` | `ask_question` |
| Bash `run_in_background`, `TaskStop` | `run_command` run asynchronously, then `manage_task` |
| MCP tools | `call_mcp_tool` |
| Chat title | the Antigravity row of the `chat-title` skill |
| `update_plan`, `apply_patch` | the task-list and edit tools Antigravity provides |

Repository guidance: read `AGENTS.md` files; read `CLAUDE.md` files too if they exist.
