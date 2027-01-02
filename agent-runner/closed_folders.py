"""The folders a review job may not read: a review is worth having only while it leans on no other review of the
same change and on nothing its author wrote about it, and those lie next to it in the run it is a part of.
A job that writes may also get a temporary folder of its own in the place of the machine's, by the same means."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable

BWRAP = "bwrap"
RUN_FILE = "run.yaml"
PAIR = ("first", "second")
# What a copy links of another checkout: a dependency folder, whole or through DONOR_LINK, and each built library.
DONOR_LINK = ".donor"
LINKED_PACKAGES = (*(f"{folder}{end}" for folder in ("node_modules", "front/node_modules", "front/projects/*/node_modules")
                     for end in ("", f"/{DONOR_LINK}*")), "front/dist/*")


def link_entries(donor: Path, folder: Path, root: Path) -> bool:
    """Makes `folder` of links to the entries of the dependency folder `donor`, when that one links a package of its
    repository `root` itself: through a link to the whole folder such a package leads into `root`, while the same
    relative link in `folder` leads into the copy. False, with nothing made, for a donor without such a package."""
    # npm puts its links at the top, in a scope and in `.bin`.
    entries = [entry for child in donor.iterdir()
               for entry in (child.iterdir() if child.name == ".bin" or child.name.startswith("@") else (child,))]
    inside = {entry: entry.resolve().relative_to(root) for entry in entries
              if entry.is_symlink() and not os.path.isabs(os.readlink(entry)) and entry.resolve().is_relative_to(root)}
    if all("node_modules" in target.parts for target in inside.values()):
        return False
    folder.mkdir()
    (folder / DONOR_LINK).symlink_to(donor)
    for entry in entries:
        link = folder / entry.relative_to(donor)
        link.parent.mkdir(exist_ok=True)
        link.symlink_to(os.readlink(entry) if entry in inside else entry)
    # A package keeps a version that differs from the root's in a dependency folder of its own.
    copy = folder.parents[len(donor.relative_to(root).parts) - 1]
    for number, package in enumerate(inside.values()):
        nested, place = root / package / "node_modules", copy / package / "node_modules"
        if "node_modules" not in package.parts and nested.is_dir() and place.parent.is_dir() and not place.exists():
            (folder / f"{DONOR_LINK}{number}").symlink_to(nested)
            place.symlink_to(nested)
    return True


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


def hides(workspace: dict[str, Any], folder: Path) -> bool:
    """Whether a job of `workspace` does not read `folder`: it lies in a closed one and in none the job is given."""
    given = [Path(item).resolve() for item in (*workspace.get("read_dirs", []), *workspace.get("open_dirs", []))]
    return (any(Path(root) in folder.parents for root in closed(workspace))
            and not any(item in (folder, *folder.parents) for item in given))


def _kept(task: dict[str, Any], inside: list[Path]) -> list[str]:
    """What the job needs that lies inside these folders: its working folder, the folders its packet names, its
    claims, and the packages its copy links to, which may lie in another copy of the repository."""
    if not inside:
        return []
    workspace = task["workspace"]
    cwd = Path(workspace["cwd"]).resolve()
    kept = [cwd, *map(Path, (*workspace.get("read_dirs", []), *workspace.get("open_dirs", []))),
            *filter(None, [task["job"].get("claims_dir")])]
    kept += [link for pattern in LINKED_PACKAGES for link in sorted(cwd.glob(pattern)) if link.is_symlink()]
    found = (Path(folder).resolve() for folder in kept)
    return list(dict.fromkeys(str(folder) for folder in found
                              if folder.exists() and any(root in folder.parents for root in inside)))


def reopened(task: dict[str, Any]) -> list[str]:
    """What the job still reads inside its closed folders."""
    return _kept(task, [Path(folder) for folder in closed(task["workspace"])])


def mounts(task: dict[str, Any], bind: str) -> list[str]:
    """For bubblewrap: an empty folder in the place of each closed one, with what the job keeps put back into it."""
    return [*(part for folder in closed(task["workspace"]) for part in ("--tmpfs", folder)),
            *(part for folder in reopened(task) for part in (bind, folder, folder))]


def available() -> bool:
    return sys.platform == "linux" and shutil.which(BWRAP) is not None


def temporary_roots() -> list[Path]:
    """The machine's temporary folders, where every run on it keeps its files."""
    found = dict.fromkeys(Path(folder).resolve() for folder in ("/tmp", tempfile.gettempdir()) if Path(folder).is_dir())
    return [root for root in found if not any(other in root.parents for other in found)]


def kept_in_temporary(task: dict[str, Any], also: Iterable[Path] = ()) -> list[str]:
    """What stays in reach when the job gets a temporary folder of its own in the place of the machine's."""
    roots = temporary_roots()
    return list(dict.fromkeys((*_kept(task, roots), *(str(path) for path in also if any(root in path.parents for root in roots)))))


def curtain(task: dict[str, Any], *, scratch: str | None = None, also: Iterable[Path] = ()) -> list[str]:
    """What a vendor's CLI runs under when its own sandbox cannot do this: the machine as it is, without the closed
    folders, and with `scratch`, when given, in the place of the machine's temporary folders; `also` names what the
    CLI needs there besides what the job does. Only Linux has it; elsewhere, or without bubblewrap, nothing but the
    role keeps a job out of its closed folders."""
    command = [part for root in temporary_roots() for part in ("--bind", scratch, str(root))] if scratch else []
    command += mounts(task, "--bind")
    if scratch:
        command += [part for path in kept_in_temporary(task, also) for part in ("--bind", path, path)]
        # A TMPDIR of the caller may lie in the folder that is no longer there.
        command += ["--setenv", "TMPDIR", str(temporary_roots()[0])]
    if not command or not available():
        return []
    return [BWRAP, "--die-with-parent", "--dev-bind", "/", "/", *command,
            "--chdir", str(Path(task["workspace"]["cwd"]).resolve()), "--"]
