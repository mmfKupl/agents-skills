"""develop-task's contract: what the worker builds, how the result is checked, and how it
reaches the remote. The chat writes `contract.yaml`; this module refuses a file the steps
could not run safely."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

KEYS = ("criteria", "owned_paths", "verify", "commit_message", "branch", "base", "pr", "wait", "setup", "visible_change", "media",
        "tracker")
# `criteria` may be left out: a run with a Scope takes the requirements from it.
REQUIRED = ("owned_paths", "verify", "commit_message", "branch", "base", "pr", "visible_change")
PR_KEYS = ("title", "body_file", "draft")
SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "fish", "cmd", "cmd.exe", "powershell", "pwsh")


class ContractError(ValueError):
    """A contract the steps cannot run; the message says what to change."""


@dataclass(frozen=True)
class Command:
    name: str
    cwd: str
    argv: tuple[str, ...]

    def as_check(self) -> dict[str, Any]:
        return {"name": self.name, "cwd": self.cwd, "argv": list(self.argv)}


@dataclass(frozen=True)
class PullRequest:
    title: str
    body_file: Path
    draft: bool


@dataclass(frozen=True)
class Contract:
    criteria: tuple[str, ...]
    owned_paths: tuple[str, ...]
    verify: tuple[Command, ...]
    commit_message: str
    branch: str
    base: str
    pr: PullRequest
    wait: tuple[str, ...] | None
    visible_change: bool
    media: tuple[Path, ...] = ()
    setup: tuple[str, ...] | None = None
    # What the chat set in the tracker at the start of work; a run with a ticket requires it.
    tracker: str = ""


def _strings(value: Any, key: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item.strip() for item in value):
        raise ContractError(f"{key} must be a non-empty list of strings")
    return tuple(item.strip() for item in value)


def _text(value: Any, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"{key} must be a non-empty string")
    return value.strip()


def _argv(value: Any, key: str) -> tuple[str, ...]:
    if isinstance(value, str):
        raise ContractError(f"{key} must be a list of arguments, not a shell line")
    argv = _strings(value, key)
    program = next((item for item in argv[1:] if not item.startswith("-") and "=" not in item), "") \
        if Path(argv[0]).name == "env" else argv[0]
    if Path(program).name in SHELLS:
        raise ContractError(f"{key} starts a shell ({program}); name the program and its arguments instead")
    return argv


def _inside(repo: Path, relative: str, key: str) -> str:
    if Path(relative).is_absolute():
        raise ContractError(f"{key} must be relative to the repository, not {relative}")
    resolved = (repo / relative).resolve()
    if resolved != repo and repo not in resolved.parents:
        raise ContractError(f"{key} {relative} leaves the repository")
    return relative


def _command(item: Any, index: int, repo: Path) -> Command:
    key = f"verify[{index}]"
    if not isinstance(item, dict) or set(item) - {"name", "cwd", "argv"}:
        raise ContractError(f"{key} must be a mapping of name, cwd and argv")
    cwd = _inside(repo, str(item.get("cwd") or "."), f"{key}.cwd")
    return Command(_text(item.get("name"), f"{key}.name"), cwd, _argv(item.get("argv"), f"{key}.argv"))


def _git_ok(repo: Path, *args: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False).returncode == 0


def _pr(value: Any, run_dir: Path) -> PullRequest:
    if not isinstance(value, dict) or set(value) - set(PR_KEYS):
        raise ContractError(f"pr must be a mapping of {', '.join(PR_KEYS)}")
    body = Path(_text(value.get("body_file"), "pr.body_file")).expanduser()
    body = body if body.is_absolute() else run_dir / body
    if not body.is_file():
        raise ContractError(f"pr.body_file {body} does not exist; write the pull request text there")
    if not isinstance(value.get("draft", False), bool):
        raise ContractError("pr.draft must be true or false")
    return PullRequest(_text(value.get("title"), "pr.title"), body, bool(value.get("draft", False)))


def _media(value: Any, run_dir: Path) -> tuple[Path, ...]:
    """The ticket's screenshots, videos and designs the chat saved into the run folder."""
    if value is None or value == []:
        return ()
    run_dir = run_dir.resolve()
    paths = []
    for item in _strings(value, "media"):
        path = Path(item).expanduser()
        path = (path if path.is_absolute() else run_dir / path).resolve()
        if run_dir not in path.parents:
            raise ContractError(f"media {item} is outside the run folder; save it under {run_dir}")
        if not path.is_file():
            raise ContractError(f"media {item} does not exist")
        paths.append(path)
    return tuple(paths)


def parse(data: Any, repo: Path, run_dir: Path) -> Contract:
    if not isinstance(data, dict):
        raise ContractError("the contract must be a mapping")
    unknown = sorted(set(data) - set(KEYS))
    missing = [key for key in REQUIRED if key not in data]
    if unknown or missing:
        raise ContractError("; ".join(filter(None, [unknown and f"unknown keys: {', '.join(unknown)}",
                                                    missing and f"missing keys: {', '.join(missing)}"])))
    repo = repo.resolve()
    owned = tuple(_inside(repo, path, "owned_paths") for path in _strings(data["owned_paths"], "owned_paths"))
    if not isinstance(data["verify"], list) or not data["verify"]:
        raise ContractError("verify must list at least one command")
    verify = tuple(_command(item, index, repo) for index, item in enumerate(data["verify"]))
    branch, base = _text(data["branch"], "branch"), _text(data["base"], "base")
    if not _git_ok(repo, "check-ref-format", "--branch", branch):
        raise ContractError(f"branch {branch} is not a valid branch name")
    if not _git_ok(repo, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"):
        raise ContractError(f"base {base} does not resolve to a commit in {repo}")
    if not isinstance(data["visible_change"], bool):
        raise ContractError("visible_change must be true or false")
    wait = data.get("wait")
    setup = data.get("setup")
    return Contract(
        criteria=_strings(data["criteria"], "criteria") if "criteria" in data else (), owned_paths=owned, verify=verify,
        commit_message=_text(data["commit_message"], "commit_message"), branch=branch, base=base,
        pr=_pr(data["pr"], run_dir), wait=None if wait is None else _argv(wait, "wait"),
        visible_change=data["visible_change"], media=_media(data.get("media"), run_dir),
        setup=None if setup is None else _argv(setup, "setup"),
        tracker=_text(data["tracker"], "tracker") if "tracker" in data else "",
    )


def load(path: Path, repo: Path) -> Contract:
    if not path.is_file():
        raise ContractError(f"{path} is not written yet")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ContractError(f"{path}: {error}") from error
    return parse(data, repo, path.parent)
