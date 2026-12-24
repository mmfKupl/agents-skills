"""The verifier jobs of one set of claims: a few groups by the area of the code, all started at once, and one verdict
with its evidence for every claim. A review and the check of a fix both ask here."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

import findings as F
import replacing
import scheme
import steps_common as common

WHAT = "The check of the findings"
PROBES_DIR = "probes"
PROBES_MAX_BYTES = 2 * 1024 * 1024
PROBES_MAX_FILES = 50
PROBES_SKIP_DIRS = frozenset({"node_modules", ".venv", "venv", "__pycache__", ".git", "dist", "build"})
_CLAIM_STEPS = {"review": "review", "approach": "approach-compare", "watch": "watch"}


@dataclass(frozen=True)
class ProbeCopy:
    copied: list[Path]
    skipped: int = 0
    bytes_copied: int = 0


def copy_probes(src: Path, dst: Path, *, max_bytes: int = PROBES_MAX_BYTES,
                max_files: int = PROBES_MAX_FILES) -> ProbeCopy:
    """Copies regular probe files (skipping symlinks and build/dependency folders) up to `max_files` and `max_bytes`,
    smallest first so scripts are not crowded out by large logs or screenshots."""
    if not src.is_dir() or src.is_symlink():
        return ProbeCopy([])
    candidates: list[tuple[int, Path, Path]] = []
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = sorted(name for name in dirnames if name not in PROBES_SKIP_DIRS and not (here / name).is_symlink())
        for name in filenames:
            path = here / name
            if path.is_symlink() or not path.is_file():
                continue
            candidates.append((path.stat().st_size, path.relative_to(src), path))
    existing = [p for p in dst.rglob("*") if p.is_file() and not p.is_symlink()] if dst.is_dir() else []
    used_bytes = sum(p.stat().st_size for p in existing)
    used_files = len(existing)
    copied: list[Path] = []
    bytes_copied = 0
    skipped = 0
    for size, rel, path in sorted(candidates, key=lambda item: (item[0], item[1].as_posix())):
        if used_files >= max_files or used_bytes + size > max_bytes:
            skipped += 1
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        used_files += 1
        used_bytes += size
        bytes_copied += size
        copied.append(target)
    return ProbeCopy(sorted(copied), skipped, bytes_copied)


def next_attempt_dir(root: Path, name: str) -> str:
    attempt, number = name, 2
    while (root / attempt).exists():
        attempt = f"{name}-{number}"
        number += 1
    return attempt


def save_attempt_probes(run: scheme.Run, probes_dir: str | None, name: str) -> None:
    """Saves one reviewer attempt's probes into its own folder; any copy error only warns."""
    state = dict(run.data.get("probes") or {})
    skipped_map = dict(state.get("skipped") or {})
    attempt = name
    try:
        root = run.dir / PROBES_DIR
        attempt = next_attempt_dir(root, name)
        if probes_dir:
            result = copy_probes(Path(probes_dir), root / attempt)
            if result.skipped:
                skipped_map[attempt] = result.skipped
    except OSError as error:
        run.warn([f"could not copy reviewer probes from {probes_dir}: {error}"])
    run.update(probes={"attempt": attempt, **({"skipped": skipped_map} if skipped_map else {})})


def stage_probes(run: scheme.Run, src_dir: Path, dst_dir: Path, *, probes_meta: dict[str, Any] | None = None,
                 max_bytes: int = PROBES_MAX_BYTES, max_files: int = PROBES_MAX_FILES) -> ProbeCopy:
    """Copies saved probes for a verifier, copying the winning attempt first so earlier attempts cannot starve it."""
    meta = probes_meta if probes_meta is not None else (run.data.get("probes") or {})
    primary = str(meta.get("attempt") or "")
    saved_skipped = {str(k): int(v) for k, v in (meta.get("skipped") or {}).items() if int(v) > 0}
    copied: list[Path] = []
    bytes_copied = 0
    skipped = 0
    rem_bytes, rem_files = max_bytes, max_files
    try:
        if src_dir.is_dir() and not src_dir.is_symlink():
            if primary and (src_dir / primary).is_dir() and not (src_dir / primary).is_symlink():
                first = copy_probes(src_dir / primary, dst_dir / primary, max_bytes=rem_bytes, max_files=rem_files)
                copied += first.copied
                bytes_copied += first.bytes_copied
                skipped += first.skipped + saved_skipped.pop(primary, 0)
                rem_bytes -= first.bytes_copied
                rem_files -= len(first.copied)
                for entry in sorted(src_dir.iterdir(), key=lambda p: p.name):
                    if entry.name == primary or entry.is_symlink():
                        continue
                    if entry.is_dir():
                        more = copy_probes(entry, dst_dir / entry.name, max_bytes=rem_bytes, max_files=rem_files)
                        copied += more.copied
                        bytes_copied += more.bytes_copied
                        skipped += more.skipped + saved_skipped.pop(entry.name, 0)
                        rem_bytes -= more.bytes_copied
                        rem_files -= len(more.copied)
                    elif entry.is_file():
                        size = entry.stat().st_size
                        if rem_files <= 0 or size > rem_bytes:
                            skipped += 1
                        else:
                            target = dst_dir / entry.name
                            target.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(entry, target)
                            copied.append(target)
                            bytes_copied += size
                            rem_bytes -= size
                            rem_files -= 1
                skipped += sum(saved_skipped.values())
            else:
                res = copy_probes(src_dir, dst_dir, max_bytes=rem_bytes, max_files=rem_files)
                copied += res.copied
                bytes_copied += res.bytes_copied
                skipped += res.skipped + sum(saved_skipped.values())
        else:
            skipped += sum(saved_skipped.values())
    except OSError as error:
        run.warn([f"could not copy probes into {dst_dir}: {error}"])
    return ProbeCopy(sorted(copied), skipped, bytes_copied)


