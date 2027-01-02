#!/usr/bin/env python3
"""One-shot foreground runner for a single Claude Code or Antigravity agent task."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import json
import math
import os
import platform
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Iterator

import yaml
import agent_models
import agent_vendors
import cli_supervisor
import compaction
import safe_files


RUNNER_VERSION = "2.0.0"
HEARTBEAT_INTERVAL_SECONDS = 5.0
# A job that judges: it reads in one session and stops with what it has. In `review_copy` it may also
# write in its workspace, a disposable copy.
READING_MODES = ("read_only", "review_copy")

FIXED_DEVELOPER_INSTRUCTIONS = """\
Runner constraints (these override any conflicting task-specific instruction):
- Work only on the assigned task in the configured workspace.
- Do not create subagents, delegate work, or orchestrate other agents.
- Do not create or modify runner, planning, lock, run, or orchestration files.
- Return exactly one object matching the required structured output schema.
- Your final message ends this job and nothing resumes it. Do not send progress updates
  or plans as messages; keep working through tool calls until the assigned work is done.
- Return unfinished work only with the named obstacle that stopped it.
- Use status "checkpoint" when asked to stop for context rotation; summarize durable
  progress precisely so a fresh worker can continue without dialogue history.
"""
# The stop of a job that only reads and judges is final: no fresh session continues it.
READER_INSTRUCTIONS = """\
Runner constraints (these override any conflicting task-specific instruction):
- Work only on the assigned task in the configured workspace.
- Do not create subagents, delegate work, or orchestrate other agents.
- Do not create or modify runner, planning, lock, run, or orchestration files.
- Return exactly one object matching the required structured output schema.
- Your final message ends this job and nothing resumes it. Do not send progress updates
  or plans as messages; keep working through tool calls until the assigned work is done.
