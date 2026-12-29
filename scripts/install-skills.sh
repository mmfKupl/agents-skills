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

# The runner is installed as versions side by side, so that an update never waits for the
# runs that go on:
#   tools/agent-runner/bin/python       the environment with the runner's dependencies
#   tools/agent-runner/bin/<command>    scripts/agent-launcher.py under each command's name
#   tools/agent-runner/versions/<id>/   one version: its agent-runner, skills and agents
#   tools/agent-runner/current          the version a new run starts in
# A run names its version in run.yaml and goes on in it; see agent-runner/installed.py.
RUNNER_COMMANDS=(agent-runner agent-run-manifest agent-projects agent-dev agent-review agent-brainstorm)
# A version stays while it is one of the newest or young enough for a run to still be in it.
RUNNER_VERSIONS_KEPT=20
RUNNER_VERSION_DAYS=14

# Moves `current` to a version in one step, so that no call finds it missing.
point_current() {
  rm -f "$1/current.new"
  ln -s "$2" "$1/current.new"
  "$1/bin/python" -c 'import os, sys; os.replace(sys.argv[1] + ".new", sys.argv[1])' "$1/current"
}

# An environment made before the versions has the runner installed into it as a package.
# The processes that started then still read its modules, so the modules go only when none
# of those processes is left. The commands in bin/ are the launcher's by then and stay.
retire_packaged_runner() {
  [[ -f "$1/versions/.since" ]] || return 0
  "$1/bin/python" - "$1" <<'PY'
import csv, glob, os, shutil, subprocess, sys, time

home = sys.argv[1]
packages = glob.glob(os.path.join(home, "lib", "python*", "site-packages"))
records = [found for folder in packages for found in glob.glob(os.path.join(folder, "codex_agent_runner-*.dist-info"))]
since = os.path.getmtime(os.path.join(home, "versions", ".since"))


def started(pid):
    shown = subprocess.run(["ps", "-o", "etime=", "-p", pid], capture_output=True, text=True).stdout.strip()
    days, _, clock = shown.rpartition("-")
    seconds = 0
    for part in clock.split(":") if clock else []:
        seconds = seconds * 60 + int(part)
    return time.time() - seconds - int(days or 0) * 86400 if shown else time.time()


running = subprocess.run(["pgrep", "-f", home + "/bin/"], capture_output=True, text=True).stdout.split()
# `ps` gives whole seconds, so a start is known to a second: the install waits two after it writes `.since`.
if records and not any(started(pid) < since + 1 for pid in running):
    for record in records:
        folder = os.path.dirname(record)
        with open(os.path.join(record, "RECORD"), encoding="utf-8", newline="") as rows:
            names = [row[0] for row in csv.reader(rows) if row and not row[0].startswith("..") and not os.path.isabs(row[0])]
        for name in names:
            if os.path.dirname(name) in ("", "__pycache__") and os.path.isfile(os.path.join(folder, name)):
                os.remove(os.path.join(folder, name))
        shutil.rmtree(record, ignore_errors=True)
    print("Removed the runner that was installed into the environment as a package")
PY
}