def probes_note(probes_dir: Path, *, attempt: str = "", skipped: int = 0,
                attempts_by_folder: dict[str, str] | None = None) -> list[str]:
    files = (sorted(path for path in probes_dir.rglob("*") if path.is_file() and not path.is_symlink())
             if probes_dir.is_dir() else [])
    if not files and skipped <= 0:
        return []
    sections: list[str] = []
    if attempt:
        primary_dir = probes_dir / attempt
        has_primary = any(path.is_relative_to(primary_dir) for path in files)
        has_other = any(not path.is_relative_to(primary_dir) for path in files)
        if has_primary:
            lead = f"The claims come from reviewer attempt `{attempt}` (its probes are under {primary_dir})."
            if has_other:
                lead += f" Probes from earlier attempts are in their own folders under {probes_dir}."
        else:
            lead = f"The claims come from reviewer attempt `{attempt}` (no probes were copied for it)."
            if has_other:
                lead += f" Probes from earlier attempts are under {probes_dir}."
        if files:
            lead += " Copy a probe into your working folder to run or edit it:"
        sections.append(lead)
    elif attempts_by_folder:
        lead = (f"The reviewers saved these probes under {probes_dir} "
                "(copies for this check; copy into your working folder to run or edit).")
        named = " ".join(f"For `{folder}`, the claims come from reviewer attempt `{att}`."
                         for folder, att in attempts_by_folder.items() if att)
        sections.append(f"{lead} {named}".strip() if named else lead)
    else:
        sections.append(f"The reviewer saved these probes under {probes_dir} "
                        "(copies for this check; copy into your working folder to run or edit):")
    if files:
        sections.append("\n".join(f"- {path}" for path in files))
    if skipped > 0:
        noun = "file was" if skipped == 1 else "files were"
        sections.append(f"{skipped} {noun} left out (limit: {PROBES_MAX_FILES} files, "
                        f"{PROBES_MAX_BYTES // (1024 * 1024)} MB).")
    return ["## Probes from the review\n\n" + "\n\n".join(sections)]


def stage_run_probes(run: scheme.Run, claims: list[dict[str, Any]], inputs: Path) -> list[str]:
    """Stages review probes for one verifier of `run` and returns the prompt note."""
    meta = run.data.get("probes") or {}
    has_saved = (run.dir / PROBES_DIR).is_dir() or bool(meta.get("skipped"))
    if not (has_saved and any(claim.get("source") == "review" for claim in claims)):
        return []
    probes_dir = inputs / PROBES_DIR
    result = stage_probes(run, run.dir / PROBES_DIR, probes_dir, probes_meta=meta)
    return probes_note(probes_dir, attempt=str(meta.get("attempt") or ""), skipped=result.skipped)


def stage_fix_probes(run: scheme.Run, folders: list[str], inputs: Path) -> tuple[list[str], bool]:
    """Stages probes from each review folder named by `folders` for `develop_fix.check_again`."""
    probes_root = inputs / PROBES_DIR
    rem_bytes, rem_files = PROBES_MAX_BYTES, PROBES_MAX_FILES
    total_copied = 0
    total_skipped = 0
    attempts: dict[str, str] = {}
    for folder in folders:
        meta: dict[str, Any] = {}
        run_file = run.dir / folder / scheme.RUN_FILE
        if run_file.is_file():
            try:
                loaded = yaml.safe_load(run_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("probes"), dict):
                    meta = loaded["probes"]
            except (OSError, yaml.YAMLError):
                pass
        if meta.get("attempt"):
            attempts[folder] = str(meta["attempt"])
        result = stage_probes(run, run.dir / folder / PROBES_DIR, probes_root / folder,
                              probes_meta=meta, max_bytes=rem_bytes, max_files=rem_files)
        total_copied += len(result.copied)
        total_skipped += result.skipped
        rem_bytes -= result.bytes_copied
        rem_files -= len(result.copied)
    return probes_note(probes_root, skipped=total_skipped, attempts_by_folder=attempts), total_copied > 0


def claim_raisers(run: scheme.Run, claims: list[dict[str, Any]]) -> list[str]:
    """The vendors that raised `claims`, including tried vendors of steps whose saved claims were kept."""
    moved = run.data.get(replacing.MOVED) or {}
    tried = run.data.get(replacing.TRIED) or {}
    kept = set(run.data.get("kept_replaced_claims") or ())
    vendors: list[str] = []
    for claim in claims:
        step = _CLAIM_STEPS.get(str(claim.get("source") or ""), "review")
        vendors.append(moved.get(step) or run.vendor())
        if step in kept:
            vendors.extend(tried.get(step) or ())
    return list(dict.fromkeys(vendors))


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
            if (exhausted or (limited and not problem)) and len(group.claims) > 1:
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