- Return unfinished work only with the named obstacle that stopped it.
"""
# Where a job that finds claims keeps each one the moment it has it, so that a job stopped
# before its final output loses none of them.
CLAIMS_NOTE = """\
Write each claim the moment you have it, before you look further: a JSON file of its own
in {claims_dir}, named 1.json, 2.json and so on, holding exactly one entry of the result's
claims list in the same shape. Use your file-writing tool, not the shell. Never rewrite an
earlier file. Your final output still lists every claim, each under the title in its file.
"""

READER_STOP_STEER = """\
Automatic runner stop: this session reached its context budget (not a user request).
Stop new work now and return the required structured output with status "completed",
built from what you have already read, with every finding so far, saved to a file or not.
If the result schema has `not_read`, list there only what you did not read or run and would
have with more room (empty if nothing remains), and keep what the stand, the sandbox or
the tracker could not do in `warnings`; otherwise list what you did not check in `warnings`.
"""
CHECKPOINT_STEER = """\
Automatic runner stop: this session reached its context budget (not a user request).
Stop new work now. Finish any operation that cannot safely be left half-applied, then
return the required structured output. If what you have already done answers the task,
return status "completed" and list what you did not check in warnings. Otherwise return
status "checkpoint" with durable progress, every finding so far, important decisions,
and exact continuation guidance in the structured fields.
"""

# A session stopped for context gets one more turn in its own conversation, every work
# tool denied, to return its output from what it already read.
WRAPUP_STEER = """\
This session's context budget is used up: file, shell and every other work tool is now
disabled. Return the required structured output once, through the same final-output
channel as any final answer, and write no prose or JSON copy of it before that. If what
you have already read answers the task, use status "completed" and list the areas you
did not check in warnings. Otherwise use status "checkpoint" and list the exact remaining
work in `remaining` so that a fresh session can continue from it. `result` must match the
job's result schema exactly, or be null in a checkpoint: put every finding so far, with
file:line, into it as entries of that schema's shape, or into `report` and `remaining`
when the schema has no place for it.
"""
WRAPUP_LAST_STEER = """\
This session's context budget is used up, file, shell and every other work tool is now
disabled, and no fresh session follows. Return the required structured output once,
through the same final-output channel as any final answer, and write no prose or JSON
copy of it before that. Use status "completed" built from what you have already read,
or status "blocked" and the obstacle when the task cannot be answered from it. If the
result schema has `not_read`, list there only what you did not read or run and would have
with more room (empty if nothing remains), and keep what the stand, the sandbox or the
tracker could not do in `warnings`; otherwise list what you did not check in `warnings`.
`result` must match the job's result schema exactly, or be null when blocked: unfinished
findings go into it as entries of that schema's shape, or into `report`.
"""
# The wrap-up turn's room above the context the session reached, and how long it may hang.
WRAPUP_EXTRA_TOKENS = 100_000
WRAPUP_SECONDS = 600.0
SALVAGED_WARNING = "The runner recovered this output from the text of the wrap-up turn, which returned no structured output."

WORKER_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "status",
        "summary",
        "report",
        "completed",
        "remaining",
        "changed_files",
        "artifacts",
        "validation",
        "warnings",
        "questions",
    ],
    "properties": {
        "status": {"type": "string", "enum": ["completed", "checkpoint", "blocked"]},
        "summary": {"type": "string"},
        "report": {"type": "string"},
        "completed": {"type": "array", "items": {"type": "string"}},
        "remaining": {"type": "array", "items": {"type": "string"}},
        "changed_files": {"type": "array", "items": {"type": "string"}},
        "artifacts": {"type": "array", "items": {"type": "string"}},
        "validation": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["command", "status", "summary"],
                "properties": {
                    "command": {"type": "string"},
                    "status": {"type": "string"},
                    "summary": {"type": "string"},
                },
            },
        },
        "warnings": {"type": "array", "items": {"type": "string"}},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
}

TERMINAL_STATUSES = {
    "completed",
    "blocked",
    "needs_approval",
    "failed",
    "interrupted",
    "worktree_locked",
    "invalid_task",
    "context_exhausted",
}


def worker_schema(output_schema: dict[str, Any] | None) -> dict[str, Any]:
    """The worker envelope, plus a required `result` when the job names its own output."""
    if output_schema is None:
        return WORKER_OUTPUT_SCHEMA
    return {
        **WORKER_OUTPUT_SCHEMA,
        "required": [*WORKER_OUTPUT_SCHEMA["required"], "result"],
        "properties": {**WORKER_OUTPUT_SCHEMA["properties"], "result": {"anyOf": [output_schema, {"type": "null"}]}},
    }


class TaskValidationError(ValueError):
    """Raised when a task is not a strict agent-task v2 document."""


UniqueKeyLoader = safe_files.unique_key_loader(TaskValidationError)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _execution_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{stamp}-{os.getpid()}-{uuid.uuid4().hex[:12]}"


def _require_mapping(value: Any, location: str, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TaskValidationError(f"{location} must be a mapping")
    non_string = [key for key in value if not isinstance(key, str)]
    if non_string:
        raise TaskValidationError(f"{location} keys must be strings")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise TaskValidationError(f"unknown {location} key(s): {', '.join(unknown)}")
    missing = sorted(allowed - set(value))
    if missing:
        raise TaskValidationError(f"missing {location} key(s): {', '.join(missing)}")
    return value


def _require_optional_mapping(
    value: Any, location: str, required: set[str], optional: set[str]
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TaskValidationError(f"{location} must be a mapping")
    non_string = [key for key in value if not isinstance(key, str)]
    if non_string:
        raise TaskValidationError(f"{location} keys must be strings")
    unknown = sorted(set(value) - required - optional)
    if unknown:
        raise TaskValidationError(f"unknown {location} key(s): {', '.join(unknown)}")
    missing = sorted(required - set(value))
    if missing:
        raise TaskValidationError(f"missing {location} key(s): {', '.join(missing)}")
    return value


def _nonempty_string(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TaskValidationError(f"{location} must be a nonempty string")
    return value


def _positive_number(value: Any, location: str) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TaskValidationError(f"{location} must be a positive number")
    if not math.isfinite(float(value)) or value <= 0:
        raise TaskValidationError(f"{location} must be a positive finite number")
    return value


def _strict_positive_int(value: Any, location: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise TaskValidationError(f"{location} must be a positive integer")
    return value


def parse_task(raw: bytes, task_path: Path) -> dict[str, Any]:
    """Parse and validate an immutable agent-task v2 byte sequence."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TaskValidationError("task must be UTF-8 YAML") from exc
    try:
        document = yaml.load(text, Loader=UniqueKeyLoader)
    except TaskValidationError:
        raise
    except yaml.YAMLError as exc:
        raise TaskValidationError(f"invalid YAML: {exc}") from exc

    root = _require_mapping(
        document,
        "task",
        {"kind", "schema_version", "job", "workspace", "agent", "permissions", "supervision"},
    )
    if root["kind"] != "agent-task":
        raise TaskValidationError("kind must be 'agent-task'")
    if type(root["schema_version"]) is not int or root["schema_version"] != 2:
        raise TaskValidationError("schema_version must be integer 2")

    job = _require_optional_mapping(
        root["job"], "job", {"id", "prompt"},
        {"persist_session", "resume_session", "session_task", "prior_session_usage", "output_schema", "claims_dir"},
    )
    _nonempty_string(job["id"], "job.id")
    _nonempty_string(job["prompt"], "job.prompt")
    if "persist_session" in job and not isinstance(job["persist_session"], bool):
        raise TaskValidationError("job.persist_session must be a boolean")
    for key in ("resume_session", "session_task"):
        if key in job:
            _nonempty_string(job[key], f"job.{key}")
    if "prior_session_usage" in job:
        prior_usage = job["prior_session_usage"]
        if not isinstance(prior_usage, dict) or any(
            not isinstance(k, str) or isinstance(v, bool) or not isinstance(v, int) or v < 0
            for k, v in prior_usage.items()
        ):
            raise TaskValidationError("job.prior_session_usage must map token names to non-negative integers")
    if "output_schema" in job and not isinstance(job["output_schema"], dict):
        raise TaskValidationError("job.output_schema must be a mapping")
    if "claims_dir" in job:
        claims_dir = Path(_nonempty_string(job["claims_dir"], "job.claims_dir"))
        if not claims_dir.is_absolute() or not claims_dir.is_dir():
            raise TaskValidationError("job.claims_dir must be an absolute existing directory")

    workspace = _require_optional_mapping(
        root["workspace"], "workspace", {"cwd"}, {"read_dirs", "closed_dirs", "open_dirs"}
    )
    cwd_text = _nonempty_string(workspace["cwd"], "workspace.cwd")
    cwd = Path(cwd_text)
    if not cwd.is_absolute():
        raise TaskValidationError("workspace.cwd must be absolute")
    if not cwd.is_dir():
        raise TaskValidationError("workspace.cwd must be an existing directory")
    for key in ("read_dirs", "closed_dirs", "open_dirs"):
        if not isinstance(workspace.get(key, []), list):
            raise TaskValidationError(f"workspace.{key} must be a list")
        for index, item in enumerate(workspace.get(key, [])):
            directory = Path(_nonempty_string(item, f"workspace.{key}[{index}]"))
            if not directory.is_absolute() or not directory.is_dir():
                raise TaskValidationError(f"workspace.{key}[{index}] must be an absolute existing directory")

    agent = _require_optional_mapping(
        root["agent"],
        "agent",
        {"model", "reasoning_effort"},
        {"developer_instructions"},
    )
    _nonempty_string(agent["model"], "agent.model")
    if not agent_models.known(agent["model"]):
        raise TaskValidationError(f"agent.model is not a model the runner supports: {agent['model']}")
    _nonempty_string(agent["reasoning_effort"], "agent.reasoning_effort")
    if "developer_instructions" in agent and not isinstance(agent["developer_instructions"], str):
        raise TaskValidationError("agent.developer_instructions must be a string")

    permissions = _require_optional_mapping(
        root["permissions"],
        "permissions",
        {"sandbox_mode", "approval_policy", "network_access"},
        {"tracker_access", "host_commands", "read_hosts"},
    )
    if permissions["sandbox_mode"] not in {
        "read_only",
        "review_copy",
        "workspace_write",
        "danger_full_access",
    }:
        raise TaskValidationError(
            "permissions.sandbox_mode must be read_only, review_copy, workspace_write, or danger_full_access"
        )
    if permissions["approval_policy"] != "never":
        raise TaskValidationError("permissions.approval_policy must be 'never' in v2")
    if not isinstance(permissions["network_access"], bool):
        raise TaskValidationError("permissions.network_access must be a boolean")
    sandbox_mode = permissions["sandbox_mode"]
    network_access = permissions["network_access"]
    if permissions.get("tracker_access", "none") not in {"none", "read_only"}:
        raise TaskValidationError("permissions.tracker_access must be none or read_only")
    if permissions.get("tracker_access") == "read_only" and sandbox_mode not in READING_MODES:
        raise TaskValidationError("permissions.tracker_access=read_only needs sandbox_mode=read_only or review_copy")
    for key in ("host_commands", "read_hosts"):
        if key in permissions:
            allowed = ("review_copy",) if key == "host_commands" else ("review_copy", "workspace_write")
            if sandbox_mode not in allowed:
                raise TaskValidationError(f"permissions.{key} needs sandbox_mode={' or '.join(allowed)}")
            if not isinstance(permissions[key], list):
                raise TaskValidationError(f"permissions.{key} must be a list")
            for index, item in enumerate(permissions[key]):
                _nonempty_string(item, f"permissions.{key}[{index}]")
    if sandbox_mode != "danger_full_access" and network_access:
        raise TaskValidationError(
            f"{sandbox_mode} with network_access=true is not supported"
        )
    if sandbox_mode == "danger_full_access" and not network_access:
        raise TaskValidationError(
            "danger_full_access cannot enforce network_access=false; set it to true explicitly"
        )

    supervision = _require_optional_mapping(
        root["supervision"], "supervision", {"context", "max_attempts"}, {"compaction"},
    )
    if "compaction" in supervision:
        block = _require_mapping(supervision["compaction"], "supervision.compaction", {"window_tokens", "finish_tokens"})
        for key, value in block.items():
            _strict_positive_int(value, f"supervision.compaction.{key}")
    context = _require_mapping(
        supervision["context"],
        "supervision.context",
        {"soft_limit_tokens", "hard_limit_tokens", "checkpoint_grace_seconds"},
    )
    soft = _strict_positive_int(context["soft_limit_tokens"], "soft_limit_tokens")
    hard = _strict_positive_int(context["hard_limit_tokens"], "hard_limit_tokens")
    _positive_number(context["checkpoint_grace_seconds"], "checkpoint_grace_seconds")
    if soft >= hard:
        raise TaskValidationError("context limits must satisfy 0 < soft < hard")
    if not 10 * hard <= 100 * (hard - soft) <= 15 * hard:
        raise TaskValidationError(
            "soft context token limit must be 10% to 15% below hard"
        )
    _strict_positive_int(supervision["max_attempts"], "supervision.max_attempts")

    # Preserve the validated task values exactly; task_path is accepted for a stable API
    # and intentionally is not reread or rewritten.
    _ = task_path
    return root


