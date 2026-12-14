"""Claude Code as a vendor: its session, its transcript, its usage limits, and its CLI."""

from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Iterator

import agent_models
from agent_models import LimitsError, RunnerError

NAME = "claude"
LABEL = "Claude"
PROGRAM = "claude"
BINARY_ENV = "AGENT_RUNNER_CLAUDE_BIN"
# What marks a process as started from this vendor's chat; a child run must not inherit it.
SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID")


def in_session(env: dict[str, str]) -> bool:
    return env.get("CLAUDECODE") == "1" or bool(env.get("CLAUDE_CODE_SESSION_ID"))


def session_id(env: dict[str, str]) -> str | None:
    return env.get("CLAUDE_CODE_SESSION_ID") or None


def binary() -> str | None:
    return os.environ.get(BINARY_ENV) or shutil.which(PROGRAM)


def transcript(session: str) -> Path | None:
    configured_home = os.environ.get("CLAUDE_CONFIG_DIR")
    home = Path(configured_home).expanduser() if configured_home else Path.home() / ".claude"
    matches = sorted((home / "projects").glob(f"*/{glob.escape(session)}.jsonl"))
    return matches[0] if matches else None


def entries(path: Path) -> Iterator[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RunnerError(f"cannot read transcript {path}: {exc}") from exc
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and not entry.get("isSidechain"):
            yield entry


def _entry_model(entry: dict[str, Any]) -> str | None:
    message = entry.get("message")
    model = message.get("model") if isinstance(message, dict) else None
    if entry.get("type") != "assistant" or not isinstance(model, str):
        return None
    return None if model.startswith("<") else model


def user_text(entry: dict[str, Any]) -> str:
    """Return the text of a message the person wrote, or "" for any other entry."""
    attachment = entry.get("attachment")
    if entry.get("type") == "attachment" and isinstance(attachment, dict):
        # A message sent during a running turn is recorded as a queued command.
        if (
            attachment.get("type") != "queued_command"
            or attachment.get("commandMode") != "prompt"
            or (attachment.get("origin") or {}).get("kind") != "human"
        ):
            return ""
        content = attachment.get("prompt")
    elif (
        entry.get("type") != "user"
        or entry.get("isMeta")
        # A compaction summary or a background-task notification quotes earlier
        # text; only the person's own messages can invoke the skill.
        or entry.get("isCompactSummary")
        or (entry.get("origin") or {}).get("kind") not in (None, "human")
    ):
        return ""
    else:
        content = (entry.get("message") or {}).get("content")
    if isinstance(content, list):
        content = "\n".join(
            part["text"]
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        )
    if not isinstance(content, str):
        return ""
    command = re.search(r"<command-name>/([^<\s]+)</command-name>", content)
    if command:
        arguments = re.search(r"<command-args>(.*?)</command-args>", content, re.DOTALL)
        content = f"/{command[1]} {arguments[1] if arguments else ''}".rstrip()
    return content


def main_model(session: str) -> dict[str, Any] | None:
    """The model the chat answered with last, or None when the chat has no transcript here."""
    path = transcript(session)
    if path is None:
        return None
    recorded = [model for model in map(_entry_model, entries(path)) if model]
    if not recorded:
        raise RunnerError("the Claude transcript does not record the current model")
    raw = recorded[-1]
    return {"vendor": NAME, "model": agent_models.model_id(raw) or raw, "raw_model": raw, "effort": None}


def human_messages(session: str) -> list[tuple[str, str]]:
    """What the person wrote in the chat, oldest first: `(turn id, text)`."""
    path = transcript(session)
    if path is None:
        return []
    found = ((str(entry.get("uuid") or ""), user_text(entry).strip()) for entry in entries(path))
    return [(turn, text) for turn, text in found if text]


def main_usage(session: str) -> dict[str, int] | None:
    """What the chat has spent so far, for its row in a run's usage table."""
    path = transcript(session)
    if path is None:
        return None
    # A streamed answer is written several times under one message id; the last copy is whole.
    last: dict[str, tuple[dict[str, Any], Any]] = {}
    for entry in entries(path):
        message = entry.get("message") or {}
        if entry.get("type") == "assistant" and message.get("usage"):
            last[message.get("id") or entry.get("uuid")] = (message["usage"], message.get("stop_reason"))
    usage = dict.fromkeys(("uncached", "cached", "write", "output", "reasoning"), 0)
    usage["missing"] = 0
    usage["requests"] = len(last)
    for value, stop_reason in last.values():
        usage["uncached"] += value.get("input_tokens", 0)
        usage["cached"] += value.get("cache_read_input_tokens", 0)
        usage["write"] += value.get("cache_creation_input_tokens", 0)
        if stop_reason is None:
            # An answer that is still being written has no final output count yet.
            usage["missing"] += 1
            continue
        usage["output"] += value.get("output_tokens", 0)
        usage["reasoning"] += (value.get("output_tokens_details") or {}).get("thinking_tokens", 0)
    return usage


LIMITS_SECONDS = 25
# Claude Code answers these two control requests without starting a turn.
LIMITS_REQUESTS = (
    {"type": "control_request", "request_id": "init", "request": {"subtype": "initialize"}},
    {"type": "control_request", "request_id": "usage", "request": {"subtype": "get_usage", "skip_behaviors": True}},
)
LIMITS_ARGUMENTS = ("-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                    "--no-session-persistence", "--setting-sources", "user", "--strict-mcp-config")


def _usage_response(line: str) -> dict[str, Any] | None:
    """The answer to the `usage` request, when this line of Claude Code's output is it."""
    try:
        message = json.loads(line)
    except ValueError:
        return None
    response = message.get("response") if isinstance(message, dict) else None
    known = isinstance(response, dict) and message.get("type") == "control_response"
    return response if known and response.get("request_id") == "usage" else None


def parse_limits(lines: list[str]) -> list[dict[str, Any]]:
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


def limits(program: str) -> list[dict[str, Any]]:
    """The windows of the subscription's limit now, asked of Claude Code with no model call."""
    # With an API key the CLI would answer for the key, which has no such limits.
    environment = {key: value for key, value in os.environ.items() if key != "ANTHROPIC_API_KEY"}
    try:
        process = subprocess.Popen([program, *LIMITS_ARGUMENTS], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, cwd=Path.home(), env=environment)
    except OSError as error:
        raise LimitsError(f"`{PROGRAM}` did not start: {error}") from error
    # Claude Code answers and then waits for more, so it is stopped here, after `LIMITS_SECONDS` in any case.
    timer = threading.Timer(LIMITS_SECONDS, process.kill)
    timer.start()
    lines = []
    try:
        process.stdin.write("".join(json.dumps(request) + "\n" for request in LIMITS_REQUESTS))  # type: ignore[union-attr]
        process.stdin.flush()  # type: ignore[union-attr]
        for line in process.stdout:  # type: ignore[union-attr]
            lines.append(line)
            if _usage_response(line):
                break
    except OSError as error:
        raise LimitsError(f"`{PROGRAM}` did not take the request for its limits: {error}") from error
    finally:
        timer.cancel()
        process.kill()
        process.wait()
        for pipe in (process.stdin, process.stdout):
            with contextlib.suppress(OSError):
                pipe.close()  # type: ignore[union-attr]
    return parse_limits(lines)
