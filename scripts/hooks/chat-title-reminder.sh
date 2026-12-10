#!/bin/sh
# Claude Code UserPromptSubmit / PreCompact hook: remind interactive chats to keep their
# title current. Global writing and fact-checking rules already live in global/AGENTS.md.
# Headless workers (`AGENT_RUNNER_JOB`) and headless background chats (`AGENT_RUNNER_HEADLESS_CHAT`)
# never rename chats and skip this hook.
[ -n "${AGENT_RUNNER_JOB:-}" ] || [ -n "${AGENT_RUNNER_HEADLESS_CHAT:-}" ] && exit 0
payload=$(cat)
event=$(printf '%s' "$payload" | sed -n 's/.*"hook_event_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)
session=$(printf '%s' "$payload" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)
session=${session:-${CLAUDE_CODE_SESSION_ID:-}}
safe_session=$(printf '%s' "$session" | tr -cd 'A-Za-z0-9_.-')
marker=""
if [ -n "$safe_session" ]; then
  marker="/tmp/claude-title-reminded-${safe_session}"
fi
if [ "$event" = "PreCompact" ]; then
  [ -n "$marker" ] && rm -f "$marker"
  exit 0
fi
if [ -n "$marker" ] && [ -f "$marker" ]; then
  echo "Apply chat-title only if status (W/R/B/D) or workflow changed; never retry a refused rename."
  exit 0
fi
[ -n "$marker" ] && : > "$marker" 2>/dev/null || true
echo "Apply the chat-title skill: before you reply, make sure this chat's title matches its current status and workflow, and rename it if it does not (if a rename is refused, do not retry)."
exit 0
