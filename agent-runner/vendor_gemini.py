"""Antigravity as a vendor (`gemini`): its session, its transcript, its usage limits, and its CLI."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Iterator

import agent_models
from agent_models import LimitsError, RunnerError

NAME = "gemini"
LABEL = "Antigravity"
PROGRAM = "agy"
BINARY_ENV = "AGENT_RUNNER_ANTIGRAVITY_BIN"
# What marks a process as started from this vendor's chat; a child run must not inherit it.
SESSION_VARS = (
    "ANTIGRAVITY_AGENT",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_APP_DATA_DIR",
    "ANTIGRAVITY_LS_ADDRESS",
    "ANTIGRAVITY_CSRF_TOKEN",
    "ANTIGRAVITY_PROJECT_ID",
    "ANTIGRAVITY_TRAJECTORY_ID",
    "ANTIGRAVITY_SOURCE_METADATA",
    "ANTIGRAVITY_VSCODE_HOST",
    "ANTIGRAVITY_AGENTAPI_EXE",
)


def in_session(env: dict[str, str]) -> bool:
    return env.get("ANTIGRAVITY_AGENT") == "1" or bool(env.get("ANTIGRAVITY_CONVERSATION_ID"))


def session_id(env: dict[str, str]) -> str | None:
    return env.get("ANTIGRAVITY_CONVERSATION_ID") or None


def binary() -> str | None:
    """The Antigravity CLI. Another `agy`, in `~/.antigravity` or in an application
    bundle, opens the desktop application instead, so the CLI's own place wins over
    such a hit on PATH."""
    named = os.environ.get(BINARY_ENV)
    if named:
        return named
    found = shutil.which(PROGRAM)
    own = Path.home() / ".local" / "bin" / PROGRAM
    desktop = found is None or ".app/" in found or "/.antigravity/" in found
    return str(own) if desktop and os.access(own, os.X_OK) else found


def _roots() -> list[Path]:
    roots: list[Path] = []
    configured = os.environ.get("ANTIGRAVITY_APP_DATA_DIR")
    if configured:
        roots.append(Path(configured).expanduser())
    gemini_home = Path.home() / ".gemini"
    for name in ("antigravity", "antigravity-cli"):
        candidate = gemini_home / name
        if candidate not in roots:
            roots.append(candidate)
    return roots


def transcript(conversation_id: str) -> Path | None:
    if not conversation_id:
        return None
    for root in _roots():
        logs = root / "brain" / conversation_id / ".system_generated" / "logs"
        for filename in ("transcript_full.jsonl", "transcript.jsonl"):
            candidate = logs / filename
            if candidate.is_file():
                return candidate
    return None


def entries(path: Path) -> Iterator[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise RunnerError(f"cannot read transcript {path}: {exc}") from exc
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            yield entry


EFFORT_SUFFIX = re.compile(r"-(none|low|medium|high|xhigh|max)$")


def _entry_model(entry: dict[str, Any]) -> tuple[str, str, str | None] | None:
    if entry.get("type") != "PLANNER_RESPONSE":
        return None
    raw = entry.get("model")
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip()
    effort_match = EFFORT_SUFFIX.search(cleaned.lower())
    effort = effort_match.group(1) if effort_match else None
    normalized = agent_models.model_id(cleaned)
    return (normalized, cleaned, effort) if agent_models.known(normalized) else None


def user_text(entry: dict[str, Any]) -> str:
    if entry.get("type") != "USER_INPUT" or entry.get("source") not in (None, "USER_EXPLICIT"):
        return ""
    content = entry.get("content")
    if not isinstance(content, str):
        return ""
    match = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", content, re.DOTALL)
    if match:
        content = match.group(1)
    return content


def result(stdout: str) -> dict[str, Any] | None:
    """What a stream-json run of the Antigravity CLI ended with: its last `result` event."""
    for line in reversed(stdout.splitlines()):
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            if isinstance(event, dict) and event.get("event") == "result" and isinstance(event.get("result"), dict):
                return event["result"]
    return None


def usage(value: Any) -> dict[str, int]:
    """Antigravity's token counts in the shape of a job's usage: input_tokens includes
    the cached input, as for the other agents, and output_tokens already includes thinking."""
    usage = value if isinstance(value, dict) else {}

    def count(key: str) -> int:
        raw = usage.get(key)
        return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0

    cached, thinking = count("cache_read_tokens"), count("thinking_tokens")
    input_tokens, output = count("input_tokens") + cached, max(count("output_tokens"), thinking)
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached,
        "cache_write_input_tokens": 0,
        "output_tokens": output,
        "reasoning_output_tokens": thinking,
        "total_tokens": input_tokens + output,
    }


def main_model(conversation_id: str) -> dict[str, Any] | None:
    """The model the chat answered with last, or None when the chat has no transcript here."""
    path = transcript(conversation_id)
    if path is None:
        return None
    recorded = [model for model in map(_entry_model, entries(path)) if model]
    if not recorded:
        raise RunnerError("the Antigravity transcript does not record the current model")
    normalized, raw, effort = recorded[-1]
    return {"vendor": NAME, "model": normalized, "raw_model": raw, "effort": effort}


def human_messages(conversation_id: str) -> list[tuple[str, str]]:
    """What the person wrote in the chat, oldest first: `(turn id, text)`."""
    path = transcript(conversation_id)
    if path is None:
        return []
    found = []
    for index, entry in enumerate(entries(path)):
        text = user_text(entry).strip()
        if text:
            step = entry.get("step_index")
            found.append((str(step if step is not None else index), text))
    return found


def main_usage(conversation_id: str) -> dict[str, int] | None:
    """What the chat has spent so far, for its row in a run's usage table."""
    path = transcript(conversation_id)
    if path is None:
        return None
    usage = dict.fromkeys(("uncached", "cached", "write", "output", "reasoning"), 0)
    requests = 0
    for entry in entries(path):
        if entry.get("type") != "PLANNER_RESPONSE":
            continue
        requests += 1
        for column, key in (("uncached", "input_tokens"), ("cached", "cache_read_tokens"), ("output", "output_tokens")):
            value = entry.get(key)
            usage[column] += value if isinstance(value, int) else 0
    if not requests:
        return None
    usage["missing"] = 0
    usage["requests"] = requests
    return usage


LIMITS_SECONDS = 25
# Antigravity counts its own models apart from the others it resells.
LIMITS_GROUP = "Gemini"
LIMITS_WINDOWS = {"5h": "five_hour", "weekly": "seven_day"}


def parse_limits(text: str) -> list[dict[str, Any]]:
    """The windows in what `agy usage --json` printed, for Antigravity's own models."""
    try:
        groups = json.loads(text)["command"]["data"]["groups"]
        buckets = next(group["buckets"] for group in groups if str(group.get("name")).startswith(LIMITS_GROUP))
        return [{"name": LIMITS_WINDOWS[bucket["window"]], "left": 100 * float(bucket["remaining_fraction"]),
                 "resets": bucket.get("reset_time")} for bucket in buckets if bucket.get("window") in LIMITS_WINDOWS]
    except (ValueError, KeyError, TypeError, StopIteration) as error:
        raise LimitsError(f"`agy usage --json` printed nothing this script reads: {type(error).__name__}") from error


def limits(program: str) -> list[dict[str, Any]]:
    """The windows of the limit of Antigravity's own models now, with no model call."""
    try:
        done = subprocess.run([program, "usage", "--json"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, timeout=LIMITS_SECONDS, cwd=Path.home())
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LimitsError(f"`agy usage` did not answer: {type(error).__name__}") from error
    return parse_limits(done.stdout)