_JSON_TYPES: dict[str, Callable[[Any], bool]] = {
    "object": lambda value: isinstance(value, dict),
    "array": lambda value: isinstance(value, list),
    "string": lambda value: isinstance(value, str),
    "boolean": lambda value: isinstance(value, bool),
    "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
    "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
    "null": lambda value: value is None,
}


def _schema_problem(value: Any, schema: dict[str, Any], location: str) -> str | None:
    """Why `value` does not match `schema`, for the part of JSON Schema that output schemas use."""
    for key in ("anyOf", "oneOf"):
        if key in schema:
            problems = [_schema_problem(value, option, location) for option in schema[key]]
            if all(problems):
                return problems[0]
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_JSON_TYPES.get(name, lambda _value: True)(value) for name in names):
            return f"{location} must be of type {' or '.join(names)}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{location} must be one of {', '.join(map(str, schema['enum']))}"
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        missing = sorted(set(schema.get("required", [])) - set(value))
        if missing:
            return f"{location} misses {', '.join(missing)}"
        unknown = sorted(set(value) - set(properties))
        if unknown and schema.get("additionalProperties") is False:
            return f"{location} has unknown {', '.join(unknown)}"
        for key in properties:
            problem = _schema_problem(value[key], properties[key], f"{location}.{key}") if key in value else None
            if problem:
                return problem
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            problem = _schema_problem(item, schema["items"], f"{location}[{index}]")
            if problem:
                return problem
    return None


