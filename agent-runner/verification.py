"""The verifier jobs of one set of claims: a few groups by the area of the code, all started at once, and one verdict
with its evidence for every claim. A review and the check of a fix both ask here."""

from __future__ import annotations

import contextlib
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

import yaml

import findings as F
import replacing
import scheme
import steps_common as common
from linear_api import TICKET_TEXT_FILE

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
    skipped_dirs: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


def _copy_one(path: Path, target: Path, errors: list[str]) -> bool:
    existed = target.exists()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    except OSError as error:
        if not existed:
            with contextlib.suppress(OSError):
                target.unlink()
        errors.append(f"{path}: {error}")
        return False
    return True


def _collect_probe_files(src: Path) -> tuple[list[tuple[int, Path, Path]], tuple[str, ...], int, list[str]]:
    candidates: list[tuple[int, Path, Path]] = []
    skipped_dirs: set[str] = set()
    skipped = 0
    errors: list[str] = []
    if not src.is_dir() or src.is_symlink():
        return candidates, (), 0, errors
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False, onerror=lambda err: errors.append(str(err))):
        here = Path(dirpath)
        kept: list[str] = []
        for name in sorted(dirnames):
            if (here / name).is_symlink():
                continue
            if name in PROBES_SKIP_DIRS:
                skipped_dirs.add(name)
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            path = here / name
            if path.is_symlink():
                continue
            try:
                if not path.is_file():
                    continue
                size = path.stat().st_size
            except OSError as error:
                skipped += 1
                errors.append(f"{path}: {error}")
                continue
            candidates.append((size, path.relative_to(src), path))
    candidates.sort(key=lambda item: (item[0], item[1].as_posix()))
    return candidates, tuple(sorted(skipped_dirs)), skipped, errors


def _listed_probe_files(probes_dir: Path) -> list[Path]:
    return (sorted(path for path in probes_dir.rglob("*") if path.is_file() and not path.is_symlink())
            if probes_dir.is_dir() else [])


def copy_probes(src: Path, dst: Path, *, max_bytes: int = PROBES_MAX_BYTES,
                max_files: int = PROBES_MAX_FILES) -> ProbeCopy:
    """Copies regular probe files (skipping symlinks and build/dependency folders) up to `max_files` and `max_bytes`,
    smallest first so scripts are not crowded out by large logs or screenshots."""
    if not src.is_dir() or src.is_symlink():
        return ProbeCopy([])
    candidates, skipped_dirs, skipped, errors = _collect_probe_files(src)
    existing = _listed_probe_files(dst)
    used_bytes = sum(p.stat().st_size for p in existing)
    used_files = len(existing)
    copied: list[Path] = []
    bytes_copied = 0
    for size, rel, path in candidates:
        if used_files >= max_files or used_bytes + size > max_bytes:
            skipped += 1
            continue
        target = dst / rel
        if not _copy_one(path, target, errors):
            skipped += 1
            continue
        used_files += 1
        used_bytes += size
        bytes_copied += size
        copied.append(target)
    return ProbeCopy(sorted(copied), skipped, bytes_copied, skipped_dirs, tuple(errors))


def next_attempt_dir(root: Path, name: str) -> str:
    attempt, number = name, 2
    while (root / attempt).exists():
        attempt = f"{name}-{number}"
        number += 1
    return attempt


def save_attempt_probes(run: scheme.Run, probes_dir: str | None, name: str) -> str:
    """Saves one reviewer attempt's probes into its own folder; any copy error only warns."""
    state = dict(run.data.get("probes") or {})
    skipped_map = dict(state.get("skipped") or {})
    skipped_dirs_map = dict(state.get("skipped_dirs") or {})
    attempt = name
    try:
        root = run.dir / PROBES_DIR
        attempt = next_attempt_dir(root, name)
        skipped_map.pop(attempt, None)
        skipped_dirs_map.pop(attempt, None)
        if probes_dir:
            result = copy_probes(Path(probes_dir), root / attempt)
            if result.skipped:
                skipped_map[attempt] = result.skipped
            if result.skipped_dirs:
                skipped_dirs_map[attempt] = list(result.skipped_dirs)
            if result.errors:
                run.warn([f"could not copy reviewer probes from {probes_dir}: {err}" for err in result.errors])
    except OSError as error:
        run.warn([f"could not copy reviewer probes from {probes_dir}: {error}"])
    run.update(probes={
        "attempt": attempt,
        **({"skipped": skipped_map} if skipped_map else {}),
        **({"skipped_dirs": skipped_dirs_map} if skipped_dirs_map else {}),
    })
    return attempt


