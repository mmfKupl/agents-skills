#!/bin/bash
# Update a machine where project runs go on (the VM) to the latest agents-skills main.
#
# A change to skills, roles, or texts is installed at once: chats read skills on their
# next start, and a run that goes on keeps what it read. A change to agent-runner or to
# the trigger files waits until nothing runs, because the install rebuilds the runner's
# venv under the running jobs and the watching service must stop while the trigger
# files change. Start it detached: setsid nohup scripts/update-machine.sh > log 2>&1 &
#
# Everything is inside main, so bash has read the whole script before git changes it.

main() {
  export PATH=$HOME/.local/bin:$PATH
  local repo projects service old new i
  repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
  projects=${CODEX_HOME:-$HOME/.codex}/tools/agent-runner/bin/agent-projects
  service=agent-projects-watch.service
  cd "$repo" || exit 1
  git fetch -q origin main || exit 1
  old=$(git rev-parse HEAD)
  new=$(git rev-parse origin/main)

  if git diff --quiet "$old" "$new" -- agent-runner skills/project-master/triggers; then
    echo "only skills, roles, and texts changed; installing at $(date -u +%H:%M:%S) UTC"
    git merge -q --ff-only origin/main &&
      AGENT_RUNNER_SKIP=1 ./scripts/install-skills.sh 2>&1 | tail -1 &&
      ./scripts/install-claude.sh 2>&1 | tail -1
    echo "install exit: $?"
    report
    exit 0
  fi

  for i in $(seq 1 720); do
    if idle; then
      # The old code refuses new fields of the trigger files, so it stops for the update.
      systemctl --user stop $service
      sleep 2
      if pgrep -f run_manifest >/dev/null; then
        systemctl --user start $service
        sleep 20
        continue
      fi
      echo "nothing runs after $i checks; installing at $(date -u +%H:%M:%S) UTC"
      git merge -q --ff-only origin/main &&
        ./scripts/install-skills.sh 2>&1 | tail -1 &&
        ./scripts/install-claude.sh 2>&1 | tail -1
      echo "install exit: $?"
      systemctl --user start $service
      sleep 3
      report
      exit 0
    fi
    sleep 20
  done
  echo "still busy after 4 hours; nothing installed"
  exit 1
}

idle() {
  local out
  out=$($projects watch list 2>/dev/null) || return 1
  [ "$(echo "$out" | awk '/^  running:/{print $2}')" = "0" ] &&
    [ "$(echo "$out" | awk '/^  waiting:/{print $2}')" = "0" ] &&
    ! pgrep -f run_manifest >/dev/null
}

report() {
  git log --oneline -1
  echo "service: $(systemctl --user is-active $service)"
  $projects init | grep -E "^(watching|messages):"
  local uib="${UIBAKERY_DIR:-$HOME/uibakery}"
  if [ -d "$uib/.git" ]; then
    local s1 s2
    s1=$(git -C "$uib" show origin/dev:.codex/skills/develop-please/SKILL.md 2>/dev/null | sha256sum | awk '{print $1}')
    s2=$(git -C "$uib" show origin/dev:.codex/skills/develop-please/references/linear.md 2>/dev/null | sha256sum | awk '{print $1}')
    if [ -n "$s1" ] && { [ "$s1" != "ddf7bc383eb588a36680ab8b72c9131a2508b1cd40c2168fd4fb86db95de8abd" ] || [ "$s2" != "b95b4e76fcb75d346d18aee7a5c0a654d3baff8f7e369e69cc7eb627d6a1c06a" ]; }; then
      echo "warning: uibakery origin/dev .codex/skills/develop-please changed; check skills/develop-task/references/ui-bakery.md for drift"
    fi
  fi
}

main "$@"
exit