install_agent_runner() {
  local source_dir="${repo_root}/agent-runner"
  local home="${codex_home}/tools/agent-runner"
  local python_bin version target staged probe previous command old changed=1 launcher_changed=0

  if [[ ! -f "${source_dir}/pyproject.toml" ]]; then
    echo "Agent runner source not found: ${source_dir}" >&2
    return 1
  fi

  if [[ ! -x "${home}/bin/python" ]]; then
    if ! python_bin="$(select_agent_runner_python)"; then
      echo "agent-runner requires Python 3.10 or newer" >&2
      echo "Set AGENT_RUNNER_PYTHON to an eligible interpreter" >&2
      return 1
    fi
    "${python_bin}" -m venv "${home}"
  fi

  # Only the dependencies go into the environment, and only when their list changed: what
  # is rewritten there is rewritten under every run that goes on.
  "${home}/bin/python" -c 'import re, sys
listed = re.search(r"^dependencies\s*=\s*\[(.*?)\]", open(sys.argv[1], encoding="utf-8").read(), re.S | re.M).group(1)
print("\n".join(re.findall(r"\"([^\"]+)\"", listed)))' "${source_dir}/pyproject.toml" > "${home}/dependencies.new"
  if cmp -s "${home}/dependencies.new" "${home}/dependencies.txt"; then
    rm -f "${home}/dependencies.new"
  else
    "${home}/bin/python" -m pip install --disable-pip-version-check --quiet -r "${home}/dependencies.new"
    mv -f "${home}/dependencies.new" "${home}/dependencies.txt"
  fi

  retire_packaged_runner "${home}"

  # The new version and the launcher are made beside what is installed and checked there:
  # nothing that a call reads changes before every command has started with them.
  mkdir -p "${home}/versions"
  staged="${home}/versions/.new-$$"
  probe="${home}/versions/.probe-$$"
  rm -rf "${staged}" "${probe}"
  mkdir -p "${staged}/agent-runner" "${probe}/bin"
  cp "${source_dir}"/*.py "${staged}/agent-runner/"
  cp -R "${repo_root}/skills" "${repo_root}/agents" "${staged}/"
  find "${staged}" -name __pycache__ -prune -exec rm -rf {} +
  { printf '#!%s\n' "${home}/bin/python"; tail -n +2 "${repo_root}/scripts/agent-launcher.py"; } > "${probe}/bin/agent-launcher"
  chmod +x "${probe}/bin/agent-launcher"

  previous="$(readlink "${home}/current" 2>/dev/null || true)"
  if [[ -n "${previous}" ]] && diff -rq -x __pycache__ "${staged}" "${home}/${previous}" >/dev/null 2>&1; then
    changed=0
  fi
  cmp -s "${probe}/bin/agent-launcher" "${home}/bin/agent-launcher" || launcher_changed=1
  for command in "${RUNNER_COMMANDS[@]}"; do
    [[ "$(readlink "${home}/bin/${command}" 2>/dev/null || true)" == agent-launcher ]] || launcher_changed=1
  done
  if [[ "${changed}" == 0 && "${launcher_changed}" == 0 ]]; then
    rm -rf "${staged}" "${probe}"
    echo "agent-runner is up to date: ${previous#versions/}"
    return 0
  fi

  for command in "${RUNNER_COMMANDS[@]}"; do
    ln -s agent-launcher "${probe}/bin/${command}"
    if ! env -u PYTHONPATH AGENT_RUNNER_VERSION="${staged}" "${probe}/bin/${command}" --help >/dev/null; then
      rm -rf "${staged}" "${probe}"
      echo "${command} of the new version does not start; kept what is installed" >&2
      return 1
    fi
  done

  if [[ "${changed}" == 1 ]]; then
    version="$(date -u +%Y%m%dT%H%M%S)-$(git -C "${repo_root}" rev-parse --short HEAD 2>/dev/null || echo local)"
    [[ ! -e "${home}/versions/${version}" ]] || version="${version}-$$"
    target="${home}/versions/${version}"
    find "${staged}" -name __pycache__ -prune -exec rm -rf {} +
    mv "${staged}" "${target}"
  else
    version="${previous#versions/}"
    rm -rf "${staged}"
  fi
  # The launcher, then the version it reads, then the commands: each step leaves every command working.
  mv -f "${probe}/bin/agent-launcher" "${home}/bin/agent-launcher"
  rm -rf "${probe}"
  [[ "${changed}" == 0 ]] || point_current "${home}" "versions/${version}"
  for command in "${RUNNER_COMMANDS[@]}"; do
    if [[ "$(readlink "${home}/bin/${command}" 2>/dev/null || true)" != agent-launcher ]]; then
      ln -sf agent-launcher "${home}/bin/${command}.new"
      mv -f "${home}/bin/${command}.new" "${home}/bin/${command}"
    fi
  done
  # From here on no process reads the runner as a package of the environment.
  if [[ ! -f "${home}/versions/.since" ]]; then
    touch "${home}/versions/.since"
    sleep 2
  fi

  ls -1 "${home}/versions" | sort | awk -v keep="${RUNNER_VERSIONS_KEPT}" '{ rows[NR] = $0 } END { for (i = 1; i <= NR - keep; i++) print rows[i] }' |
    while IFS= read -r old; do
      [[ "versions/${old}" != "$(readlink "${home}/current")" ]] || continue
      [[ -z "$(find "${home}/versions/${old}" -maxdepth 0 -mtime "+${RUNNER_VERSION_DAYS}" 2>/dev/null)" ]] ||
        rm -rf "${home}/versions/${old:?}"
    done

  echo "Installed agent-runner ${version} to ${home}/bin/agent-runner"

  # The watching service keeps the version it started in until it restarts. Runs that it
  # started are separate processes and keep going, each in its own version.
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

# After it each entry of the source equals the target's entry of that name, so that a file the
# repository removed does not stay in the copy. What only the target has stays.
install_tree() {
  local source_dir="$1"
  local target_dir="$2"
  local label="$3"
  local track_managed="${4:-1}"
  local name source target path

  if [[ ! -d "${source_dir}" ]]; then
    echo "${label} source directory not found, skipping: ${source_dir}"
    return
  fi

  mkdir -p "${target_dir}"
  if [[ "${source_dir}" -ef "${target_dir}" ]]; then
    echo "${label} target ${target_dir} is the source itself, skipping"
    return
  fi
  if [[ "${track_managed}" == 1 ]]; then
    sync_managed_entries "${source_dir}" "${target_dir}"
  fi

  while IFS= read -r name; do
    [[ -n "${name}" ]] || continue
    source="${source_dir}/${name}"
    target="${target_dir}/${name}"
    # The link itself goes, never what it points to: a copy into it would change the folder it names.
    [[ ! -L "${target}" ]] || rm -f "${target}"
    # Another install may run at the same time, so nothing here removes what it copies: `cp` fails
    # on a file the other one made in the same moment and writes over it the second time, and what
    # the source does not have is removed after the copy, where the other one may have removed it.
    if [[ ! -d "${source}" ]]; then
      cp -p "${source}" "${target}" 2>/dev/null || cp -p "${source}" "${target}"
    else
      mkdir -p "${target}"
      cp -Rp "${source}/." "${target}/" 2>/dev/null || cp -Rp "${source}/." "${target}/"
      (cd "${target}" && { find . -mindepth 1 2>/dev/null || true; }) | while IFS= read -r path; do
        [[ "${path}" != */.DS_Store && ( -e "${source}/${path}" || -L "${source}/${path}" ) ]] || rm -rf "${target:?}/${path}"
      done
    fi
  done < <(ls -1A "${source_dir}" | grep -Ev '^(\.DS_Store|\.system|\.agents-skills-managed)$' || true)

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
install_agent_runner
