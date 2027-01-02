"""A reviewer or an implementation worker whose context fills up goes on with the same task: its CLI
compacts its history.

A task asks for that with `supervision.compaction`: `window_tokens`, the window the CLI compacts
at, and `finish_tokens`, the context at which a job that was already compacted `LIMIT` times
has to answer. The job's soft and hard limits are then only a safety stop for a CLI that never
compacts.
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType
from typing import Any

LIMIT = 2
# The turn that only answers must not compact instead: its window stands this far above its room.
ANSWER_MARGIN_TOKENS = 100_000

TASK_FILE = "task.md"
PROGRESS_FILE = "progress.md"

NOTE = """\
When your context fills up, your history is compacted and you go on with the same task. Keep
{folder}/progress.md up to date as you work: what you have checked, what is left and what you
still suspect. After a compaction read {folder}/task.md, which holds your whole task, then
progress.md and your claim files again.
"""
STOP_NOTE = "You may still read your claim files, progress.md and task.md.\n"
WORKER_NOTE = """\
When your context fills up, your history is compacted and you go on with the same task. Keep
{folder}/progress.md up to date as you work: what is done and what is left. After a compaction
read {folder}/task.md, which holds your whole task with every requirement, then progress.md, and
look at `git status` and `git diff` before you change more.
"""
WORKER_STOP_NOTE = "You may still read progress.md and task.md.\n"
# What every line of `report` says, so that a report's chat can be told where such a line goes.
COUNT = "history was compacted"


def block(role: str, vendor: ModuleType) -> dict[str, Any]:
    """The part of a task's supervision that lets a job of this role compact and go on."""
    return {"compaction": dict(vendor.REVIEWER_COMPACTION)} if role in ("reviewer", "implementation-worker") else {}


def full(finish: int | None, compactions: int, context: int) -> bool:
    """Whether the job has to answer now: its context filled again after the last compaction
    it was allowed, or one step jumped over that point into one more."""
    return finish is not None and (compactions > LIMIT or (compactions == LIMIT and context >= finish))


def _folder(task: dict[str, Any]) -> str | None:
    """Where a job that compacts keeps its files: next to its claims when it saves any, in its
    `notes_dir` when it is a worker."""
    job = task["job"]
    return job.get("claims_dir") or job.get("notes_dir") if "compaction" in task["supervision"] else None


def note(task: dict[str, Any]) -> str:
    """What tells a job that compacts where its files are; nothing for any other job."""
    folder = _folder(task)
    return (WORKER_NOTE if "notes_dir" in task["job"] else NOTE).format(folder=folder) if folder else ""


def with_note(task: dict[str, Any], instructions: str) -> str:
    """The instructions of a job, which outlive a compaction where the vendor keeps them apart."""
    added = note(task)
    return f"{instructions.rstrip()}\n\n{added}" if added else instructions


def keep_task(task: dict[str, Any], instructions: str, message: str) -> None:
    """Save the whole task where the job can open it again: its first message, as sent, led by
    the instructions when the vendor passes them apart from it."""
    folder = _folder(task)
    if folder:
        # Apart from the message the note stays out: a jail may show the job this folder under another path.
        instructions = instructions.replace(note(task), "")
        session_task = task["job"].get("session_task")
        if session_task and session_task not in message:
            # A resumed turn's message holds only what to do now.
            message = f"{session_task}\n\n{message}"
        text = message if instructions in message else f"{instructions.rstrip()}\n\n{message}"
        (Path(folder) / TASK_FILE).write_text(f"{text}\n", encoding="utf-8")


def stop_steer(task: dict[str, Any], steer: str | None) -> str | None:
    """The request to finish, which leaves a job that compacted its files to read."""
    if not steer or not _folder(task):
        return steer
    return steer + (WORKER_STOP_NOTE if "notes_dir" in task["job"] else STOP_NOTE)


def may_forget(summary: dict[str, Any]) -> bool:
    """Whether a job may have forgotten a claim it saved: its history was compacted, or nobody
    can tell whether it was (None)."""
    return summary.get("compactions", 0) != 0


def report(summary: dict[str, Any], who: str = "reviewer") -> list[str]:
    """What a report says about the history of the job this summary tells of; nothing for a job that
    does not compact."""
    if "compactions" not in summary:
        return []
    count, history = summary["compactions"], f"the {who}'s {COUNT}"
    if count is None:
        return [f"how often {history} is not known"]
    return [f"{history} {count} time{'' if count == 1 else 's'}"]
