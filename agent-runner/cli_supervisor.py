"""Run one agent CLI in stream-json and watch its context.

What a vendor's stream looks like is in that vendor's module: this file reads it only
through the module's `stream_message`, `stream_step`, `step_usage`, and `TEXT_JOIN`.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from types import ModuleType
from typing import Any

STOP_GRACE_SECONDS = 5.0
POLL_SECONDS = 0.1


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


def supervise_cli(
    command: list[str], *, vendor: ModuleType, cwd: str, env: dict[str, str] | None, prompt: str,
    limits: tuple[int, int, float], steer: str | None,
    signal_name: Any = lambda: None, heartbeat: Any = lambda: None, deadline: float | None = None,
) -> CliRun:
    """Run a vendor's CLI in stream-json and watch its context. At the soft limit it sends
    `steer`, when the CLI takes a message while it runs; at the hard limit, or the grace
    after the steer, it stops the process. A CLI that reads further messages while it runs
    keeps its input open until the result; one that runs one turn per message gets only
    the prompt and no steer."""
    soft, hard, grace = limits
    keep_open = steer is not None
    lines: queue.Queue[str | None] = queue.Queue()
    output: list[str] = []
    text: list[str] = []
    step_usages: dict[str, dict[str, int]] = {}
    session: str | None = None
    peak, steered_at, stopped, stopped_at, finished = 0, None, None, None, False
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
            text=True, encoding="utf-8", errors="replace", start_new_session=True,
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
                            context, said, step_session, final = vendor.stream_step(event)
                            session = step_session or session
                            if said:
                                text.append(said)
                            if final and not finished:
                                finished = True
                                # A steer that the run had no time to read would start
                                # another turn, so a steered run ends at its result.
                                if steered_at is not None:
                                    stop("done")
                                elif keep_open:
                                    send("", True)
                            if context is not None and not finished:
                                peak = max(peak, context)
                                if context >= soft and steered_at is None and steer is not None:
                                    steered_at = time.monotonic()
                                    send(vendor.stream_message(steer), False)
                                if context >= hard:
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
        text=vendor.TEXT_JOIN.join(text), steered=steered_at is not None,
        usage=_sum_step_usage(step_usages),
    )