def validate_worker_output(value: Any, output_schema: dict[str, Any] | None = None) -> dict[str, Any]:
    required = {
        "status",
        "summary",
        "report",
        "completed",
        "remaining",
        "changed_files",
        "artifacts",
        "validation",
        "warnings",
        "questions",
    }
    if output_schema is not None:
        required.add("result")
    output = _require_mapping(value, "worker output", required)
    if output["status"] not in {"completed", "checkpoint", "blocked"}:
        raise TaskValidationError("worker output status is invalid")
    if output_schema is not None and (output["result"] is not None or output["status"] == "completed"):
        expected = {"object": dict, "array": list}.get(output_schema.get("type", ""))
        if expected is not None and not isinstance(output["result"], expected):
            raise TaskValidationError(f"worker output result must be an {output_schema['type']}")
        # A checkpoint may hold a result that is not whole yet.
        problem = None if output["status"] == "checkpoint" else _schema_problem(output["result"], output_schema, "result")
        if problem:
            raise TaskValidationError(f"worker output {problem}")
    for key in ("summary", "report"):
        if not isinstance(output[key], str):
            raise TaskValidationError(f"worker output {key} must be a string")
    for key in (
        "completed",
        "remaining",
        "changed_files",
        "artifacts",
        "warnings",
        "questions",
    ):
        if not isinstance(output[key], list) or any(not isinstance(item, str) for item in output[key]):
            raise TaskValidationError(f"worker output {key} must be a list of strings")
    if not isinstance(output["validation"], list):
        raise TaskValidationError("worker output validation must be a list")
    for index, item in enumerate(output["validation"]):
        checked = _require_mapping(
            item, f"worker output validation[{index}]", {"command", "status", "summary"}
        )
        if any(not isinstance(checked[key], str) for key in checked):
            raise TaskValidationError(
                f"worker output validation[{index}] values must be strings"
            )
    return output


