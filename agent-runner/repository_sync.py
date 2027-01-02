"""Keep the default branches of the projects' repositories, and of the machine's own list
of working repositories, fresh."""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import yaml

import agent_projects as projects

SYNC_SECONDS = 300.0
# The machine's own list, in the projects' folder: paths, or `path` with `fetch_only`.
LIST_NAME = "repositories.yaml"

_done: dict[str, float] = {}    # when each repository was last refreshed
_defaults: dict[str, str] = {}  # the default branch a refresh found
_failed: dict[str, str] = {}
_locks: dict[str, threading.Lock] = {}
_threads: dict[str, threading.Thread] = {}


class SyncError(Exception):
    """Why a repository could not be refreshed."""


def _folder(path: str | Path) -> Path:
    return Path(os.path.expanduser(path)).resolve()


def listed(root: Path) -> tuple[dict[Path, bool], list[str]]:
    """The machine's list, each repository with whether it is only fetched, and what of
    the list cannot be read."""
    path = root / LIST_NAME
    try:
        entries = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    except FileNotFoundError:
        return {}, []
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        return {}, [f"{path} cannot be read: {' '.join(str(error).split())}"]
    if not isinstance(entries, list):
        return {}, [f"{path} is not a list of repositories"]
    found: dict[Path, bool] = {}
    problems = []
    for entry in entries:
        value = {"path": entry} if isinstance(entry, str) else entry
        if (not isinstance(value, dict) or set(value) - {"path", "fetch_only"} or not isinstance(value.get("path"), str)
                or not value["path"].strip() or not isinstance(value.get("fetch_only", False), bool)):
            problems.append(f"{path}: {entry!r} is neither a path nor `path` with `fetch_only`")
            continue
        found[_folder(value["path"])] = value.get("fetch_only", False)
    return found, problems


def _git(repo: Path, *arguments: str, timeout: float = 10) -> str:
    # Files, not pipes: what git started would keep a pipe open after git is stopped for its time limit.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        try:
            code = subprocess.run(["git", "-C", str(repo), *arguments], stdin=subprocess.DEVNULL, stdout=output,
                                  stderr=errors, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            raise SyncError(f"git {arguments[0]} gave no answer in {timeout:g} seconds") from None
        output.seek(0)
        errors.seek(0)
        if code != 0:
            said = errors.read().decode(errors="replace").strip().splitlines()
            raise SyncError(f"git {arguments[0]} failed" + (f": {said[-1]}" if said else ""))
        return output.read().decode(errors="replace").strip()


def _succeeds(repo: Path, *arguments: str) -> bool:
    try:
        _git(repo, *arguments)
    except SyncError:
        return False
    return True


def _default_branch(repo: Path) -> str:
    try:
        return _git(repo, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD").removeprefix("refs/remotes/origin/")
    except SyncError:
        # Only `git clone` records it, so the remote is asked.
        answer = _git(repo, "ls-remote", "--symref", "origin", "HEAD", timeout=25)
        found = re.search(r"^ref: refs/heads/(\S+)\s+HEAD$", answer, re.MULTILINE)
        if not found:
            raise SyncError("origin does not say which branch is its default") from None
        return found[1]


def _update(repo: Path, branch: str, fetch_only: bool) -> None:
    """Fetch the default branch, then move forward only what holds nobody's work."""
    remote = f"refs/remotes/origin/{branch}"
    _git(repo, "fetch", "-q", "origin", f"+refs/heads/{branch}:{remote}", timeout=25)
    if fetch_only:
        return
    try:
        current = _git(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    except SyncError:
        current = ""  # a detached head
    if current != branch:
        # The local default branch may have commits of its own, or another worktree may hold it.
        _succeeds(repo, "fetch", "-q", ".", f"{remote}:refs/heads/{branch}")
    elif not _git(repo, "status", "--porcelain", "--untracked-files=no"):
        _git(repo, "merge", "-q", "--ff-only", remote, timeout=15)


def sync(repo_path: Path) -> None:
    """Refresh one repository, when it is due."""
    repo = _folder(repo_path)
    key = str(repo)
    with _locks.setdefault(key, threading.Lock()):
        if key in _done and time.monotonic() - _done[key] < SYNC_SECONDS:
            return
        repositories = listed(projects.home())[0]
        try:
            if not repo.is_dir():
                raise SyncError("the folder is not there")
            if (repo / ".git").exists() and _succeeds(repo, "remote", "get-url", "origin"):
                branch = _defaults[key] = _default_branch(repo)
                _update(repo, branch, repositories.get(repo, False))
            elif repo in repositories:
                # A project may work in a folder with no remote; a listed entry is there to be refreshed.
                raise SyncError("it is not a git repository with an `origin` remote")
            _failed.pop(key, None)
        except (SyncError, OSError) as error:
            _failed[key] = f"{repo} could not be refreshed: {error}"
        _done[key] = time.monotonic()


def known_ref(repo_path: Path) -> str | None:
    """`origin/<default>`, so that a new worktree starts from it and not from a stale local branch: the branch the
    clone records, or else the one a refresh found, when the clone has it. The caller waits neither for the network
    nor for a refresh: the refreshes beside it keep it fresh."""
    repo = _folder(repo_path)
    try:
        name = _git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    except SyncError:
        found = _defaults.get(str(repo))
        if not found:
            return None
        name = f"origin/{found}"
    return name if _succeeds(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/{name}") else None


def _targets(root: Path) -> tuple[set[Path], list[str]]:
    """The repositories of the projects and of the machine's list."""
    repositories, problems = listed(root)
    found = set(repositories)
    for name in projects._project_names(root):
        with contextlib.suppress(projects.ProjectsError, OSError):
            repository = str(projects._load_project(root, name)[1].get("repository") or "").strip()
            if repository:
                found.add(_folder(repository))
    return found, problems


def start(root: Path) -> None:
    """Refresh what is due, each repository on a thread of its own beside the caller, so
    that one that hangs holds back neither the others nor the queue of runs."""
    for repo in _targets(root)[0]:
        key = str(repo)
        done, thread = _done.get(key), _threads.get(key)
        if (done and time.monotonic() - done < SYNC_SECONDS) or (thread and thread.is_alive()):
            continue
        _threads[key] = threading.Thread(target=sync, args=(repo,))
        _threads[key].start()


def wait() -> None:
    """Wait for the refreshes that `start` began."""
    for thread in list(_threads.values()):
        thread.join()


def problems(root: Path) -> list[str]:
    """What kept the list or a repository from being refreshed, as far as it is known now."""
    found, unread = _targets(root)
    return unread + sorted(_failed[str(repo)] for repo in found if str(repo) in _failed)
