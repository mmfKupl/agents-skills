#!/usr/bin/env python3
"""One-shot foreground runner for a single Claude Code or Antigravity agent task."""

from __future__ import annotations

import argparse
import contextlib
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


RUNNER_VERSION = "1.9.0"
HEARTBEAT_INTERVAL_SECONDS = 5.0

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

CHECKPOINT_STEER = """\
Stop new work now. Finish any operation that cannot safely be left half-applied, then
return the required structured output with status "checkpoint". Put durable progress,
important decisions, and exact continuation guidance in the structured fields.
"""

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


class TaskValidationError(ValueError):
    """Raised when a task is not a strict agent-task v2 document."""


class UniqueKeyLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate mapping keys."""


def _construct_unique_mapping(
    loader: UniqueKeyLoader, node: yaml.nodes.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in mapping
        except TypeError as exc:
            raise TaskValidationError("mapping keys must be scalar values") from exc
        if duplicate:
            raise TaskValidationError(f"duplicate YAML key: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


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
        root["job"], "job", {"id", "prompt"}, {"persist_session", "resume_session"}
    )
    _nonempty_string(job["id"], "job.id")
    _nonempty_string(job["prompt"], "job.prompt")
    if "persist_session" in job and not isinstance(job["persist_session"], bool):
        raise TaskValidationError("job.persist_session must be a boolean")
    if "resume_session" in job:
        _nonempty_string(job["resume_session"], "job.resume_session")

    workspace = _require_optional_mapping(
        root["workspace"], "workspace", {"cwd"}, {"read_dirs"}
    )
    cwd_text = _nonempty_string(workspace["cwd"], "workspace.cwd")
    cwd = Path(cwd_text)
    if not cwd.is_absolute():
        raise TaskValidationError("workspace.cwd must be absolute")
    if not cwd.is_dir():
        raise TaskValidationError("workspace.cwd must be an existing directory")
    read_dirs = workspace.get("read_dirs", [])
    if not isinstance(read_dirs, list):
        raise TaskValidationError("workspace.read_dirs must be a list")
    for index, item in enumerate(read_dirs):
        directory = Path(_nonempty_string(item, f"workspace.read_dirs[{index}]"))
        if not directory.is_absolute() or not directory.is_dir():
            raise TaskValidationError(
                f"workspace.read_dirs[{index}] must be an absolute existing directory"
            )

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

    permissions = _require_mapping(
        root["permissions"],
        "permissions",
        {"sandbox_mode", "approval_policy", "network_access"},
    )
    if permissions["sandbox_mode"] not in {
        "read_only",
        "workspace_write",
        "danger_full_access",
    }:
        raise TaskValidationError(
            "permissions.sandbox_mode must be read_only, workspace_write, or danger_full_access"
        )
    if permissions["approval_policy"] != "never":
        raise TaskValidationError("permissions.approval_policy must be 'never' in v2")
    if not isinstance(permissions["network_access"], bool):
        raise TaskValidationError("permissions.network_access must be a boolean")
    sandbox_mode = permissions["sandbox_mode"]
    network_access = permissions["network_access"]
    if sandbox_mode in {"read_only", "workspace_write"} and network_access:
        raise TaskValidationError(
            f"{sandbox_mode} with network_access=true is not supported"
        )
    if sandbox_mode == "danger_full_access" and not network_access:
        raise TaskValidationError(
            "danger_full_access cannot enforce network_access=false; set it to true explicitly"
        )

    supervision = _require_mapping(
        root["supervision"],
        "supervision",
        {"context", "max_attempts"},
    )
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


def validate_worker_output(value: Any) -> dict[str, Any]:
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
    output = _require_mapping(value, "worker output", required)
    if output["status"] not in {"completed", "checkpoint", "blocked"}:
        raise TaskValidationError("worker output status is invalid")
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
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temp_path = Path(handle.name)
                yaml.safe_dump(
                    result,
                    handle,
                    allow_unicode=True,
                    default_flow_style=False,
                    sort_keys=False,
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
            temp_path = None
            directory_fd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if temp_path is not None:
                with contextlib.suppress(FileNotFoundError):
                    temp_path.unlink()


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
    sections = [
        f"Assigned task (job {task['job']['id']}), attempt {attempt_number}:\n{prompt}",
        "Return only the required structured output object when done or blocked.",
    ]
    if carry is not None:
        sections.append(
            "A previous ephemeral worker stopped. Continue from only this structured handoff; "
            "do not infer or request its dialogue history:\n" + json.dumps(carry, ensure_ascii=False)
        )
    return "\n\n".join(sections)


def _developer_instructions(task: dict[str, Any]) -> str:
    custom = task["agent"].get("developer_instructions", "")
    if custom:
        return f"{custom.rstrip()}\n\n{FIXED_DEVELOPER_INSTRUCTIONS}"
    return FIXED_DEVELOPER_INSTRUCTIONS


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


def _fallback_carry(text: str) -> dict[str, Any]:
    return {
        "kind": "fallback_partial_agent_output",
        "text": text.strip(),
        "note": "The prior turn crossed a context boundary before a valid structured checkpoint.",
    }


def _run_cli(
    command: list[str],
    task: dict[str, Any],
    environment: dict[str, str],
    vendor: ModuleType,
    prompt: str,
    steer: str | None,
    attempt: dict[str, Any],
    result: dict[str, Any],
    writer: AtomicResultWriter,
    signals: SignalState,
) -> cli_supervisor.CliRun:
    """Run one attempt of a headless CLI under the job's context budget."""
    last_heartbeat = time.monotonic()

    def heartbeat() -> None:
        nonlocal last_heartbeat
        if time.monotonic() - last_heartbeat >= HEARTBEAT_INTERVAL_SECONDS:
            _touch(result, writer)
            last_heartbeat = time.monotonic()

    context = task["supervision"]["context"]
    attempt["status"] = "running"
    _touch(result, writer)
    run = cli_supervisor.supervise_cli(
        command, vendor=vendor, cwd=task["workspace"]["cwd"], env=environment, prompt=prompt,
        limits=(context["soft_limit_tokens"], context["hard_limit_tokens"],
                float(context["checkpoint_grace_seconds"])),
        steer=steer, signal_name=lambda: signals.triggered, heartbeat=heartbeat,
    )
    attempt.update(finished_at=_utc_now(), thread_id=run.session, context_peak_tokens=run.context_peak)
    _log_event(writer, run.stdout)
    return run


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
) -> AttemptResult:
    """The end of a CLI attempt once its result, if any, is read: a stop, a rotation, or the output."""
    if run.stopped == "signal":
        attempt["status"] = "interrupted"
        _touch(result, writer)
        return AttemptResult(
            "interrupted",
            error=_error("signal", f"received {signals.triggered or 'termination signal'}"),
        )
    if run.stopped == "context":
        attempt["status"] = "interrupted_for_context"
        attempt["checkpoint"] = _fallback_carry(run.text)
        _touch(result, writer)
        return AttemptResult("rotate", carry=attempt["checkpoint"])
    try:
        output = validate_worker_output(structured)
    except TaskValidationError as exc:
        attempt["status"] = "failed"
        _touch(result, writer)
        return AttemptResult("failed", error=_error("worker_turn", f"invalid structured worker output: {exc}"))
    attempt["status"] = output["status"]
    _touch(result, writer)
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
    # AGENT_RUNNER_JOB tells user hooks, such as the chat-title reminder, that this
    # is a worker, not a chat with the user.
    environment = {
        **agent_vendors.scrub_env(os.environ),
        "AGENT_RUNNER_JOB": "1",
        **vendor.run_environment(
            task["supervision"]["context"]["hard_limit_tokens"], job_model=task["agent"]["model"]
        ),
    }

    def run_attempt(attempt_number: int, carry: dict[str, Any] | None) -> AttemptResult:
        attempt = _cli_attempt(result, attempt_number)

        def fail(kind: str, message: str) -> AttemptResult:
            attempt.update({"finished_at": attempt["finished_at"] or _utc_now(), "status": "failed"})
            _touch(result, writer)
            return AttemptResult("failed", error=_error(kind, message))

        with contextlib.ExitStack() as stack:
            scratch = None
            if task["permissions"]["sandbox_mode"] == "workspace_write":
                scratch = stack.enter_context(tempfile.TemporaryDirectory(prefix="agent-job-scratch-"))
                scratch = str(Path(scratch).resolve())
            command, prompt = vendor.job_launch(
                binary, task, configuration,
                schema=WORKER_OUTPUT_SCHEMA,
                instructions=_developer_instructions(task),
                worker_prompt=_worker_prompt(task, attempt_number, carry),
                scratch=scratch,
                resume_session=task["job"].get("resume_session") if attempt_number == 1 else None,
            )
            try:
                run = _run_cli(
                    command, task, environment, vendor, prompt,
                    CHECKPOINT_STEER if vendor.STEERS else None, attempt, result, writer, signals,
                )
            except OSError as exc:
                return fail(type(exc).__name__, str(exc))
        report = vendor.job_result(run, task["agent"]["model"])
        usage = report["usage"] if report["usage"] is not None else run.usage
        if usage is not None:
            attempt["thread_id"] = report["session"] or attempt["thread_id"]
            attempt["token_usage"] = {"last": usage, "total": usage, "model_context_window": report["context_window"]}
            _aggregate_usage(result)
        if (
            run.stopped == "context" and not vendor.STEERS
            and task["permissions"]["sandbox_mode"] == "read_only" and not run.text.strip()
        ):
            # A CLI that takes no checkpoint request hands over only what it printed, and
            # a read-only job that printed nothing has nothing for a fresh attempt.
            attempt["status"] = "interrupted_for_context"
            attempt["checkpoint"] = _fallback_carry(run.text)
            _touch(result, writer)
            return AttemptResult("context_exhausted", error=_error(
                "context_exhausted", f"{vendor.LABEL} read-only job reached hard context limit with no handoff text",
            ))
        if report["failure"]:
            return fail(*report["failure"])
        return _cli_outcome(attempt, run, report["structured_output"], result, writer, signals)

    return _execute_cli_attempts(task, run_attempt)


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


def main(argv: list[str] | None = None) -> int:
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
