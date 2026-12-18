#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
codex_home="${CODEX_HOME:-${HOME}/.codex}"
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

select_agent_runner_python() {
  local candidate
  local -a candidates

  if [[ -n "${AGENT_RUNNER_PYTHON:-}" ]]; then
    candidates=("${AGENT_RUNNER_PYTHON}")
  else
    candidates=(python3.12 python3.11 python3.10 python3)
  fi

  for candidate in "${candidates[@]}"; do
    if command -v "${candidate}" >/dev/null 2>&1 &&
      "${candidate}" -c 'import sys; raise SystemExit(sys.version_info < (3, 10))'; then
      command -v "${candidate}"
      return 0
    fi
  done

  return 1
}

install_agent_runner() {
  local source_dir="${repo_root}/agent-runner"
  local target_venv="${codex_home}/tools/agent-runner"
  local python_bin

  if [[ ! -f "${source_dir}/pyproject.toml" ]]; then
    echo "Agent runner source not found: ${source_dir}" >&2
    return 1
  fi

  if ! python_bin="$(select_agent_runner_python)"; then
    echo "agent-runner requires Python 3.10 or newer" >&2
    echo "Set AGENT_RUNNER_PYTHON to an eligible interpreter" >&2
    return 1
  fi

  # setuptools copies build/lib into the wheel, so a module deleted from the source
  # would come back from an earlier build.
  rm -rf "${source_dir}/build" "${source_dir}"/*.egg-info
  "${python_bin}" -m venv "${target_venv}"
  "${target_venv}/bin/python" -m pip install \
    --disable-pip-version-check \
    --force-reinstall \
    "${source_dir}"
  "${target_venv}/bin/agent-runner" --help >/dev/null
  "${target_venv}/bin/agent-run-manifest" --help >/dev/null
  "${target_venv}/bin/agent-projects" --help >/dev/null
  "${target_venv}/bin/agent-dev" --help >/dev/null
  "${target_venv}/bin/agent-review" --help >/dev/null
  "${target_venv}/bin/agent-brainstorm" --help >/dev/null

  echo "Installed agent-runner to ${target_venv}/bin/agent-runner"

  # The watching service keeps the old code in memory until it restarts. Runs that it
  # started are separate processes and keep going.
  if command -v systemctl >/dev/null 2>&1 &&
    systemctl --user is-active --quiet agent-projects-watch.service 2>/dev/null; then
    systemctl --user restart agent-projects-watch.service
    echo "Restarted agent-projects-watch.service"
  fi
}

remove_obsolete_skills() {
  local skills_dir="$1"
  local obsolete_skill

  for obsolete_skill in \
    delegation-prompt develop-loop openspec-workflow unslop \
    incident-report-pdf diff-review develop-draft ticket-title develop-please; do
    if [[ -d "${skills_dir}/${obsolete_skill}" || -L "${skills_dir}/${obsolete_skill}" ]]; then
      rm -rf "${skills_dir:?}/${obsolete_skill}"
      echo "Removed obsolete skill ${obsolete_skill} from ${skills_dir}"
    fi
  done
  if [[ "${install_personal}" != 1 && ( -d "${skills_dir}/pdf-analysis-images" || -L "${skills_dir}/pdf-analysis-images" ) ]]; then
    rm -rf "${skills_dir:?}/pdf-analysis-images"
    echo "Removed personal skill pdf-analysis-images from ${skills_dir} (pass --personal to install)"
  fi
}

remove_obsolete_agents() {
  local agents_dir="$1"
  local extension="$2"
  local obsolete_agent

  for obsolete_agent in \
    openspec-steward postflight-review preflight-review diff-review draft-review \
    repo-practice-review best-practice-review developer-stand-in first-read-check visual-review \
    approach-planner code-simplicity-review test-review diagnosis-review; do
    if [[ -f "${agents_dir}/${obsolete_agent}.${extension}" ]]; then
      rm -f "${agents_dir}/${obsolete_agent}.${extension}"
      echo "Removed obsolete agent ${obsolete_agent}.${extension} from ${agents_dir}"
    fi
  done
}

sync_managed_entries() {
  local source_dir="$1"
  local target_dir="$2"
  local manifest_file="${target_dir}/.agents-skills-managed"
  local current_entries entry

  mkdir -p "${target_dir}"
  current_entries="$(ls -1A "${source_dir}" | grep -Ev '^(\.DS_Store|\.system|\.agents-skills-managed)$' | sort || true)"

  if [[ -f "${manifest_file}" ]]; then
    while IFS= read -r entry; do
      [[ -n "${entry}" ]] || continue
      if ! printf '%s\n' "${current_entries}" | grep -Fxq "${entry}"; then
        rm -rf "${target_dir:?}/${entry}"
        echo "Removed retired managed entry ${entry} from ${target_dir}"
      fi
    done < "${manifest_file}"
  fi

  printf '%s\n' "${current_entries}" > "${manifest_file}"
}

install_tree() {
  local source_dir="$1"
  local target_dir="$2"
  local label="$3"
  local track_managed="${4:-1}"

  if [[ ! -d "${source_dir}" ]]; then
    echo "${label} source directory not found, skipping: ${source_dir}"
    return
  fi

  mkdir -p "${target_dir}"
  if [[ "${track_managed}" == 1 ]]; then
    sync_managed_entries "${source_dir}" "${target_dir}"
  fi

  if command -v rsync >/dev/null 2>&1; then
    rsync -a --exclude=".DS_Store" --exclude=".system" "${source_dir}/" "${target_dir}/"
  else
    cp -R "${source_dir}/." "${target_dir}/"
  fi

  echo "Installed ${label} from ${source_dir} to ${target_dir}"
}

# Install the global rules as the user AGENTS.md, replacing only a missing, empty, or
# previously installed copy.
install_global_rules() {
  local source="${repo_root}/global/AGENTS.md"
  local target="${1:-${codex_home}/AGENTS.md}"
  mkdir -p "$(dirname "${target}")"

  if [[ -s "${target}" ]] && ! cmp -s "${target}" "${source}" && ! grep -q "^# Global rules$" "${target}"; then
    echo "Kept your ${target}; add ${source} to it by hand" >&2
    return 0
  fi
  cp "${source}" "${target}"
}

remove_obsolete_skills "${codex_home}/skills"
remove_obsolete_skills "${CLAUDE_CONFIG_DIR:-${HOME}/.claude}/skills"
remove_obsolete_agents "${codex_home}/agents" toml
remove_obsolete_agents "${CLAUDE_CONFIG_DIR:-${HOME}/.claude}/agents" md
install_global_rules
install_tree "${repo_root}/skills" "${codex_home}/skills" "skills"
install_tree "${repo_root}/agents" "${codex_home}/agents" "agents"
if [[ "${install_personal}" == 1 && -d "${repo_root}/skills-personal" ]]; then
  install_tree "${repo_root}/skills-personal" "${codex_home}/skills" "personal skills" 0
fi
# The Antigravity CLI (`agy`) reads global skills and rules from ~/.gemini/config. Each
# skill is a slash command there, as in Claude Code. Only on a machine that has the CLI.
if command -v agy >/dev/null 2>&1 || [[ -x "${HOME}/.local/bin/agy" ]]; then
  remove_obsolete_skills "${HOME}/.gemini/config/skills"
  install_global_rules "${HOME}/.gemini/config/AGENTS.md"
  install_tree "${repo_root}/skills" "${HOME}/.gemini/config/skills" "skills for Antigravity"
  if [[ "${install_personal}" == 1 && -d "${repo_root}/skills-personal" ]]; then
    install_tree "${repo_root}/skills-personal" "${HOME}/.gemini/config/skills" "personal skills for Antigravity" 0
  fi
fi
# AGENT_RUNNER_SKIP=1 keeps the installed runner: scripts/update-machine.sh sets it when
# agent-runner did not change, so that runs going on keep their venv.
if [[ "${AGENT_RUNNER_SKIP:-}" == 1 ]]; then
  echo "Kept the installed agent-runner (AGENT_RUNNER_SKIP=1)"
else
  install_agent_runner
fi
