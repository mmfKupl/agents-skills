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
      if pgrep -f '/agent-(run-manifest|runner)([[:space:]]|$)' >/dev/null; then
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
    ! pgrep -f '/agent-(run-manifest|runner)([[:space:]]|$)' >/dev/null
}

report() {
  git log --oneline -1
  echo "service: $(systemctl --user is-active $service)"
  $projects init | grep -E "^(watching|messages):"
  local uib="${UIBAKERY_DIR:-$HOME/uibakery}"
  if git -C "$uib" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    git -C "$uib" fetch -q origin dev:dev 2>/dev/null || git -C "$uib" fetch -q origin dev 2>/dev/null || true
    if git -C "$uib" cat-file -e origin/dev:.codex/skills/develop-please/SKILL.md 2>/dev/null &&
       git -C "$uib" cat-file -e origin/dev:.codex/skills/develop-please/references/linear.md 2>/dev/null; then
      local s1 s2
      s1=$(git -C "$uib" show origin/dev:.codex/skills/develop-please/SKILL.md | sha256sum | awk '{print $1}')
      s2=$(git -C "$uib" show origin/dev:.codex/skills/develop-please/references/linear.md | sha256sum | awk '{print $1}')
      if [ "$s1" != "50a248b4f181169e36ac23bcb131e014ad28d35ca7396922180b2663c79da876" ] || [ "$s2" != "c0fa37be2bd22c96574171ef1410e8fa7d3f6158a5b1fb7a47742349d5b9a731" ]; then
        echo "warning: uibakery origin/dev .codex/skills/develop-please changed; check skills/develop-task/references/ui-bakery.md for drift"
      fi
    fi
  fi
}

main "$@"
exit
