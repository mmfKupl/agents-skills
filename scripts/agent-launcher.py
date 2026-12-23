#!/usr/bin/env python3
"""One command of the agent runner, started in the version it belongs to.

`versions/` beside `bin/` keeps the installed versions of the runner side by side, and `current` names the
one a new run starts in. A run and everything it starts name their version in AGENT_RUNNER_VERSION, so they
stay in it when `current` moves on. scripts/install-skills.sh puts this file into `bin/` under each command's
name."""

import os
import sys

VERSION_ENV = "AGENT_RUNNER_VERSION"
ENTRIES = {
    "agent-runner": ("agent_runner", "main"),
    "agent-run-manifest": ("run_manifest", "main"),
    "agent-projects": ("agent_projects", "main"),
    "agent-dev": ("scheme", "main_develop"),
    "agent-review": ("scheme", "main_review"),
    "agent-brainstorm": ("scheme", "main_brainstorm"),
}


def main() -> int:
    # The file itself, also when a command is a link from another folder.
    home = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    command = os.path.basename(sys.argv[0])
    if command not in ENTRIES:
        print(f"{command}: not a command of the agent runner ({', '.join(ENTRIES)})", file=sys.stderr)
        return 2
    version = os.environ.get(VERSION_ENV) or ""
    if not version or not os.path.isdir(os.path.join(version, "agent-runner")):
        version = os.path.realpath(os.path.join(home, "current"))
    if not os.path.isdir(os.path.join(version, "agent-runner")):
        print(f"{command}: no version of the agent runner is installed in {home}", file=sys.stderr)
        return 2
    os.environ[VERSION_ENV] = version
    sys.path.insert(0, os.path.join(version, "agent-runner"))
    module, function = ENTRIES[command]
    return getattr(__import__(module), function)()


if __name__ == "__main__":
    raise SystemExit(main())
