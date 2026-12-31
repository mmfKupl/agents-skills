"""Run one agent CLI in stream-json and watch its context.

What a vendor's stream looks like is in that vendor's module: this file reads it only
through the module's `stream_message`, `stream_step`, `step_usage`, `stream_actions`,
`compacted`, and `TEXT_JOIN`.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import compaction

STOP_GRACE_SECONDS = 5.0
POLL_SECONDS = 0.1
# A session that gets a handoff and reads no more than this share of files new to it
# without leaving any output repeats the one before it.
LOOP_NEW_READS = 0.2
# How much text of the sessions before the last one a handoff keeps, and of all of them.
HANDOFF_TEXT_CHARS = 30_000


@dataclass
class CliRun:
    stdout: str
    stderr: str
    returncode: int | None
    # Why the runner stopped the process: "signal", "context", "timeout", or None.
    stopped: str | None
    session: str | None
    context_peak: int
    text: str
    steered: bool
    usage: dict[str, int] | None = None
    # How often the CLI compacted its history.
    compactions: int = 0


def _sum_step_usage(steps: dict[str, dict[str, int]]) -> dict[str, int] | None:
    if not steps:
        return None
    keys = (
        "input_tokens",
        "cached_input_tokens",
        "cache_write_input_tokens",
        "output_tokens",
        "reasoning_output_tokens",
        "total_tokens",
    )
    return {key: sum(item.get(key, 0) for item in steps.values()) for key in keys}


def _pdeathsig_preexec(sig: int) -> Any:
    if sys.platform != "linux" or threading.active_count() != 1:
        return None
    try:
        prctl = ctypes.CDLL(None).prctl
    except (OSError, AttributeError):
        return None
    parent_pid = os.getpid()

    def apply() -> None:
        prctl(1, sig, 0, 0, 0)
        if os.getppid() != parent_pid:
            os.kill(os.getpid(), sig)

    return apply


def supervise_cli(
    command: list[str], *, vendor: ModuleType, cwd: str, env: dict[str, str] | None, prompt: str,
    limits: tuple[int, int, float], steer: str | None,
    signal_name: Any = lambda: None, heartbeat: Any = lambda: None, deadline: float | None = None,
    finish: int | None = None,
) -> CliRun:
    """Run a vendor's CLI in stream-json and watch its context. At the soft limit it sends
    `steer`, when the CLI takes a message while it runs; at the hard limit, or the grace
    after the steer, it stops the process. A CLI that reads further messages while it runs
    keeps its input open until the result; one that runs one turn per message gets only
    the prompt and no steer. `finish` is set for a job that compacts and goes on: once it
    was compacted as often as `compaction` allows, it is steered, or stopped when it takes
    no steer, at that context already."""
    soft, hard, grace = limits
    keep_open = steer is not None
    lines: queue.Queue[str | None] = queue.Queue()
    output: list[str] = []
    text: list[str] = []
    step_usages: dict[str, dict[str, int]] = {}
    compactions: set[str] = set()
    session: str | None = None
    peak, steered_at, stopped, stopped_at, finished = 0, None, None, None, False
    # A steer counts only once the model took a step after it: one sent on the last step
    # before the result changed nothing. Claude writes one event per block of a message, so
    # the blocks of the message the steer was sent on are not a new step.
    stepped_after_steer, steered_on = False, None
    if signal_name():
        return CliRun(
            stdout="", stderr="", returncode=None, stopped="signal", session=None,
            context_peak=0, text="", steered=False, usage=None,
        )
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
            text=True, encoding="utf-8", errors="replace", start_new_session=True,
            preexec_fn=_pdeathsig_preexec(int(signal.SIGKILL)),
        )

        def send(message: str, close: bool) -> None:
            with contextlib.suppress(OSError, ValueError):
                process.stdin.write(message)
                process.stdin.flush()
                if close:
                    process.stdin.close()

        def read() -> None:
            for line in process.stdout:
                lines.put(line)
            lines.put(None)

        def stop(reason: str) -> None:
            nonlocal stopped, stopped_at
            if stopped is not None and not (reason == "signal" and stopped != "signal"):
                return
            stopped, stopped_at = reason, time.monotonic()
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGINT if reason == "signal" else signal.SIGTERM)

        # A thread writes the prompt, which may be larger than the pipe holds.
        writer = threading.Thread(target=send, args=(vendor.stream_message(prompt), not keep_open), daemon=True)
        reader = threading.Thread(target=read, daemon=True)
        writer.start()
        reader.start()
        try:
            while True:
                try:
                    line = lines.get(timeout=POLL_SECONDS)
                except queue.Empty:
                    line = ""
                if line is None:
                    break
                if line:
                    output.append(line)
                    with contextlib.suppress(ValueError):
                        event = json.loads(line)
                        if isinstance(event, dict):
                            vendor.step_usage(event, step_usages)
                            context, said, step_session, final, step = vendor.stream_step(event)
                            session = step_session or session
                            if said:
                                text.append(said)
                            if (steered_at is not None and not finished and (context is not None or said)
                                    and (step is None or step != steered_on)):
                                stepped_after_steer = True
                            if final and not finished:
                                finished = True
                                # A steer that the run had no time to read would start
                                # another turn, so a steered run ends at its result.
                                if steered_at is not None:
                                    stop("done")
                                elif keep_open:
                                    send("", True)
                            compacted = vendor.compacted(event)
                            if compacted is not None:
                                compactions.add(compacted)
                                # Antigravity's event carries the context from before the compaction,
                                # which only a job that compacts by design may pass its limit with.
                                if finish is not None:
                                    context = None
                            if not finished:
                                size = context or 0
                                peak = max(peak, size)
                                full = compaction.full(finish, len(compactions), size)
                                if (full or size >= soft) and steered_at is None and steer is not None:
                                    steered_at, steered_on = time.monotonic(), step
                                    send(vendor.stream_message(steer), False)
                                if size >= hard or (full and steer is None):
                                    stop("context")
                now = time.monotonic()
                if signal_name():
                    stop("signal")
                elif deadline is not None and now >= deadline:
                    stop("timeout")
                elif steered_at is not None and not finished and now - steered_at >= grace:
                    stop("context")
                if stopped_at is not None and now - stopped_at >= STOP_GRACE_SECONDS:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                heartbeat()
            process.wait()
        finally:
            # Never leave a detached agent running once nobody supervises it.
            if process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            for stream in (process.stdin, process.stdout):
                with contextlib.suppress(OSError, ValueError):
                    stream.close()
        errors.seek(0)
        stderr = errors.read().decode("utf-8", errors="replace")
    return CliRun(
        stdout="".join(output), stderr=stderr, returncode=process.returncode,
        stopped=None if stopped == "done" else stopped, session=session, context_peak=peak,
        text=vendor.TEXT_JOIN.join(text), steered=steered_at is not None and (stepped_after_steer or not finished),
        usage=_sum_step_usage(step_usages), compactions=len(compactions),
    )


def handoff(vendor: ModuleType, stdout: str, text: str) -> dict[str, Any]:
    """What a stopped session did, read from its stream for a fresh one: the files it read
    with their line ranges, the commands it ran, the files it changed, and the text it wrote."""
    reads: dict[str, list[str]] = {}
    commands: list[str] = []
    edits: list[str] = []
    for line in stdout.splitlines():
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            if not isinstance(event, dict):
                continue
            for kind, target, lines in vendor.stream_actions(event):
                if kind == "read":
                    ranges = reads.setdefault(target, [])
                    if lines and lines not in ranges:
                        ranges.append(lines)
                elif kind == "command" and target not in commands:
                    commands.append(target)
                elif kind == "edit" and target not in edits:
                    edits.append(target)
    return {
        "kind": "event_log_handoff",
        "note": "The prior session stopped at its context budget without a structured checkpoint. "
                "This is what its event log shows it did; its findings are only in `text`.",
        "files_read": [{"path": path, "lines": ranges} for path, ranges in reads.items()],
        "commands_run": commands,
        "files_edited": edits,
        "text": text.strip(),
    }


def git_status(cwd: str) -> str:
    """The changed files of a stopped session's worktree, for its handoff."""
    try:
        return subprocess.run(
            ["git", "-C", cwd, "status", "--short"], capture_output=True, text=True, timeout=30,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return f"git status failed: {exc}"


def merge_handoffs(earlier: dict[str, Any] | None, later: dict[str, Any]) -> dict[str, Any]:
    """One handoff of every session so far, so that a third session also knows what the first did.
    Its text is the newest text of all of them up to the cap, each text once."""
    if earlier is None or earlier.get("kind") != "event_log_handoff":
        return later
    reads = {item["path"]: list(item["lines"]) for item in earlier["files_read"]}
    for item in later["files_read"]:
        ranges = reads.setdefault(item["path"], [])
        ranges.extend(lines for lines in item["lines"] if lines not in ranges)
    newest = later["text"][-HANDOFF_TEXT_CHARS:]
    room = HANDOFF_TEXT_CHARS - len(newest)
    kept = "" if earlier["text"] in later["text"] or room <= 0 else earlier["text"][-room:]
    return {
        **later,
        "files_read": [{"path": path, "lines": ranges} for path, ranges in reads.items()],
        "commands_run": list(dict.fromkeys([*earlier["commands_run"], *later["commands_run"]])),
        "files_edited": list(dict.fromkeys([*earlier["files_edited"], *later["files_edited"]])),
        "text": "\n\n".join(part for part in (kept, newest) if part),
    }


def looping(earlier: dict[str, Any] | None, later: dict[str, Any]) -> bool:
    """Whether a session that got `earlier` as its handoff only read the same files again. The
    text it wrote does not count: a wrap-up turn that returns no output still writes some."""
    if earlier is None or earlier.get("kind") != "event_log_handoff":
        return False
    known = {item["path"] for item in earlier["files_read"]}
    read = {item["path"] for item in later["files_read"]}
    new_edits = set(later["files_edited"]) - set(earlier["files_edited"])
    return bool(read) and not new_edits and len(read - known) <= LOOP_NEW_READS * len(read)
