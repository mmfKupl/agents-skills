"""The folders a review job may not read: a review is worth having only while it leans on no other review of the
same change and on nothing its author wrote about it, and those lie next to it in the run it is a part of."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

BWRAP = "bwrap"
RUN_FILE = "run.yaml"
PAIR = ("first", "second")
LINKED_PACKAGES = ("node_modules", "front/node_modules", "front/projects/*/node_modules")


def around(run_dir: Path) -> list[str]:
    """The outermost run folder, or folder of a pair, that holds this run. The whole folder is closed, not the
    reviews in it: they start together, so another one may not exist yet when a job starts."""
    outermost = folder = run_dir.resolve()
    while folder != folder.parent:
        folder = folder.parent
        if (folder / RUN_FILE).is_file() or all((folder / name / RUN_FILE).is_file() for name in PAIR):
            outermost = folder
    return [str(outermost)] if outermost != run_dir.resolve() else []


def closed(workspace: dict[str, Any]) -> list[str]:
    return [str(Path(folder).resolve()) for folder in workspace.get("closed_dirs", [])]


def reopened(task: dict[str, Any]) -> list[str]:
    """What the job still reads inside its closed folders: its working folder, the folders its packet names, its
    claims, and the packages its copy links to, which may lie in another copy of the repository."""
    workspace = task["workspace"]
    inside = [Path(folder) for folder in closed(workspace)]
    if not inside:
        return []
    cwd = Path(workspace["cwd"]).resolve()
    kept = [cwd, *map(Path, (*workspace.get("read_dirs", []), *workspace.get("open_dirs", []))),
            *filter(None, [task["job"].get("claims_dir")])]
    kept += [link for pattern in LINKED_PACKAGES for link in sorted(cwd.glob(pattern)) if link.is_symlink()]
    found = (Path(folder).resolve() for folder in kept)
    return list(dict.fromkeys(str(folder) for folder in found
                              if folder.is_dir() and any(root in folder.parents for root in inside)))


def mounts(task: dict[str, Any], bind: str) -> list[str]:
    """For bubblewrap: an empty folder in the place of each closed one, with what the job keeps put back into it."""
    return [*(part for folder in closed(task["workspace"]) for part in ("--tmpfs", folder)),
            *(part for folder in reopened(task) for part in (bind, folder, folder))]


def curtain(task: dict[str, Any]) -> list[str]:
    """What a vendor's CLI runs under when its own sandbox cannot close a folder: the machine as it is, without the
    closed folders. Only Linux has it; elsewhere, or without bubblewrap, nothing but the role keeps such a job out."""
    if not closed(task["workspace"]) or sys.platform != "linux" or not shutil.which(BWRAP):
        return []
    return [BWRAP, "--die-with-parent", "--dev-bind", "/", "/", *mounts(task, "--bind"),
            "--chdir", str(Path(task["workspace"]["cwd"]).resolve()), "--"]