def set_claim_attempts(run: scheme.Run, attempts: list[str]) -> None:
    """Records which reviewer attempt folders contributed the final claims."""
    if not attempts:
        return
    state = dict(run.data.get("probes") or {})
    unique = list(dict.fromkeys(attempts))
    root = run.dir / PROBES_DIR
    keep = set(unique) | ({p.name for p in root.iterdir() if p.is_dir() and not p.is_symlink()} if root.is_dir() else set())
    for key in ("skipped", "skipped_dirs"):
        raw = state.get(key)
        if isinstance(raw, dict):
            pruned = {k: v for k, v in raw.items() if str(k) in keep}
            if pruned:
                state[key] = pruned
            else:
                state.pop(key, None)
    state["attempts"] = unique
    state["attempt"] = unique[0] if len(unique) == 1 else unique[-1]
    run.update(probes=state)


def _contributing_attempts(meta: dict[str, Any]) -> list[str]:
    attempts = [str(item) for item in (meta.get("attempts") or ()) if item]
    if attempts:
        return list(dict.fromkeys(attempts))
    primary = str(meta.get("attempt") or "")
    return [primary] if primary else []


def _read_probes_meta(run_dir: Path) -> dict[str, Any]:
    run_file = run_dir / scheme.RUN_FILE
    if not run_file.is_file():
        return {}
    try:
        loaded = yaml.safe_load(run_file.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("probes"), dict):
            return loaded["probes"]
    except (OSError, yaml.YAMLError):
        pass
    return {}


def has_saved_probes(run_dir: Path, meta: dict[str, Any] | None = None) -> bool:
    info = _read_probes_meta(run_dir) if meta is None else meta
    return (run_dir / PROBES_DIR).is_dir() or bool(info.get("skipped")) or bool(info.get("skipped_dirs"))


