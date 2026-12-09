#!/bin/sh
# Claude Code UserPromptSubmit / PreCompact hook: remind interactive chats to keep their
# title current, check serious answers instead of answering from memory, and write
# Russian with developers' words (global/AGENTS.md).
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
echo "If the question matters and is not simple, check the code, docs, or reliable sources before you answer, and say what you checked; never answer it from memory."
echo "In Russian text, keep development terms as developers say them, never translated: «релиз» and «деплой», not «выкладка»; rollback, «роллбэкнуть», «ревертнуть», not «откат» or «откатить»; merge and «смержить», not «слияние»; worktree, not «рабочая копия»; «билд», «лог», env-переменная, credentials, «мок»; head or «хэд», not «голова»; «коммит», not «фиксация». A git, CLI, or code name you read in English stays English or its spoken form. Words the team says in Russian stay Russian: «ветка», «запуск», «прогон», «проверка»."
exit 0
