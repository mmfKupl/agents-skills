#!/usr/bin/env bash
set -euo pipefail

# Install the skills and custom agents from this repository into Claude Code.
# Skills are symlinked so `git pull` updates them; agents are generated from agents/*.toml.

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
claude_home="${CLAUDE_CONFIG_DIR:-${HOME}/.claude}"
skills_dir="${claude_home}/skills"
agents_dir="${claude_home}/agents"
install_personal=0

for arg in "$@"; do
  case "${arg}" in
    --personal) install_personal=1 ;;
    *)
      echo "Unknown option: ${arg}" >&2
      echo "Usage: $0 [--personal]" >&2
      exit 2
      ;;
  esac
done

link_skills_from() {
  local source_root="$1"
  local skill_dir name target

  [[ -d "${source_root}" ]] || return 0
  for skill_dir in "${source_root}"/*/; do
    name="$(basename "${skill_dir}")"
    target="${skills_dir}/${name}"
    [[ -f "${skill_dir}/SKILL.md" ]] || continue

    if [[ -e "${target}" && ! -L "${target}" ]]; then
      echo "Skipping ${name}: ${target} exists and is not a symlink" >&2
      continue
    fi
    ln -sfn "${skill_dir%/}" "${target}"
    echo "Linked skill ${name} -> ${target}"
  done
}

prune_stale_skill_links() {
  local entry dest

  mkdir -p "${skills_dir}"
  for entry in "${skills_dir}"/*; do
    [[ -L "${entry}" ]] || continue
    dest="$(readlink "${entry}")"
    case "${dest}" in
      "${repo_root}/skills/"*|"${repo_root}/skills-personal/"*)
        if [[ ! -f "${dest}/SKILL.md" ]] || [[ "${install_personal}" != 1 && "${dest}" == "${repo_root}/skills-personal/"* ]]; then
          rm -f "${entry}"
          echo "Removed retired skill symlink ${entry}"
        fi
        ;;
    esac
  done
}

link_skills() {
  mkdir -p "${skills_dir}"
  prune_stale_skill_links
  link_skills_from "${repo_root}/skills"
  if [[ "${install_personal}" == 1 ]]; then
    link_skills_from "${repo_root}/skills-personal"
  fi
}

install_agents() {
  python3 "${repo_root}/scripts/codex_agents_to_claude.py" "${repo_root}/agents" "${agents_dir}"
}

# Register the chat-title reminder as a UserPromptSubmit hook in the user settings,
# keeping every other setting and hook. Running this again changes nothing.
install_hooks() {
  local hook="${claude_home}/hooks/chat-title-reminder.sh"

  mkdir -p "${claude_home}/hooks"
  ln -sfn "${repo_root}/scripts/hooks/chat-title-reminder.sh" "${hook}"
  python3 - "${claude_home}/settings.json" "${hook}" <<'PY'
import json
import sys
from pathlib import Path

path, command = Path(sys.argv[1]), sys.argv[2]
settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
changed = False
for event_name in ("UserPromptSubmit", "PreCompact"):
    groups = settings.setdefault("hooks", {}).setdefault(event_name, [])
    if not any(hook.get("command") == command for group in groups for hook in group.get("hooks", [])):
        groups.append({"hooks": [{"type": "command", "command": command, "timeout": 5}]})
        changed = True
if changed:
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    print(f"Updated chat-title hooks in {path}")
PY
}

# Link the global rules as the user CLAUDE.md, replacing only a missing or empty file.
install_global_rules() {
  local target="${claude_home}/CLAUDE.md"

  if [[ -s "${target}" && ! -L "${target}" ]]; then
    echo "Kept your ${target}; add ${repo_root}/global/AGENTS.md to it by hand" >&2
    return 0
  fi
  ln -sfn "${repo_root}/global/AGENTS.md" "${target}"
}

link_skills
install_agents
install_hooks
install_global_rules