def stage_probes(run: scheme.Run, src_dir: Path, dst_dir: Path, *, probes_meta: dict[str, Any] | None = None,
                 max_bytes: int = PROBES_MAX_BYTES, max_files: int = PROBES_MAX_FILES) -> ProbeCopy:
    """Copies saved probes for a verifier, giving contributing attempts fair shares before earlier attempts."""
    meta = probes_meta if probes_meta is not None else (run.data.get("probes") or {})
    contributing = _contributing_attempts(meta)
    saved_skipped = {str(k): int(v) for k, v in (meta.get("skipped") or {}).items() if int(v) > 0}
    saved_skipped_dirs = {
        str(k): [str(d) for d in v if d]
        for k, v in (meta.get("skipped_dirs") or {}).items()
        if isinstance(v, list)
    }
    copied: list[Path] = []
    bytes_copied = 0
    skipped = 0
    skipped_dirs: set[str] = set()
    errors: list[str] = []
    rem_bytes, rem_files = max_bytes, max_files
    try:
        if src_dir.is_dir() and not src_dir.is_symlink():
            contrib_dirs = [att for att in contributing if (src_dir / att).is_dir() and not (src_dir / att).is_symlink()]
            if contrib_dirs:
                per_attempt: list[tuple[str, list[tuple[int, Path, Path]]]] = []
                for att in contrib_dirs:
                    cands, sdirs, stat_skipped, errs = _collect_probe_files(src_dir / att)
                    skipped_dirs.update(sdirs)
                    skipped_dirs.update(saved_skipped_dirs.pop(att, ()))
                    skipped += stat_skipped + saved_skipped.pop(att, 0)
                    errors.extend(errs)
                    per_attempt.append((att, cands))
                count = len(per_attempt)
                leftover: list[tuple[str, list[tuple[int, Path, Path]]]] = []
                for idx, (att, cands) in enumerate(per_attempt):
                    file_share = max_files // count + (1 if idx < max_files % count else 0)
                    byte_share = max_bytes // count + (1 if idx < max_bytes % count else 0)
                    att_files = 0
                    att_bytes = 0
                    deferred: list[tuple[int, Path, Path]] = []
                    for size, rel, path in cands:
                        if att_files >= file_share or att_bytes + size > byte_share:
                            deferred.append((size, rel, path))
                            continue
                        target = dst_dir / att / rel
                        if not _copy_one(path, target, errors):
                            skipped += 1
                            continue
                        att_files += 1
                        att_bytes += size
                        rem_files -= 1
                        rem_bytes -= size
                        bytes_copied += size
                        copied.append(target)
                    if deferred:
                        leftover.append((att, deferred))
                queues = [(att, list(deferred)) for att, deferred in leftover]
                while queues and rem_files > 0:
                    next_queues: list[tuple[str, list[tuple[int, Path, Path]]]] = []
                    progressed = False
                    for att, queue in queues:
                        while queue:
                            size, rel, path = queue.pop(0)
                            if rem_files <= 0 or size > rem_bytes:
                                skipped += 1
                                continue
                            target = dst_dir / att / rel
                            if _copy_one(path, target, errors):
                                copied.append(target)
                                bytes_copied += size
                                rem_files -= 1
                                rem_bytes -= size
                                progressed = True
                                break
                            skipped += 1
                        if queue:
                            next_queues.append((att, queue))
                    queues = next_queues
                    if not progressed:
                        break
                for _att, queue in queues:
                    skipped += len(queue)
                for entry in sorted(src_dir.iterdir(), key=lambda p: p.name):
                    if entry.name in contrib_dirs or entry.is_symlink():
                        continue
                    if entry.is_dir():
                        if entry.name in PROBES_SKIP_DIRS:
                            skipped_dirs.add(entry.name)
                            continue
                        more = copy_probes(entry, dst_dir / entry.name, max_bytes=rem_bytes, max_files=rem_files)
                        copied += more.copied
                        bytes_copied += more.bytes_copied
                        skipped += more.skipped + saved_skipped.pop(entry.name, 0)
                        skipped_dirs.update(more.skipped_dirs)
                        skipped_dirs.update(saved_skipped_dirs.pop(entry.name, ()))
                        errors.extend(more.errors)
                        rem_bytes -= more.bytes_copied
                        rem_files -= len(more.copied)
                    elif entry.is_file():
                        try:
                            size = entry.stat().st_size
                        except OSError as error:
                            skipped += 1
                            errors.append(f"{entry}: {error}")
                            continue
                        if rem_files <= 0 or size > rem_bytes:
                            skipped += 1
                        elif _copy_one(entry, dst_dir / entry.name, errors):
                            copied.append(dst_dir / entry.name)
                            bytes_copied += size
                            rem_bytes -= size
                            rem_files -= 1
                        else:
                            skipped += 1
            else:
                res = copy_probes(src_dir, dst_dir, max_bytes=rem_bytes, max_files=rem_files)
                copied += res.copied
                bytes_copied += res.bytes_copied
                skipped += res.skipped
                skipped_dirs.update(res.skipped_dirs)
                errors.extend(res.errors)
        if contributing:
            kept_keys = set(contributing)
            if src_dir.is_dir() and not src_dir.is_symlink():
                kept_keys |= {p.name for p in src_dir.iterdir() if p.is_dir() and not p.is_symlink()}
            skipped += sum(v for k, v in saved_skipped.items() if k in kept_keys)
            for k, names in saved_skipped_dirs.items():
                if k in kept_keys:
                    skipped_dirs.update(names)
        else:
            skipped += sum(saved_skipped.values())
            for names in saved_skipped_dirs.values():
                skipped_dirs.update(names)
    except OSError as error:
        errors.append(str(error))
    if errors:
        run.warn([f"could not copy probes into {dst_dir}: {err}" for err in errors])
    return ProbeCopy(sorted(copied), skipped, bytes_copied, tuple(sorted(skipped_dirs)), tuple(errors))