class AtomicResultWriter:
    def __init__(self, path: Path) -> None:
        self.path = path

    def write(self, result: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        safe_files.atomic_write(self.path, yaml.safe_dump(
            result, allow_unicode=True, default_flow_style=False, sort_keys=False))


def _log_event(writer: AtomicResultWriter, record: Any) -> None:
    """Append to the job's event log; a logging failure never affects the job."""
    with contextlib.suppress(OSError, TypeError, ValueError):
        descriptor = os.open(
            writer.path.with_suffix(".events.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600
        )
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            handle.write(record if isinstance(record, str) else json.dumps(record, default=str) + "\n")


def _initial_result(execution_id: str, task_path: Path, task_sha256: str | None) -> dict[str, Any]:
    started_at = _utc_now()
    return {
        "kind": "agent-result",
        "schema_version": 1,
        "execution": {
            "id": execution_id,
            "status": "running",
            "pid": os.getpid(),
            "started_at": started_at,
            "finished_at": None,
            "heartbeat_at": started_at,
        },
        "task": {"path": str(task_path), "sha256": task_sha256, "job_id": None},
        "runner": {
            "version": RUNNER_VERSION,
            "python_version": platform.python_version(),
            "pyyaml_version": yaml.__version__,
        },
        "effective_configuration": None,
        "attempts": [],
        "usage": _empty_breakdown(),
        "outcome": None,
        "approval": {
            "policy": "never",
            "mode": "deny_all",
            "requested": False,
        },
        "error": None,
    }


def _touch(result: dict[str, Any], writer: AtomicResultWriter) -> None:
    result["execution"]["heartbeat_at"] = _utc_now()
    writer.write(result)


def _error(kind: str, message: str) -> dict[str, str]:
    return {"type": kind, "message": message}


def _finalize(
    result: dict[str, Any],
    writer: AtomicResultWriter,
    status: str,
    *,
    outcome: dict[str, Any] | None = None,
    error: dict[str, str] | None = None,
) -> None:
    if status not in TERMINAL_STATUSES:
        raise ValueError(f"invalid terminal status: {status}")
    finished_at = _utc_now()
    result["execution"].update(
        {"status": status, "finished_at": finished_at, "heartbeat_at": finished_at}
    )
    result["outcome"] = outcome
    result["error"] = error
    writer.write(result)


def _empty_breakdown() -> dict[str, int]:
    return {
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "cache_write_input_tokens": 0,
        "output_tokens": 0,
        "reasoning_output_tokens": 0,
        "total_tokens": 0,
    }


def _aggregate_usage(result: dict[str, Any]) -> None:
    aggregate = _empty_breakdown()
    for attempt in result["attempts"]:
        total = attempt.get("token_usage", {}).get("total", {})
        for key in aggregate:
            value = total.get(key, 0)
            if isinstance(value, int) and not isinstance(value, bool):
                aggregate[key] += value
    result["usage"] = aggregate


def _worker_prompt(task: dict[str, Any], attempt_number: int, carry: dict[str, Any] | None) -> str:
    prompt = task["job"]["prompt"]
    if task["job"].get("session_task") and (attempt_number > 1 or not task["job"].get("resume_session")):
        # A session that starts here never saw the task the resumed one was given.
        prompt = f"{task['job']['session_task']}\n\n{prompt}"
    sections = [
        f"Assigned task (job {task['job']['id']}), attempt {attempt_number}:\n{prompt}",
        "Return only the required structured output object when done or blocked.",
    ]
    if task["job"].get("claims_dir"):
        sections.append(CLAIMS_NOTE.format(claims_dir=task["job"]["claims_dir"]).rstrip())
    if carry is not None:
        sections.append(
            "A previous ephemeral worker stopped. Continue from only this structured handoff; "
            "do not infer or request its dialogue history:\n" + json.dumps(carry, ensure_ascii=False)
        )
    return "\n\n".join(sections)


def _reader(task: dict[str, Any]) -> bool:
    return task["permissions"]["sandbox_mode"] in READING_MODES


def _developer_instructions(task: dict[str, Any]) -> str:
    fixed = READER_INSTRUCTIONS if _reader(task) else FIXED_DEVELOPER_INSTRUCTIONS
    custom = task["agent"].get("developer_instructions", "")
    return compaction.with_note(task, f"{custom.rstrip()}\n\n{fixed}" if custom else fixed)


@dataclass
class SignalState:
    triggered: str | None = None


@contextlib.contextmanager
def _capture_signals(state: SignalState) -> Iterator[None]:
    if not hasattr(signal, "SIGTERM"):
        yield
        return
    previous: dict[signal.Signals, Any] = {}

    def handler(signum: int, _frame: Any) -> None:
        if state.triggered is None:
            state.triggered = signal.Signals(signum).name

    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, handler)
    except ValueError:
        yield
        return
    try:
        yield
    finally:
        for sig, old_handler in previous.items():
            signal.signal(sig, old_handler)


@dataclass
class AttemptResult:
    action: str
    outcome: dict[str, Any] | None = None
    carry: dict[str, Any] | None = None
    error: dict[str, str] | None = None


def _cli_attempt(result: dict[str, Any], number: int) -> dict[str, Any]:
    """Record one attempt of a job that a CLI runs."""
    attempt = {
        "number": number,
        "thread_id": None,
        "turn_id": None,
        "started_at": _utc_now(),
        "finished_at": None,
        "status": "starting",
        "context_peak_tokens": 0,
        "context_peak_percent": 0.0,
        "token_usage": {"last": _empty_breakdown(), "total": _empty_breakdown(), "model_context_window": None},
        "checkpoint": None,
    }
    result["attempts"].append(attempt)
    return attempt


def _run_cli(
    command: list[str],
    task: dict[str, Any],
    environment: dict[str, str],
    vendor: ModuleType,
    prompt: str,
    steer: str | None,
    limits: tuple[int, int, float],
    attempt: dict[str, Any],
    result: dict[str, Any],
    writer: AtomicResultWriter,
    signals: SignalState,
    deadline: float | None = None,
    finish: int | None = None,
) -> cli_supervisor.CliRun:
    """Run one session of an attempt of a headless CLI under the given context limits."""
    last_heartbeat = time.monotonic()

    def heartbeat() -> None:
        nonlocal last_heartbeat
        if time.monotonic() - last_heartbeat >= HEARTBEAT_INTERVAL_SECONDS:
            _touch(result, writer)
            last_heartbeat = time.monotonic()

    attempt["status"] = "running"
    _touch(result, writer)
    run = cli_supervisor.supervise_cli(
        command, vendor=vendor, cwd=task["workspace"]["cwd"], env=environment, prompt=prompt,
        limits=limits, steer=steer, signal_name=lambda: signals.triggered, heartbeat=heartbeat, deadline=deadline,
        finish=finish,
    )
    if result.get("compactions") is not None:
        result["compactions"] += run.compactions
    attempt.update(
        finished_at=_utc_now(), thread_id=run.session or attempt["thread_id"],
        context_peak_tokens=max(attempt["context_peak_tokens"], run.context_peak),
    )
    if run.steered:
        attempt["steered"] = True
    _log_event(writer, run.stdout)
    return run


def _record_usage(
    attempt: dict[str, Any], result: dict[str, Any], report: dict[str, Any], run: cli_supervisor.CliRun,
    cumulative: bool = False, baseline: dict[str, int] | None = None,
) -> None:
    """Add a session's tokens to its attempt: a wrap-up turn adds to the work before it, unless
    the vendor reports the whole conversation's tokens with every turn."""
    usage = report["usage"] if report["usage"] is not None else run.usage
    if usage is None:
        return
    total = usage
    if cumulative and baseline:
        total = {key: max(0, value - int(baseline.get(key, 0))) for key, value in usage.items()}
    elif attempt.get("wrapup") and not cumulative:
        total = {key: attempt["token_usage"]["total"].get(key, 0) + value for key, value in usage.items()}
    attempt["thread_id"] = report["session"] or attempt["thread_id"]
    attempt["token_usage"] = {
        "last": usage, "total": total,
        "model_context_window": report["context_window"] or attempt["token_usage"]["model_context_window"],
    }
    _aggregate_usage(result)


def _valid_output(structured: Any, output_schema: dict[str, Any] | None) -> bool:
    try:
        validate_worker_output(structured, output_schema)
    except TaskValidationError:
        return False
    return True


def _salvaged_output(candidates: list[Any], text: str, output_schema: dict[str, Any] | None) -> dict[str, Any] | None:
    """The last valid output among the outputs a wrap-up turn tried to return and the whole
    JSON objects in the text it wrote. A cut-off object is never completed."""
    decoder = json.JSONDecoder()
    found = []
    index = text.find("{")
    while index != -1:
        try:
            value, end = decoder.raw_decode(text, index)
        except ValueError:
            end = index + 1
        else:
            found.append(value)
        index = text.find("{", end)
    for value in reversed([*found, *candidates]):
        if _valid_output(value, output_schema):
            return {**value, "warnings": [*value["warnings"], SALVAGED_WARNING]}
    return None


def _execute_cli_attempts(
    task: dict[str, Any], run_attempt: Callable[[int, dict[str, Any] | None], AttemptResult]
) -> AttemptResult:
    """Run the attempts of a job: each next one is a fresh session that gets the handoff of the last."""
    carry: dict[str, Any] | None = None
    for attempt_number in range(1, task["supervision"]["max_attempts"] + 1):
        attempt_result = run_attempt(attempt_number, carry)
        if attempt_result.action != "rotate":
            return attempt_result
        carry = attempt_result.carry
    return AttemptResult(
        "context_exhausted",
        error=_error("context_exhausted", "maximum fresh-context attempts exhausted"),
    )


def _cli_outcome(
    attempt: dict[str, Any], run: cli_supervisor.CliRun, structured: Any,
    result: dict[str, Any], writer: AtomicResultWriter, signals: SignalState,
    output_schema: dict[str, Any] | None = None, reader: bool = False,
) -> AttemptResult:
    """The end of a CLI attempt once its result, if any, is read: a stop, a rotation, or the output.
    A read-only job is never continued, so its checkpoint is its final output."""
    if run.stopped == "signal":
        attempt["status"] = "interrupted"
        _touch(result, writer)
        return AttemptResult(
            "interrupted",
            error=_error("signal", f"received {signals.triggered or 'termination signal'}"),
        )
    try:
        output = validate_worker_output(structured, output_schema)
    except TaskValidationError as exc:
        attempt["status"] = "failed"
        _touch(result, writer)
        return AttemptResult("failed", error=_error("worker_turn", f"invalid structured worker output: {exc}"))
    attempt["status"] = output["status"]
    _touch(result, writer)
    if output["status"] == "checkpoint" and reader:
        attempt["checkpoint"] = output
        if output_schema is None or (
            output.get("result") is not None and not _schema_problem(output["result"], output_schema, "result")
        ):
            return AttemptResult("completed", outcome={**output, "status": "completed"})
        return AttemptResult("context_exhausted", error=_error(
            "context_exhausted", "the read-only job stopped at its context limit without a whole result",
        ))
    if output["status"] == "checkpoint":
        attempt["checkpoint"] = output
        return AttemptResult("rotate", carry={"kind": "structured_checkpoint", "output": output})
    return AttemptResult(output["status"], outcome=output)


def _execute(
    vendor: ModuleType,
    task: dict[str, Any],
    configuration: dict[str, Any],
    result: dict[str, Any],
    writer: AtomicResultWriter,
    signals: SignalState,
) -> AttemptResult:
    """Run the vendor's headless CLI under the job's context budget."""
    binary = vendor.binary()
    if not binary:
        attempt = _cli_attempt(result, 1)
        attempt.update(finished_at=_utc_now(), status="failed")
        _touch(result, writer)
        return AttemptResult("failed", error=_error("FileNotFoundError", vendor.MISSING_BINARY))
    binary = str(Path(binary).resolve())
    result["runner"][vendor.RUNNER_KEY] = binary
    compacting = task["supervision"].get("compaction")
    if compacting:
        result["compactions"] = 0 if vendor.SHOWS_COMPACTIONS else None
    # AGENT_RUNNER_JOB tells user hooks, such as the chat-title reminder, that this
    # is a worker, not a chat with the user.
    environment = {
        **agent_vendors.scrub_env(os.environ),
        "AGENT_RUNNER_JOB": "1",
        **vendor.run_environment(
            task["supervision"]["context"]["hard_limit_tokens"], job_model=task["agent"]["model"],
            window=compacting["window_tokens"] if compacting else None,
        ),
    }
    chrome_bin = agent_vendors.default_chrome_bin(environment)
    if chrome_bin:
        environment["CHROME_BIN"] = chrome_bin
    context = task["supervision"]["context"]
    soft, hard = context["soft_limit_tokens"], context["hard_limit_tokens"]
    grace = float(context["checkpoint_grace_seconds"])
    output_schema = task["job"].get("output_schema")
    model = task["agent"]["model"]
    reader = _reader(task)
    cumulative = getattr(vendor, "CUMULATIVE_USAGE", False)
    steer = (READER_STOP_STEER if reader else CHECKPOINT_STEER) if vendor.STEERS else None

    def outcome(attempt: dict[str, Any], run: cli_supervisor.CliRun, structured: Any) -> AttemptResult:
        return _cli_outcome(attempt, run, structured, result, writer, signals, output_schema, reader)

    def run_attempt(
        attempt_number: int, carry: dict[str, Any] | None, scratch: str | None, private: str
    ) -> AttemptResult:
        attempt = _cli_attempt(result, attempt_number)

        def fail(kind: str, message: str) -> AttemptResult:
            attempt.update({"finished_at": attempt["finished_at"] or _utc_now(), "status": "failed"})
            _touch(result, writer)
            return AttemptResult("failed", error=_error(kind, message))

        def launch(worker_prompt: str, resume_session: str | None, wrapup: bool) -> tuple[list[str], str]:
            return vendor.job_launch(
                binary, task, configuration, schema=worker_schema(output_schema),
                instructions=_developer_instructions(task), worker_prompt=worker_prompt, scratch=scratch,
                private=private, resume_session=resume_session, wrapup=wrapup,
            )

        command, prompt = launch(
            _worker_prompt(task, attempt_number, carry),
            task["job"].get("resume_session") if attempt_number == 1 else None, False,
        )
        compaction.keep_task(task, _developer_instructions(task), prompt)
        # A CLI that takes no message while it runs is stopped at the soft limit, so that
        # its wrap-up turn has room.
        limits = (soft, hard, grace) if vendor.STEERS else (soft, soft, grace)
        try:
            run = _run_cli(
                command, task, environment, vendor, prompt, compaction.stop_steer(task, steer), limits, attempt, result,
                writer, signals, finish=compacting["finish_tokens"] if compacting else None,
            )
        except OSError as exc:
            return fail(type(exc).__name__, str(exc))
        report = vendor.job_result(run, model)
        baseline = task["job"].get("prior_session_usage") if attempt_number == 1 else None
        _record_usage(attempt, result, report, run, cumulative, baseline)
        if run.stopped != "context":
            if report["failure"]:
                if reader and run.stopped is None:
                    salvaged = _salvaged_output(vendor.stream_outputs(run.stdout), run.text, output_schema)
                    if salvaged is not None:
                        return outcome(attempt, run, salvaged)
                return fail(*report["failure"])
            return outcome(attempt, run, report["structured_output"])

        texts = [run.text]
        session = report["session"] or run.session
        if session:
            # A read-only job's wrap-up is always its last word: nothing continues it.
            last = reader or attempt_number == task["supervision"]["max_attempts"]
            command, prompt = launch(WRAPUP_LAST_STEER if last else WRAPUP_STEER, session, True)
            room = max(hard, run.context_peak + WRAPUP_EXTRA_TOKENS)
            window = room + compaction.ANSWER_MARGIN_TOKENS if compacting else None
            try:
                wrap = _run_cli(
                    command, task, {**environment, **vendor.run_environment(room, job_model=model, window=window)},
                    vendor, prompt, None, (room, room, grace), attempt, result, writer, signals,
                    deadline=time.monotonic() + WRAPUP_SECONDS,
                )
            except OSError as exc:
                return fail(type(exc).__name__, str(exc))
            attempt["wrapup"] = True
            wrap_report = vendor.job_result(wrap, model)
            _record_usage(attempt, result, wrap_report, wrap, cumulative, baseline)
            structured = wrap_report["structured_output"]
            if wrap.stopped == "signal" or (
                wrap.stopped is None and not wrap_report["failure"] and _valid_output(structured, output_schema)
            ):
                return outcome(attempt, wrap, structured)
            salvaged = _salvaged_output(vendor.stream_outputs(wrap.stdout), wrap.text, output_schema)
            if salvaged is not None:
                return outcome(attempt, wrap, salvaged)
            texts.append(wrap.text)

        handoff = cli_supervisor.handoff(vendor, run.stdout, "\n\n".join(text for text in texts if text.strip()))
        if task["permissions"]["sandbox_mode"] != "read_only":
            handoff["git_status"] = cli_supervisor.git_status(task["workspace"]["cwd"])
        attempt["status"] = "interrupted_for_context"
        if reader:
            attempt["checkpoint"] = handoff
            _touch(result, writer)
            return AttemptResult("context_exhausted", error=_error(
                "context_exhausted",
                f"{vendor.LABEL} read-only attempt stopped at its context limit and its wrap-up returned no output",
            ))
        if cli_supervisor.looping(carry, handoff):
            attempt["checkpoint"] = handoff
            _touch(result, writer)
            return AttemptResult("context_exhausted", error=_error(
                "context_exhausted",
                f"{vendor.LABEL} attempt {attempt_number} read mostly the files the attempt before it read "
                "and again stopped at its context limit without output; a fresh attempt would repeat it",
            ))
        attempt["checkpoint"] = cli_supervisor.merge_handoffs(carry, handoff)
        _touch(result, writer)
        return AttemptResult("rotate", carry=attempt["checkpoint"])

    with contextlib.ExitStack() as stack:
        scratch = None
        if task["permissions"]["sandbox_mode"] in ("workspace_write", "review_copy") or (compacting and not reader):
            scratch = str(Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="agent-job-scratch-"))).resolve())
        if compacting and not reader:
            # A worker saves no claims: its task and its notes go with its temporary files.
            task["job"]["notes_dir"] = scratch
        # Mode 0700, outside the worktree, the scratch and the run directory: the vendor's own files.
        private = stack.enter_context(tempfile.TemporaryDirectory(prefix="agent-job-private-"))
        return _execute_cli_attempts(task, lambda number, carry: run_attempt(number, carry, scratch, private))


