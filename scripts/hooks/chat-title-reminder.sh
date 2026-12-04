#!/bin/sh
# Claude Code UserPromptSubmit hook: remind the chat to keep its title current, to
# check serious answers instead of answering from memory, and to write Russian with the
# developers' words (global/AGENTS.md). A chat reads the global rules when it starts and
# after a compaction, so a rule added later reaches a running chat only through this line.
# Claude Code applies a skill only when the model thinks the task needs it, so the
# chat-title skill was skipped in many chats. The printed line is added to the context.
# agent-runner workers set AGENT_RUNNER_JOB and never rename chats.
[ -n "${AGENT_RUNNER_JOB:-}" ] && exit 0
cat >/dev/null
echo "Apply the chat-title skill: before you reply, make sure this chat's title matches its current status and workflow, and rename it if it does not."
echo "If the question matters and is not simple, check the code, docs, or reliable sources before you answer, and say what you checked; never answer it from memory."
echo "In Russian text, keep development terms as developers say them, never translated: «релиз» and «деплой», not «выкладка»; rollback, «роллбэкнуть», «ревертнуть», not «откат» or «откатить»; merge and «смержить», not «слияние»; worktree, not «рабочая копия»; «билд», «лог», env-переменная, credentials, «мок»; head or «хэд», not «голова»; «коммит», not «фиксация». A git, CLI, or code name you read in English stays English or its spoken form. Words the team says in Russian stay Russian: «ветка», «запуск», «прогон», «проверка»."
exit 0
