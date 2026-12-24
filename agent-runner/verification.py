"""The verifier jobs of one set of claims: a few groups by the area of the code, all started at once, and one verdict
with its evidence for every claim. A review and the check of a fix both ask here."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import findings as F
import replacing
import scheme
import steps_common as common

WHAT = "The check of the findings"
PROBES_DIR = "probes"
PROBES_MAX_BYTES = 2 * 1024 * 1024


def copy_probes(src: Path, dst: Path, *, max_bytes: int = PROBES_MAX_BYTES, on_collision: str = "") -> list[Path]:
    """Copies regular probe files (skipping symlinks) up to `max_bytes`, smallest first so scripts are not
    crowded out by large logs or screenshots."""
    if not src.is_dir() or src.is_symlink():
        return []
    candidates: list[tuple[int, Path, Path]] = []
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = sorted(name for name in dirnames if not (here / name).is_symlink())
        for name in filenames:
            path = here / name
            if path.is_symlink() or not path.is_file():
                continue
            candidates.append((path.stat().st_size, path.relative_to(src), path))
    used = sum(p.stat().st_size for p in dst.rglob("*") if p.is_file() and not p.is_symlink()) if dst.is_dir() else 0
    copied: list[Path] = []
    for size, rel, path in sorted(candidates, key=lambda item: (item[0], item[1].as_posix())):
        if used + size > max_bytes:
            continue
        target = dst / rel
        if on_collision and target.exists():
            target = dst / on_collision / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        used += size
        copied.append(target)
    return sorted(copied)


def probes_note(probes_dir: Path) -> list[str]:
    if not probes_dir.is_dir():
        return []
    files = sorted(path for path in probes_dir.rglob("*") if path.is_file() and not path.is_symlink())
    if not files:
        return []
    return ["## Probes from the review\n\nThe reviewer saved these probes under "
            f"{probes_dir} (copies for this check; copy into your working folder to run or edit):\n\n"
            + "\n".join(f"- {path}" for path in files)]


@dataclass
class Asked:
    """`verdicts` by claim id, the records of the jobs, and what `stopped` the jobs of the claims that have none."""
    verdicts: dict[str, dict[str, Any]] = field(default_factory=dict)
    jobs: list[dict[str, Any]] = field(default_factory=list)
    stopped: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Group:
    claims: list[dict[str, Any]]
    job: common.Job
    # The vendors that gave no usable answer about these claims.
    tried: tuple[str, ...] = ()
    label: str = ""


def _names(jobs_dir: Path, prefix: str, groups: list[_Group]) -> list[str]:
    names: list[str] = []
    for group in groups:
        number, start = 1, f"{prefix}-{group.label}" if group.label else prefix
        while (jobs_dir / f"{start}-{number}.md").exists() or f"{start}-{number}" in names:
            number += 1
        names.append(f"{start}-{number}")
    return names


def ask(run: scheme.Run, job: common.Job, jobs_dir: Path, prefix: str, claims: list[dict[str, Any]],
        call: Callable[[str, list[dict[str, Any]]], dict[str, Any]], *, own: str | None = None) -> Asked:
    """`call` gives what one job gets: its `prompt` and the other arguments of `dispatch`.

    Only a verifier's own answer is a verdict. The claims of a job that failed, or whose answer cannot be used, go to
    another vendor, the latter one by one where the jobs suffice; where no other vendor is left, an answer that could
    not be used is asked for once more. What still has no verdict is in `stopped`."""
    asked = Asked()
    groups = [_Group(group, job) for group in F.verifier_groups(claims)] if claims else []
    while groups:
        names = _names(jobs_dir, prefix, groups)
        # The inputs of every job are made before the first one starts.
        calls = [(name, group, call(name, group.claims)) for name, group in zip(names, groups)]
        summaries = common.dispatch_many([
            lambda name=name, group=group, given=dict(given): common.dispatch(
                jobs_dir, group.job, name, given.pop("prompt"), ephemeral_copy=True,
                output_schema=F.verdicts_schema(group.claims), **given)
            for name, group, given in calls])
        scheme._check_stopping()
        run.warn(common.warnings_of(summaries))
        asked.jobs += [common.job_record(summary) for summary in summaries]
        following: list[_Group] = []
        moves: dict[tuple[str, ...], common.Job | None] = {}

        def another(group: _Group, tried: tuple[str, ...], why: str) -> common.Job | None:
            if tried not in moves:
                moves[tried] = replacing.next_job(run, group.job, tried, why, WHAT, own=own)
            return moves[tried]

        unused: dict[tuple[str, ...], tuple[_Group, list[dict[str, Any]], list[str]]] = {}
        for group, summary in zip(groups, summaries):
            problem = common.job_problem(summary)
            exhausted = summary.get("execution_status") == "context_exhausted"
            limited = bool(summary.get("stopped_at_limit"))
            if (exhausted or limited) and len(group.claims) > 1:
                # The claims of a group that filled the context may well fit one by one.
                following += [_Group(part, group.job, group.tried, "again") for part in F.verifier_groups(group.claims, size=1)]
            elif problem and common.stops_run(summary) and not exhausted:
                asked.stopped.append(problem)
            elif problem:
                tried = (*group.tried, group.job.vendor)
                other = another(group, tried, problem)
                if other:
                    following.append(_Group(group.claims, other, tried, other.vendor))
                else:
                    asked.stopped.append(f"no vendor is left to check {', '.join(claim['id'] for claim in group.claims)}: {problem}")
            else:
                good, bad = F.read_verdicts(group.claims, summary["output"])
                if limited and good:
                    run.mark(f"Partial verification: {summary.get('job')} stopped at its context limit "
                             f"while checking {group.claims[0]['id']}.")
                asked.verdicts.update(good)
                if bad:
                    _group, left, why = unused.setdefault((*group.tried, group.job.vendor), (group, [], []))
                    left += [claim for claim in group.claims if claim["id"] in bad]
                    why += [f"{claim_id}: {text}" for claim_id, text in bad.items()]
        for tried, (group, left, reasons) in unused.items():
            why = "the answer could not be used: " + "; ".join(reasons)
            other = another(group, tried, why)
            if other is None and group.job.vendor not in group.tried:
                other = group.job
            if other is None:
                asked.stopped.append(f"no vendor is left to check {', '.join(claim['id'] for claim in left)}: {why}")
                continue
            label = other.vendor if other is not group.job else "again" if not group.tried else f"{other.vendor}-again"
            following += [_Group(part, other, tried, label) for part in F.verifier_groups(left, size=1)]
        groups = following
    return asked
