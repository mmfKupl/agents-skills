#!/bin/bash
# Update a machine where project runs go on (the VM) to the latest agents-skills main.
#
# Nothing waits for the runs that go on. The runner is installed as a new version beside
# the ones in use (scripts/install-skills.sh): a run stays in the version that started it,
# with that version's texts and roles, and a new run starts in the new one. Chats read
# skills on their next start.
#
# Everything is inside main, so bash has read the whole script before git changes it.

main() {
  export PATH=$HOME/.local/bin:$PATH
  local repo projects service out code
  repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
  projects=${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects
  service=agent-projects-watch.service
  cd "$repo" || exit 1
  git fetch -q origin main || exit 1
  echo "installing at $(date -u +%H:%M:%S) UTC"
  git merge -q --ff-only origin/main || { echo "cannot fast-forward to origin/main"; exit 1; }
  # Whatever started this script, the install is checked in the version it makes.
  out=$(env -u AGENT_RUNNER_VERSION -u PYTHONPATH ./scripts/install-skills.sh 2>&1)
  code=$?
  echo "$out" | grep -E "agent-runner|Restarted|Went back" || echo "$out" | tail -3
  if [ "$code" -eq 0 ]; then
    ./scripts/install-claude.sh 2>&1 | tail -1
    code=${PIPESTATUS[0]}
  fi
  echo "install exit: $code"
  git log --oneline -1
  echo "service: $(systemctl --user is-active $service)"
  env -u AGENT_RUNNER_VERSION -u PYTHONPATH "$projects" init | grep -E "^(watching|messages):"
}

main "$@"
exit