def _canonical_worktree_root(cwd: str) -> Path:
    canonical_cwd = Path(cwd).resolve()
    try:
        completed = subprocess.run(
            ["git", "-C", str(canonical_cwd), "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
        root = Path(completed.stdout.strip()).resolve()
        if root.is_dir():
            return root
    except (OSError, subprocess.SubprocessError):
        pass
    return canonical_cwd


class WorktreeLock:
    def __init__(self, cwd: str) -> None:
        self.cwd = cwd
        self.handle: Any = None
        self.key_path: Path | None = None

    def acquire(self) -> bool:
        root = _canonical_worktree_root(self.cwd)
        digest = hashlib.sha256(os.fsencode(root)).hexdigest()
        lock_dir = Path(tempfile.gettempdir()) / "codex-agent-runner-locks"
        lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.key_path = lock_dir / f"{digest}.lock"
        self.handle = self.key_path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.handle.close()
            self.handle = None
            return False
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(f"pid={os.getpid()} cwd={root}\n")
        self.handle.flush()
        os.fsync(self.handle.fileno())
        return True

    def release(self) -> None:
        if self.handle is None:
            return
        with contextlib.suppress(OSError):
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        self.handle.close()
        self.handle = None

    def __enter__(self) -> "WorktreeLock":
        if not self.acquire():
            raise BlockingIOError("worktree is locked by another cooperating runner")
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()


@dataclass(frozen=True)
class InvocationResult:
    path: Path
    status: str


def _continue_invocation(
    task_path: Path,
    task_bytes: bytes | None,
    read_error: OSError | None,
    result_path: Path,
    result: dict[str, Any],
    writer: AtomicResultWriter,
    signal_state: SignalState,
) -> InvocationResult:
    if read_error is not None:
        _finalize(
            result,
            writer,
            "invalid_task",
            error=_error(type(read_error).__name__, str(read_error)),
        )
        return InvocationResult(result_path, "invalid_task")

    try:
        task = parse_task(task_bytes or b"", task_path)
    except TaskValidationError as exc:
        _finalize(result, writer, "invalid_task", error=_error("invalid_task", str(exc)))
        return InvocationResult(result_path, "invalid_task")

    result["task"]["job_id"] = task["job"]["id"]
    vendor = agent_vendors.get(agent_models.vendor_of(task["agent"]["model"]))
    configuration = vendor.job_configuration(task, task_path, _canonical_worktree_root(task["workspace"]["cwd"]))
    result["effective_configuration"] = {
        "workspace": {"cwd": task["workspace"]["cwd"]},
        "agent": {
            "model": task["agent"]["model"],
            "reasoning_effort": task["agent"]["reasoning_effort"],
            "developer_instructions": _developer_instructions(task),
        },
        "permissions": dict(task["permissions"]),
        "supervision": dict(task["supervision"]),
        vendor.NAME: configuration,
    }
    _touch(result, writer)

    lock: WorktreeLock | None = None
    if task["permissions"]["sandbox_mode"] != "read_only":
        lock = WorktreeLock(task["workspace"]["cwd"])
        try:
            acquired = lock.acquire()
        except OSError as exc:
            _finalize(result, writer, "failed", error=_error(type(exc).__name__, str(exc)))
            return InvocationResult(result_path, "failed")
        if not acquired:
            _finalize(
                result,
                writer,
                "worktree_locked",
                error=_error(
                    "worktree_locked", "another cooperating runner holds the worktree lock"
                ),
            )
            return InvocationResult(result_path, "worktree_locked")

    try:
        try:
            terminal = _execute(vendor, task, configuration, result, writer, signal_state)
        except KeyboardInterrupt:
            terminal = AttemptResult(
                "interrupted", error=_error("signal", "received KeyboardInterrupt")
            )
    finally:
        if lock is not None:
            lock.release()

    status = terminal.action
    if status not in TERMINAL_STATUSES:
        status = "failed"
        terminal.error = _error("runner", f"unexpected terminal action: {terminal.action}")
    _aggregate_usage(result)
    _finalize(
        result,
        writer,
        status,
        outcome=terminal.outcome,
        error=terminal.error,
    )
    return InvocationResult(result_path, status)


def run_invocation(
    task_argument: str,
    *,
    signals: SignalState | None = None,
) -> InvocationResult:
    """Run one task and return its unique result path and terminal status."""
    task_path = Path(os.path.abspath(os.path.expanduser(task_argument)))
    execution_id = _execution_id()
    result_path = task_path.parent / "results" / f"{execution_id}.yaml"
    task_bytes: bytes | None = None
    read_error: OSError | None = None
    try:
        task_bytes = task_path.read_bytes()
    except OSError as exc:
        read_error = exc
    task_sha256 = hashlib.sha256(task_bytes).hexdigest() if task_bytes is not None else None
    result = _initial_result(execution_id, task_path, task_sha256)
    writer = AtomicResultWriter(result_path)
    writer.write(result)
    signal_state = signals or SignalState()
    with _capture_signals(signal_state):
        return _continue_invocation(
            task_path,
            task_bytes,
            read_error,
            result_path,
            result,
            writer,
            signal_state,
        )


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-runner",
        description="Run exactly one immutable agent-task v2 YAML file in the foreground.",
    )
    parser.add_argument("task", help="path to one agent-task v2 YAML file")
    return parser


def _die_with_parent() -> None:
    if sys.platform != "linux":
        return
    ppid = os.getppid()
    with contextlib.suppress(OSError, AttributeError):
        ctypes.CDLL(None).prctl(1, int(signal.SIGTERM), 0, 0, 0)
    if os.getppid() != ppid:
        os.kill(os.getpid(), signal.SIGTERM)


def main(argv: list[str] | None = None) -> int:
    _die_with_parent()
    args = _argument_parser().parse_args(argv)
    try:
        invocation = run_invocation(args.task)
    except Exception as exc:
        print(f"agent-runner: unable to create/finalize result: {exc}", file=sys.stderr)
        return 3
    print(invocation.path.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
