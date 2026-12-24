"""A judging job whose vendor did not carry it out, such as one that hit its usage limit in the middle of a run, goes to
another vendor. What nobody could judge is never written down as judged."""

from __future__ import annotations

import contextlib
import fcntl
import os
from dataclasses import replace
from typing import Any, Callable, Iterator, Sequence

import agent_models
import agent_vendors
import scheme
import steps_common as common

# In run.yaml: the vendor each moved job went to, and all vendors tried for it, by its first name.
MOVED = "moved_jobs"
TRIED = "tried_jobs"


@contextlib.contextmanager
def choosing(run: scheme.Run) -> Iterator[None]:
    """Runs that review one change side by side choose their vendors one after the other, in one process or in several,
    so that each sees where the others went. Their folders share a parent."""
    folder = os.open(run.dir.parent, os.O_RDONLY)
    try:
        fcntl.flock(folder, fcntl.LOCK_EX)
        yield
    finally:
        os.close(folder)


def next_job(run: scheme.Run, job: common.Job, tried: Sequence[str], why: str, what: str,
             beside: Sequence[str] = (), *, own: str | None = None) -> common.Job | None:
    """`job` on the next vendor that can take it: another one than the author's and not under its reserve, then the
    author's own. `beside` are the vendors that judge the same change next to this job and get no second one while
    another is free; on the author's own the model is then a lower one. The report marks the move."""
    own = own or run.option("main_vendor") or getattr(run.module, "own_vendor", scheme.Run.vendor)(run)
    seat = run.review_seats(1, own=own, tier=job.tier[0], effort=job.tier[1],
                            used=[*tried, *beside])[0]
    if not seat.vendor or seat.vendor in tried:
        return None
    model, effort = common.model_for(seat.vendor, *job.tier, run.data.get("ceiling"))
    if seat.lower or (run.data.get("lower_models") and seat.vendor == run.vendor()):
        model, effort = common.lower_job_model(model, job.tier[1])
    run.mark(f"{what} ran on {agent_vendors.label(seat.vendor)}{' with a lower model' if seat.lower else ''}, because "
             f"{agent_vendors.label(tried[-1])} did not finish it: {why}.")
    return replace(job, vendor=seat.vendor, model=model, effort=effort)


def not_carried_out(summary: dict[str, Any]) -> str | None:
    """Why the vendor gave no answer at all; a job that stopped for a reason of its own is another matter."""
    return None if common.stops_run(summary) else common.job_problem(summary)


def dispatch(run: scheme.Run, job: common.Job, name: str, what: str, send: Callable[[common.Job, str], dict[str, Any]],
             beside: Callable[[], Sequence[str]] = tuple) -> dict[str, Any]:
    """The answer of the first vendor that gives one, else that of the last one tried. `send` starts one job; `beside`
    is asked at each move, and the run writes down where the job went, for the run beside it."""
    if name in (run.data.get(MOVED) or {}) or name in (run.data.get(TRIED) or {}):
        with choosing(run):
            updates: dict[str, Any] = {}
            for key in (MOVED, TRIED):
                if name in (run.data.get(key) or {}):
                    updates[key] = {item: value for item, value in run.data[key].items() if item != name}
            if updates:
                run.update(**updates)
    tried: list[str] = []
    while True:
        summary = send(job, f"{name}-{job.vendor}" if tried else name)
        scheme._check_stopping()
        why = not_carried_out(summary)
        if not why:
            return summary
        tried.append(job.vendor)
        with choosing(run):
            following = next_job(run, job, tried, why, what, beside())
            if following is None:
                return summary
            run.update(**{
                MOVED: {**run.data.get(MOVED, {}), name: following.vendor},
                TRIED: {**run.data.get(TRIED, {}), name: [*tried, following.vendor]},
            })
        run.warn(common.warnings_of([summary]))
        job = following