def probes_note(probes_dir: Path, *, attempt: str = "", attempts: Sequence[str] = (), skipped: int = 0,
                skipped_dirs: Sequence[str] = (),
                attempts_by_folder: dict[str, list[str] | str] | None = None) -> list[str]:
    files = _listed_probe_files(probes_dir)
    clean_skipped_dirs = sorted(set(str(name) for name in skipped_dirs if name))
    if not files and skipped <= 0 and not clean_skipped_dirs:
        return []
    listed_attempts = list(dict.fromkeys(str(item) for item in attempts if item))
    if not listed_attempts and attempt:
        listed_attempts = [attempt]
    sections: list[str] = []
    grouped_files = False
    if len(listed_attempts) > 1:
        names = ", ".join(f"`{att}`" for att in listed_attempts)
        lead = f"The claims may come from any of these reviewer attempts: {names}."
        if files:
            lead += " Copy a probe into your working folder to run or edit it:"
        sections.append(lead)
        if files:
            grouped_files = True
            assigned: set[Path] = set()
            for att in listed_attempts:
                att_dir = probes_dir / att
                att_files = [path for path in files if path.is_relative_to(att_dir)]
                assigned.update(att_files)
                if att_files:
                    sections.append(f"### `{att}` ({att_dir})\n" + "\n".join(f"- {path}" for path in att_files))
                else:
                    sections.append(f"### `{att}`\n- no probes were copied for this attempt")
            other_files = [path for path in files if path not in assigned]
            if other_files:
                sections.append(f"### Other attempts ({probes_dir})\n" + "\n".join(f"- {path}" for path in other_files))
    elif len(listed_attempts) == 1:
        only = listed_attempts[0]
        primary_dir = probes_dir / only
        has_primary = any(path.is_relative_to(primary_dir) for path in files)
        has_other = any(not path.is_relative_to(primary_dir) for path in files)
        if has_primary:
            lead = f"The claims come from reviewer attempt `{only}` (its probes are under {primary_dir})."
            if has_other:
                lead += f" Probes from earlier attempts are in their own folders under {probes_dir}."
        else:
            lead = f"The claims come from reviewer attempt `{only}` (no probes were copied for it)."
            if has_other:
                lead += f" Probes from earlier attempts are under {probes_dir}."
        if files:
            lead += " Copy a probe into your working folder to run or edit it:"
        sections.append(lead)
    elif attempts_by_folder:
        lead = (f"The reviewers saved these probes under {probes_dir} "
                "(copies for this check; copy into your working folder to run or edit)."
                if files else "The reviewers saved probes, but none were copied for this check.")
        notes: list[str] = []
        for folder, raw in attempts_by_folder.items():
            atts = [raw] if isinstance(raw, str) else [str(item) for item in raw if item]
            if len(atts) > 1:
                names = ", ".join(f"`{att}`" for att in atts)
                notes.append(f"For `{folder}`, the claims may come from any of reviewer attempts {names}.")
            elif len(atts) == 1:
                notes.append(f"For `{folder}`, the claims come from reviewer attempt `{atts[0]}`.")
        named = " ".join(notes)
        sections.append(f"{lead} {named}".strip() if named else lead)
    else:
        sections.append(
            f"The reviewer saved these probes under {probes_dir} "
            "(copies for this check; copy into your working folder to run or edit):"
            if files else "No probes were copied for this check."
        )
    if files and not grouped_files:
        sections.append("\n".join(f"- {path}" for path in files))
    if skipped > 0:
        noun = "file was" if skipped == 1 else "files were"
        sections.append(f"{skipped} {noun} left out (limit: {PROBES_MAX_FILES} files, "
                        f"{PROBES_MAX_BYTES // (1024 * 1024)} MB).")
    if clean_skipped_dirs:
        noun = "Folder" if len(clean_skipped_dirs) == 1 else "Folders"
        names = ", ".join(f"`{name}`" for name in clean_skipped_dirs)
        sections.append(f"{noun} skipped by name: {names}.")
    return ["## Probes from the review\n\n" + "\n\n".join(sections)]


def stage_run_probes(run: scheme.Run, claims: list[dict[str, Any]], inputs: Path) -> list[str]:
    """Stages review probes for one verifier of `run` and returns the prompt note."""
    meta = run.data.get("probes") or {}
    if not (has_saved_probes(run.dir, meta) and any(claim.get("source") == "review" for claim in claims)):
        return []
    probes_dir = inputs / PROBES_DIR
    result = stage_probes(run, run.dir / PROBES_DIR, probes_dir, probes_meta=meta)
    return probes_note(probes_dir, attempts=_contributing_attempts(meta),
                       skipped=result.skipped, skipped_dirs=result.skipped_dirs)


def stage_fix_probes(run: scheme.Run, folders: list[str], inputs: Path) -> tuple[list[str], bool]:
    """Stages probes from each review folder named by `folders` for `develop_fix.check_again`."""
    probes_root = inputs / PROBES_DIR
    rem_bytes, rem_files = PROBES_MAX_BYTES, PROBES_MAX_FILES
    total_skipped = 0
    skipped_dirs: set[str] = set()
    attempts: dict[str, list[str]] = {}
    for folder in folders:
        meta = _read_probes_meta(run.dir / folder)
        result = stage_probes(run, run.dir / folder / PROBES_DIR, probes_root / folder,
                              probes_meta=meta, max_bytes=rem_bytes, max_files=rem_files)
        contributing = _contributing_attempts(meta)
        if contributing and (result.copied or result.skipped or result.skipped_dirs):
            attempts[folder] = contributing
        total_skipped += result.skipped
        skipped_dirs.update(result.skipped_dirs)
        rem_bytes -= result.bytes_copied
        rem_files -= len(result.copied)
    return (probes_note(probes_root, skipped=total_skipped, skipped_dirs=sorted(skipped_dirs),
                        attempts_by_folder=attempts),
            bool(_listed_probe_files(probes_root)))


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
        ticket = run.option("ticket") or run.data.get("ticket")
        if ticket and any(group.job.vendor == "codex" for group in groups) and not (run.dir / TICKET_TEXT_FILE).is_file():
            run.warn([f"the text of {ticket} was not there when a job on Codex needed it: it checked without the ticket"])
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
