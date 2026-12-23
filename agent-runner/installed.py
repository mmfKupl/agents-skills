"""Which installed version this code runs from.

A machine keeps the versions of the runner side by side, each a folder with its `agent-runner`, `skills`
and `agents`. A new run starts in the version installed last; a run that goes on stays in the version that
started it, with the texts and the roles of that version, so that an update never waits for the runs."""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

VERSION_ENV = "AGENT_RUNNER_VERSION"


def version() -> Path | None:
    """The folder of the installed version this code runs from; None in a checkout of the repository.
    The launcher names it in VERSION_ENV, and everything a run starts inherits that."""
    named = os.environ.get(VERSION_ENV)
    here = Path(__file__).resolve().parent.parent
    return here if named and Path(named).resolve() == here else None


def run_file(arguments: list[str], name: str) -> Path | None:
    """The file `name` in the run folder that a command was given, when it was given one; a `start` makes a
    new run. What is no path, such as a long answer, is passed by."""
    for item in arguments[1:] if arguments[:1] != ["start"] else []:
        with contextlib.suppress(OSError, ValueError, RuntimeError):
            if not item.startswith("-") and (Path(item).expanduser() / name).is_file():
                return Path(item).expanduser() / name
    return None


def continue_in(named: str | None, command: str, arguments: list[str]) -> None:
    """Starts `command` again in the version `named`, when a run names another one than this and the machine
    still has it. A version that was removed leaves the run in this one."""
    here = version()
    if here is None or not named or named == here.name:
        return
    other, launcher = here.parent / named, here.parent.parent / "bin" / command
    if (other / "agent-runner").is_dir() and launcher.is_file():
        os.environ[VERSION_ENV] = str(other)
        sys.stdout.flush()
        os.execv(str(launcher), [str(launcher), *arguments])
