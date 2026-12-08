#!/usr/bin/env python3
"""How much of an agent's usage limit is left, read from the agent's own CLI with no
model call. The watching script asks before it starts a run by itself.

A limit has windows, such as five hours and a week, and each window is a mapping:
`name` (`five_hour`, `seven_day`, or `model` for the weekly cap of one model, which
then has `model`, such as "Fable"), `left` in percent, and `resets`, an ISO time or None.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

import run_chat
import run_manifest as manifest

# The agents whose limits are read here; the limit of any other is not known.
VENDORS = ("claude", "antigravity")
READ_SECONDS = 25
# Claude Code answers these two control requests without starting a turn.
CLAUDE_REQUESTS = (
    {"type": "control_request", "request_id": "init", "request": {"subtype": "initialize"}},
    {"type": "control_request", "request_id": "usage", "request": {"subtype": "get_usage", "skip_behaviors": True}},
)
CLAUDE_ARGUMENTS = ("-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                    "--no-session-persistence", "--setting-sources", "user", "--strict-mcp-config")
# Antigravity counts its own models apart from the others it resells.
ANTIGRAVITY_GROUP = "Gemini"
ANTIGRAVITY_WINDOWS = {"5h": "five_hour", "weekly": "seven_day"}


class LimitsError(Exception):
    """The limits of an agent could not be read."""


def _usage_response(line: str) -> dict[str, Any] | None:
    """The answer to the `usage` request, when this line of Claude Code's output is it."""
    try:
        message = json.loads(line)
    except ValueError:
        return None
    response = message.get("response") if isinstance(message, dict) else None
    known = isinstance(response, dict) and message.get("type") == "control_response"
    return response if known and response.get("request_id") == "usage" else None


def parse_claude(lines: list[str]) -> list[dict[str, Any]]:
    """The windows in what Claude Code printed: the answer to the `usage` request."""
    for response in filter(None, map(_usage_response, lines)):
        answer = response.get("response")
        if response.get("subtype") != "success" or not isinstance(answer, dict) or not answer.get("rate_limits_available"):
            raise LimitsError("Claude Code gave no usage limits; it may not be signed in with a subscription")
        limits = answer.get("rate_limits") or {}
        windows = [{"name": name, "left": 100 - float(limits[name]["utilization"]), "resets": limits[name].get("resets_at")}
                   for name in ("five_hour", "seven_day") if isinstance(limits.get(name), dict)]
        windows += [{"name": "model", "model": str(scoped["display_name"]), "left": 100 - float(scoped["utilization"]),
                     "resets": scoped.get("resets_at")} for scoped in limits.get("model_scoped") or []]
        return windows
    raise LimitsError("Claude Code did not answer the usage request")


def parse_antigravity(text: str) -> list[dict[str, Any]]:
    """The windows in what `agy usage --json` printed, for Antigravity's own models."""
    try:
        groups = json.loads(text)["command"]["data"]["groups"]
        buckets = next(group["buckets"] for group in groups if str(group.get("name")).startswith(ANTIGRAVITY_GROUP))
        return [{"name": ANTIGRAVITY_WINDOWS[bucket["window"]], "left": 100 * float(bucket["remaining_fraction"]),
                 "resets": bucket.get("reset_time")} for bucket in buckets if bucket.get("window") in ANTIGRAVITY_WINDOWS]
    except (ValueError, KeyError, TypeError, StopIteration) as error:
        raise LimitsError(f"`agy usage --json` printed nothing this script reads: {type(error).__name__}") from error


def _claude_lines(command: list[str], environment: dict[str, str]) -> list[str]:
    """What Claude Code prints up to its answer to the `usage` request. It waits for more
    requests after that, so it is stopped here, and after `READ_SECONDS` in any case."""
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True, cwd=Path.home(), env=environment)
    except OSError as error:
        raise LimitsError(f"`claude` did not start: {error}") from error
    timer = threading.Timer(READ_SECONDS, process.kill)
    timer.start()
    lines = []
    try:
        process.stdin.write("".join(json.dumps(request) + "\n" for request in CLAUDE_REQUESTS))  # type: ignore[union-attr]
        process.stdin.flush()  # type: ignore[union-attr]
        for line in process.stdout:  # type: ignore[union-attr]
            lines.append(line)
            if _usage_response(line):
                break
    except OSError as error:
        raise LimitsError(f"`claude` did not take the usage request: {error}") from error
    finally:
        timer.cancel()
        process.kill()
        process.wait()
        for pipe in (process.stdin, process.stdout):
            with contextlib.suppress(OSError):
                pipe.close()  # type: ignore[union-attr]
    return lines


def read(vendor: str) -> list[dict[str, Any]]:
    """The windows of the limit of one of `VENDORS` now. Raises LimitsError when they
    cannot be read."""
    try:
        binary = run_chat._binary(vendor)
    except (KeyError, manifest.ManifestError) as error:
        raise LimitsError(str(error)) from error
    if vendor == "claude":
        # With an API key the CLI would answer for the key, which has no such limits.
        environment = {key: value for key, value in os.environ.items() if key != "ANTHROPIC_API_KEY"}
        return parse_claude(_claude_lines([binary, *CLAUDE_ARGUMENTS], environment))
    try:
        done = subprocess.run([binary, "usage", "--json"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, timeout=READ_SECONDS, cwd=Path.home())
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LimitsError(f"`agy usage` did not answer: {type(error).__name__}") from error
    return parse_antigravity(done.stdout)


def left(windows: list[dict[str, Any]], model: str) -> dict[str, Any] | None:
    """The window that leaves a run on `model` the least: any window of the whole limit,
    or the cap of that model's family. None when no window is known."""
    counted = [window for window in windows
               if window["name"] != "model" or str(window.get("model", "")).lower() in model.lower()]
    return min(counted, key=lambda window: window["left"], default=None)
