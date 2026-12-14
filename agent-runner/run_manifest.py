#!/usr/bin/env python3
"""Atomically register, reconcile, and finalize a develop-task run manifest."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import yaml

import agent_models
import agent_vendors
import main_chat
import vendor_gemini
from agent_models import RunnerError


RUN_STATUSES = {"running", "completed", "blocked", "needs_user_input", "stopped"}
FINAL_RUN_STATUSES = RUN_STATUSES - {"running"}
RESULT_STATUSES = {
    "running",
    "completed",
    "blocked",
    "needs_approval",
    "failed",
    "interrupted",
    "worktree_locked",
    "invalid_task",
    "context_exhausted",
}
ACTIVE_JOB_STATUSES = {"pending", "running"}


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
            raise RunnerError("mapping keys must be scalar values") from exc
        if duplicate:
            raise RunnerError(f"duplicate YAML key: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _mapping(
    value: Any,
    location: str,
    required: set[str],
    optional: set[str] | None = None,
) -> dict[str, Any]:
    optional = optional or set()
    if not isinstance(value, dict):
        raise RunnerError(f"{location} must be a mapping")
    if any(not isinstance(key, str) for key in value):
        raise RunnerError(f"{location} keys must be strings")
    unknown = sorted(set(value) - required - optional)
    if unknown:
        raise RunnerError(f"unknown {location} key(s): {', '.join(unknown)}")
    missing = sorted(required - set(value))
    if missing:
        raise RunnerError(f"missing {location} key(s): {', '.join(missing)}")
    return value


def _nonempty(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RunnerError(f"{location} must be a nonempty string")
    return value


def _absolute_path(value: Any, location: str) -> Path:
    path = Path(_nonempty(value, location))
    if not path.is_absolute():
        raise RunnerError(f"{location} must be absolute")
    return path


def _model_policy(run: dict[str, Any]) -> dict[str, Any]:
    value = run.get("model_policy")
    if value is None:
        return dict(agent_models.ADAPTIVE)
    return agent_models.validate_policy(_mapping(value, "run.model_policy", {"mode", "maximum_model"}), "run.model_policy")


def _requirements(run: dict[str, Any]) -> dict[str, Any]:
    value = run.get("requirements")
    if value is None:
        return {"revision": 1, "amendments": []}
    state = _mapping(value, "run.requirements", {"revision", "amendments"})
    amendments = state["amendments"]
    if not isinstance(amendments, list):
        raise RunnerError("run.requirements.amendments must be a list")
    if type(state["revision"]) is not int or state["revision"] != len(amendments) + 1:
        raise RunnerError("run.requirements.revision must equal amendment count + 1")
    fields = {"requirement_id", "before", "after", "source", "reason"}
    for index, raw_amendment in enumerate(amendments):
        location = f"run.requirements.amendments[{index}]"
        amendment = _mapping(raw_amendment, location, fields | {"revision"})
        if type(amendment["revision"]) is not int or amendment["revision"] != index + 2:
            raise RunnerError(f"{location}.revision must be {index + 2}")
        for field in fields:
            _nonempty(amendment[field], f"{location}.{field}")
    return state


def _load_yaml(path: Path, location: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RunnerError(f"cannot read {location} {path}: {exc}") from exc
    try:
        value = yaml.load(text, Loader=UniqueKeyLoader)
    except RunnerError:
        raise
    except yaml.YAMLError as exc:
        raise RunnerError(f"invalid YAML in {location} {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise RunnerError(f"{location} {path} must contain a mapping")
    return value


STOP_GRACE_SECONDS = 5.0
POLL_SECONDS = 0.1


def stream_message(vendor: str, text: str) -> str:
    """One user message in the stream-json input of the Claude or Antigravity CLI."""
    if vendor == "gemini":
        return json.dumps({"event": "user", "message": {"content": text}}) + "\n"
    return json.dumps({"type": "user", "message": {"role": "user", "content": text},
                       "parent_tool_use_id": None, "session_id": ""}) + "\n"


def stream_step(vendor: str, event: dict[str, Any]) -> tuple[int | None, str, str | None, bool]:
    """Read one stream-json event: the context of a model step, the text it wrote, the
    session it belongs to, and whether it is the run's result. The context is what the
    Codex engine measures: the step's whole input, cached or not, and its output."""
    if vendor == "gemini":
        if event.get("event") == "result":
            result = event.get("result") if isinstance(event.get("result"), dict) else {}
            return None, "", result.get("conversation_id"), True
        step = event.get("step_update") if isinstance(event.get("step_update"), dict) else {}
        context = vendor_gemini.usage(step["usage"])["total_tokens"] if isinstance(step.get("usage"), dict) else None
        text = step.get("text_delta") if isinstance(step.get("text_delta"), str) else ""
        return context, text, step.get("conversation_id") or event.get("conversation_id"), False
    session = event.get("session_id")
    if event.get("type") == "result":
        return None, "", session, True
    message = event.get("message")
    # A subagent's steps are its own context, not the session's.
    if event.get("type") != "assistant" or not isinstance(message, dict) or event.get("parent_tool_use_id"):
        return None, "", session, False
    usage = message.get("usage") if isinstance(message.get("usage"), dict) else {}

    def count(key: str) -> int:
        raw = usage.get(key)
        return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0

    context = sum(count(key) for key in (
        "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"))
    text = "\n".join(block["text"] for block in message.get("content") or []
                     if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str))
    return context or None, text, session, False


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


def _accumulate_step_usage(vendor: str, event: dict[str, Any], steps: dict[str, dict[str, int]]) -> None:
    """Record per-step token usage so an attempt stopped at hard limit does not report zero tokens."""
    if vendor == "gemini":
        step = event.get("step_update") if isinstance(event.get("step_update"), dict) else {}
        if isinstance(step.get("usage"), dict):
            raw_idx = step.get("step_index")
            key = str(raw_idx if raw_idx is not None else 0)
            steps[key] = vendor_gemini.usage(step["usage"])
        return
    message = event.get("message")
    if event.get("type") != "assistant" or not isinstance(message, dict) or event.get("parent_tool_use_id"):
        return
    raw = message.get("usage")
    if not isinstance(raw, dict):
        return

    def count(name: str) -> int:
        val = raw.get(name)
        return val if isinstance(val, int) and not isinstance(val, bool) else 0

    cached = count("cache_read_input_tokens")
    write = count("cache_creation_input_tokens")
    inp = count("input_tokens") + cached + write
    out = count("output_tokens")
    details = raw.get("output_tokens_details")
    reasoning = (
        details.get("thinking_tokens")
        if isinstance(details, dict) and isinstance(details.get("thinking_tokens"), int)
        else 0
    )
    key = str(message.get("id") or event.get("uuid") or len(steps))
    steps[key] = {
        "input_tokens": inp,
        "cached_input_tokens": cached,
        "cache_write_input_tokens": write,
        "output_tokens": out,
        "reasoning_output_tokens": reasoning,
        "total_tokens": inp + out,
    }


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
    command: list[str], *, vendor: str, cwd: str, env: dict[str, str] | None, prompt: str,
    limits: tuple[int, int, float], steer: str | None,
    signal_name: Any = lambda: None, heartbeat: Any = lambda: None, deadline: float | None = None,
) -> CliRun:
    """Run a Claude or Antigravity CLI in stream-json and watch its context as the Codex
    engine does. At the soft limit it sends `steer`, when the CLI takes a message while it
    runs; at the hard limit, or the grace after the steer, it stops the process. Claude
    reads further messages while it runs, so its input stays open until the result;
    Antigravity runs one turn per message after the previous one ends, so it gets only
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
        writer = threading.Thread(target=send, args=(stream_message(vendor, prompt), not keep_open), daemon=True)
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
                            _accumulate_step_usage(vendor, event, step_usages)
                            context, said, step_session, final = stream_step(vendor, event)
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
                                    send(stream_message(vendor, steer), False)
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
        text="".join(text) if vendor == "gemini" else "\n".join(text), steered=steered_at is not None,
        usage=_sum_step_usage(step_usages),
    )


def _validate_manifest(value: dict[str, Any], path: Path) -> dict[str, Any]:
    root = _mapping(value, "run manifest", {"kind", "schema_version", "run", "jobs"})
    if root["kind"] != "develop-task-run":
        raise RunnerError("run manifest kind must be 'develop-task-run'")
    if type(root["schema_version"]) is not int or root["schema_version"] != 1:
        raise RunnerError("run manifest schema_version must be integer 1")

    run = _mapping(
        root["run"],
        "run",
        {"id", "backend", "workspace", "status", "started_at", "finished_at"},
        # Runs made before the ceiling stopped being read from the chat carry the last two.
        {"model_policy", "main_chat", "requirements", "model_policy_source", "routing_matrix"},
    )
    _nonempty(run["id"], "run.id")
    if run["backend"] != "runner":
        raise RunnerError("run.backend must be 'runner'")
    _absolute_path(run["workspace"], "run.workspace")
    if run["status"] not in RUN_STATUSES:
        raise RunnerError(f"unsupported run.status: {run['status']!r}")
    _nonempty(run["started_at"], "run.started_at")
    if run["finished_at"] is not None and not isinstance(run["finished_at"], str):
        raise RunnerError("run.finished_at must be a string or null")
    policy = _model_policy(run)
    if run.get("main_chat") is not None:
        chat = _mapping(run["main_chat"], "run.main_chat", {"vendor", "session_id"})
        agent_vendors.get(_nonempty(chat["vendor"], "run.main_chat.vendor"))
        _nonempty(chat["session_id"], "run.main_chat.session_id")
    requirements = _requirements(run)

    jobs = root["jobs"]
    if not isinstance(jobs, list):
        raise RunnerError("jobs must be a list")
    seen: set[str] = set()
    required = {
        "id",
        "role",
        "contract_revision",
        "approved_by_preflight",
        "task_path",
        "result_path",
        "status",
        "model",
        "reasoning_effort",
    }
    optional = {
        "execution_id",
        "usage",
        "requested_model",
        "selected_model",
        "limited_by",
        "requirements_revision",
    }
    for index, raw_job in enumerate(jobs):
        job = _mapping(raw_job, f"jobs[{index}]", required, optional)
        job_id = _nonempty(job["id"], f"jobs[{index}].id")
        if job_id in seen:
            raise RunnerError(f"duplicate job id: {job_id}")
        seen.add(job_id)
        _nonempty(job["role"], f"jobs[{index}].role")
        revision = job["contract_revision"]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision <= 0:
            raise RunnerError(f"jobs[{index}].contract_revision must be a positive integer")
        if "requirements_revision" in job:
            requirements_revision = job["requirements_revision"]
            if (
                type(requirements_revision) is not int
                or not 1 <= requirements_revision <= requirements["revision"]
            ):
                raise RunnerError(
                    f"jobs[{index}].requirements_revision must name a recorded revision"
                )
        approval = job["approved_by_preflight"]
        if approval is not None and not isinstance(approval, str):
            raise RunnerError(f"jobs[{index}].approved_by_preflight must be a string or null")
        _absolute_path(job["task_path"], f"jobs[{index}].task_path")
        if job["result_path"] is not None:
            _absolute_path(job["result_path"], f"jobs[{index}].result_path")
        _nonempty(job["status"], f"jobs[{index}].status")
        model = _nonempty(job["model"], f"jobs[{index}].model")
        _nonempty(job["reasoning_effort"], f"jobs[{index}].reasoning_effort")
        selection_fields = {"requested_model", "selected_model", "limited_by"}
        present_selection_fields = selection_fields & set(job)
        if present_selection_fields and present_selection_fields != selection_fields:
            missing = sorted(selection_fields - present_selection_fields)
            raise RunnerError(
                f"jobs[{index}] model selection is missing: {', '.join(missing)}"
            )
        if present_selection_fields:
            requested_model = _nonempty(
                job["requested_model"], f"jobs[{index}].requested_model"
            )
            selected_model = _nonempty(
                job["selected_model"], f"jobs[{index}].selected_model"
            )
            expected_model, expected_limit = agent_models.cap(requested_model, policy)
            if selected_model != expected_model:
                raise RunnerError(
                    f"jobs[{index}].selected_model does not match run.model_policy"
                )
            if job["limited_by"] != expected_limit:
                raise RunnerError(
                    f"jobs[{index}].limited_by does not match run.model_policy"
                )
            if model != selected_model:
                raise RunnerError(
                    f"jobs[{index}].model must equal jobs[{index}].selected_model"
                )
        else:
            selected_model, _ = agent_models.cap(model, policy)
            if selected_model != model:
                raise RunnerError(f"jobs[{index}].model exceeds run.model_policy")
        if "execution_id" in job and job["execution_id"] is not None:
            _nonempty(job["execution_id"], f"jobs[{index}].execution_id")
        if "usage" in job and job["usage"] is not None and not isinstance(job["usage"], dict):
            raise RunnerError(f"jobs[{index}].usage must be a mapping or null")

    _ = path
    return root


def _validate_result(
    result: dict[str, Any], result_path: Path, task_path: Path, task_sha256: str, job_id: str
) -> tuple[str, str, dict[str, Any]]:
    root = _mapping(
        result,
        f"result {result_path}",
        {
            "kind",
            "schema_version",
            "execution",
            "task",
            "runner",
            "effective_configuration",
            "attempts",
            "usage",
            "outcome",
            "approval",
            "error",
        },
    )
    if root["kind"] != "agent-result" or root["schema_version"] != 1:
        raise RunnerError(f"result {result_path} is not agent-result schema v1")
    execution = root["execution"]
    task = root["task"]
    if not isinstance(execution, dict) or not isinstance(task, dict):
        raise RunnerError(f"result {result_path} has invalid execution or task metadata")
    execution_id = _nonempty(execution.get("id"), f"result {result_path} execution.id")
    status = execution.get("status")
    if status not in RESULT_STATUSES:
        raise RunnerError(f"result {result_path} has unsupported status {status!r}")
    recorded_task = _absolute_path(task.get("path"), f"result {result_path} task.path")
    if recorded_task.resolve() != task_path.resolve():
        raise RunnerError(f"result {result_path} points to a different task")
    if task.get("sha256") != task_sha256:
        raise RunnerError(f"result {result_path} task hash does not match immutable task.yaml")
    recorded_job_id = task.get("job_id")
    if status != "invalid_task" and recorded_job_id != job_id:
        raise RunnerError(f"result {result_path} job id does not match {job_id}")
    if status == "invalid_task" and recorded_job_id not in {None, job_id}:
        raise RunnerError(f"invalid-task result {result_path} belongs to another job")
    usage = root["usage"]
    if not isinstance(usage, dict):
        raise RunnerError(f"result {result_path} usage must be a mapping")
    return status, execution_id, usage


def _reconcile_document(document: dict[str, Any], manifest_path: Path) -> dict[str, Any]:
    manifest = _validate_manifest(document, manifest_path)
    for raw_job in manifest["jobs"]:
        job = raw_job
        task_path = Path(job["task_path"])
        try:
            task_bytes = task_path.read_bytes()
        except OSError as exc:
            raise RunnerError(f"cannot read immutable task {task_path}: {exc}") from exc
        result_dir = task_path.parent / "results"
        result_paths = sorted(path.resolve() for path in result_dir.glob("*.yaml"))
        if len(result_paths) > 1:
            raise RunnerError(
                f"job {job['id']} has {len(result_paths)} executions; "
                "create a new job directory per invocation"
            )
        if not result_paths:
            job.update(
                {
                    "result_path": None,
                    "status": "pending",
                    "execution_id": None,
                    "usage": None,
                }
            )
            continue
        result_path = result_paths[0]
        result = _load_yaml(result_path, "result")
        status, execution_id, usage = _validate_result(
            result,
            result_path,
            task_path,
            hashlib.sha256(task_bytes).hexdigest(),
            job["id"],
        )
        job.update(
            {
                "result_path": str(result_path),
                "status": status,
                "execution_id": execution_id,
                "usage": usage,
            }
        )
    return manifest


def _unregistered_task_paths(manifest: dict[str, Any], manifest_path: Path) -> list[Path]:
    registered = {Path(job["task_path"]).resolve() for job in manifest["jobs"]}
    jobs_dir = manifest_path.parent / "jobs"
    return sorted(
        task_path.resolve()
        for task_path in jobs_dir.glob("*/task.yaml")
        if task_path.resolve() not in registered
    )


def _validate_task_source(task_source_argument: str) -> tuple[bytes, dict[str, Any]]:
    source_path = Path(os.path.abspath(os.path.expanduser(task_source_argument)))
    try:
        task_bytes = source_path.read_bytes()
    except OSError as exc:
        raise RunnerError(f"cannot read task source {source_path}: {exc}") from exc

    from agent_runner import TaskValidationError, parse_task

    try:
        task = parse_task(task_bytes, source_path)
    except TaskValidationError as exc:
        raise RunnerError(f"invalid task source {source_path}: {exc}") from exc
    return task_bytes, task


def _create_immutable_task(job_dir: Path, task_bytes: bytes) -> Path:
    jobs_dir = job_dir.parent
    jobs_dir.mkdir(parents=True, exist_ok=True)
    if job_dir.exists():
        raise RunnerError(f"job directory already exists: {job_dir}")

    temporary_dir: Path | None = Path(
        tempfile.mkdtemp(prefix=f".{job_dir.name}.", dir=jobs_dir)
    )
    try:
        assert temporary_dir is not None
        temporary_task = temporary_dir / "task.yaml"
        with temporary_task.open("wb") as handle:
            handle.write(task_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_dir, job_dir)
        temporary_dir = None
        directory_fd = os.open(jobs_dir, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temporary_dir is not None:
            with contextlib.suppress(FileNotFoundError):
                (temporary_dir / "task.yaml").unlink()
            with contextlib.suppress(OSError):
                temporary_dir.rmdir()
    return job_dir / "task.yaml"


def _atomic_write(path: Path, document: dict[str, Any]) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            yaml.safe_dump(document, handle, allow_unicode=True, sort_keys=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temporary is not None:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()


@contextmanager
def _locked_manifest(path: Path) -> Iterator[dict[str, Any]]:
    if not path.is_absolute():
        raise RunnerError("run manifest path must be absolute")
    lock_path = path.with_name(f"{path.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        document = _load_yaml(path, "run manifest")
        yield document
        _atomic_write(path, document)


def _initial_policy(mode: str | None, maximum_model: str | None, main_model: str | None) -> dict[str, Any]:
    """The run's model ceiling, from what the caller asked for."""
    maximum = agent_models.model_id(maximum_model)
    mode = mode or ("explicit_ceiling" if maximum else "adaptive")
    if mode == "main_ceiling":
        main = agent_models.model_id(main_model) or main_chat.model_info()["model"]
        if maximum not in (None, main):
            raise RunnerError(f"--maximum-model {maximum} is not the main chat's model, {main}")
        maximum = main
    return agent_models.validate_policy({"mode": mode, "maximum_model": maximum})


def init_manifest(
    workspace_argument: str,
    mode: str | None = None,
    maximum_model: str | None = None,
    main_model: str | None = None,
) -> Path:
    workspace = _absolute_path(workspace_argument, "workspace").resolve()
    if not workspace.is_dir():
        raise RunnerError(f"workspace is not a directory: {workspace}")
    policy = _initial_policy(mode, maximum_model, main_model)
    chat = agent_vendors.session_id()
    run_dir = Path(tempfile.mkdtemp(prefix="codex-agent-run-")).resolve()
    path = run_dir / "run.yaml"
    document = {
        "kind": "develop-task-run",
        "schema_version": 1,
        "run": {
            "id": run_dir.name,
            "backend": "runner",
            "workspace": str(workspace),
            "status": "running",
            "started_at": _utc_now(),
            "finished_at": None,
            "model_policy": policy,
            # The chat that started the run, for its row in the usage table.
            "main_chat": {"vendor": chat[0], "session_id": chat[1]} if chat else None,
            "requirements": {"revision": 1, "amendments": []},
        },
        "jobs": [],
    }
    _atomic_write(path, document)
    return path


def reconcile_manifest(path_argument: str) -> Path:
    path = Path(os.path.abspath(os.path.expanduser(path_argument)))
    with _locked_manifest(path) as document:
        _reconcile_document(document, path)
    return path


def new_job_manifest(
    path_argument: str,
    task_source_argument: str,
    role: str,
    contract_revision: int,
    approved_by_preflight: str | None,
) -> Path:
    path = Path(os.path.abspath(os.path.expanduser(path_argument)))
    task_bytes, task = _validate_task_source(task_source_argument)
    role = _nonempty(role, "role")
    if (
        isinstance(contract_revision, bool)
        or not isinstance(contract_revision, int)
        or contract_revision <= 0
    ):
        raise RunnerError("contract revision must be a positive integer")
    if approved_by_preflight is not None:
        approved_by_preflight = _nonempty(
            approved_by_preflight, "approved_by_preflight"
        )

    job_id = task["job"]["id"]
    if job_id in {".", ".."} or Path(job_id).name != job_id:
        raise RunnerError("task job.id must be a safe job directory name")

    with _locked_manifest(path) as document:
        manifest = _reconcile_document(document, path)
        if manifest["run"]["status"] != "running":
            raise RunnerError("cannot add a job to a terminal run; resume it first")
        unregistered = _unregistered_task_paths(manifest, path)
        if unregistered:
            raise RunnerError(
                "cannot add a job while unregistered task files exist: "
                + ", ".join(str(item) for item in unregistered)
            )
        if any(job["id"] == job_id for job in manifest["jobs"]):
            raise RunnerError(f"duplicate job id: {job_id}")

        workspace = Path(task["workspace"]["cwd"]).resolve()
        run_workspace = Path(manifest["run"]["workspace"]).resolve()
        if workspace != run_workspace:
            raise RunnerError(
                f"task workspace {workspace} does not match run workspace {run_workspace}"
            )

        requested_model = task["agent"]["model"]
        selected_model, limited_by = agent_models.cap(requested_model, _model_policy(manifest["run"]))
        if selected_model != requested_model:
            task["agent"]["model"] = selected_model
            task_bytes = yaml.safe_dump(
                task, allow_unicode=True, sort_keys=False
            ).encode("utf-8")

        task_path = _create_immutable_task(path.parent / "jobs" / job_id, task_bytes)
        manifest["jobs"].append(
            {
                "id": job_id,
                "role": role,
                "contract_revision": contract_revision,
                "requirements_revision": _requirements(manifest["run"])["revision"],
                "approved_by_preflight": approved_by_preflight,
                "task_path": str(task_path.resolve()),
                "result_path": None,
                "status": "pending",
                "execution_id": None,
                "usage": None,
                "model": selected_model,
                "requested_model": requested_model,
                "selected_model": selected_model,
                "limited_by": limited_by,
                "reasoning_effort": task["agent"]["reasoning_effort"],
            }
        )
    return task_path.resolve()


def amend_requirement_manifest(
    path_argument: str,
    requirement_id: str,
    before: str,
    after: str,
    source: str,
    reason: str,
) -> Path:
    amendment: dict[str, Any] = {
        "requirement_id": _nonempty(requirement_id, "requirement_id"),
        "before": _nonempty(before, "before"),
        "after": _nonempty(after, "after"),
        "source": _nonempty(source, "source"),
        "reason": _nonempty(reason, "reason"),
    }
    path = Path(os.path.abspath(os.path.expanduser(path_argument)))
    with _locked_manifest(path) as document:
        manifest = _reconcile_document(document, path)
        if manifest["run"]["status"] != "running":
            raise RunnerError("cannot amend requirements of a terminal run; resume it first")
        state = _requirements(manifest["run"])
        state["revision"] += 1
        amendment["revision"] = state["revision"]
        state["amendments"].append(amendment)
        manifest["run"]["requirements"] = state
    return path


def finish_manifest(path_argument: str, status: str) -> Path:
    if status not in FINAL_RUN_STATUSES:
        raise RunnerError(f"unsupported final run status: {status}")
    path = Path(os.path.abspath(os.path.expanduser(path_argument)))
    with _locked_manifest(path) as document:
        manifest = _reconcile_document(document, path)
        unregistered = _unregistered_task_paths(manifest, path)
        if unregistered:
            raise RunnerError(
                "cannot finish run with unregistered task files: "
                + ", ".join(str(item) for item in unregistered)
            )
        active = [job["id"] for job in manifest["jobs"] if job["status"] in ACTIVE_JOB_STATUSES]
        if active:
            raise RunnerError(f"cannot finish run with active jobs: {', '.join(active)}")
        manifest["run"]["status"] = status
        manifest["run"]["finished_at"] = _utc_now()
    return path


def resume_manifest(path_argument: str) -> Path:
    path = Path(os.path.abspath(os.path.expanduser(path_argument)))
    with _locked_manifest(path) as document:
        manifest = _reconcile_document(document, path)
        manifest["run"]["status"] = "running"
        manifest["run"]["finished_at"] = None
    return path


VENDOR_CHOICES = ("auto", "home", "cross", *agent_vendors.NAMES)


def _vendor_argument(value: str) -> str:
    try:
        return agent_vendors.vendor_name(value)
    except RunnerError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-run-manifest",
        description=(
            "Initialize, register, amend, reconcile, and finalize "
            "one develop-task run.yaml."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    initialize = commands.add_parser("init", help="create a private run directory and its run.yaml")
    initialize.add_argument("--workspace", required=True, help="absolute worktree path")
    initialize.add_argument(
        "--mode", choices=sorted(agent_models.MODEL_POLICY_MODES),
        help="the model ceiling: adaptive is none (the default), main_ceiling is the main chat's "
             "model, explicit_ceiling is --maximum-model",
    )
    initialize.add_argument("--maximum-model", help="the ceiling; alone it means explicit_ceiling")
    initialize.add_argument(
        "--main-model", help="the main chat's model, when main_ceiling cannot read it from the transcript"
    )
    commands.add_parser("current-model", help="print the model the main chat runs on")
    new_job = commands.add_parser(
        "new-job", help="validate a task, create its job directory, and register it"
    )
    new_job.add_argument("run_manifest", help="absolute path to run.yaml")
    new_job.add_argument("task_source", help="path to the prepared agent-task v2 YAML")
    new_job.add_argument("--role", required=True, help="job role recorded in run.yaml")
    new_job.add_argument("--contract-revision", required=True, type=int)
    new_job.add_argument("--approved-by-preflight")
    amendment = commands.add_parser(
        "amend-requirement", help="record one explicitly approved developer amendment"
    )
    amendment.add_argument("run_manifest", help="absolute path to run.yaml")
    amendment.add_argument("requirement_id", help="stable ID from the source requirements")
    for field in ("before", "after", "source", "reason"):
        amendment.add_argument(f"--{field}", required=True)
    reconcile = commands.add_parser("reconcile", help="rebuild job execution fields")
    reconcile.add_argument("run_manifest", help="absolute path to run.yaml")
    finish = commands.add_parser("finish", help="reconcile and set a terminal run status")
    finish.add_argument("run_manifest", help="absolute path to run.yaml")
    finish.add_argument("status", choices=sorted(FINAL_RUN_STATUSES))
    resume = commands.add_parser("resume", help="reconcile and reopen a terminal run")
    resume.add_argument("run_manifest", help="absolute path to run.yaml")
    dispatch = commands.add_parser(
        "dispatch", help="route, build, register, run, and reconcile one job"
    )
    dispatch.add_argument("run_manifest", nargs="?", help="run.yaml; omit with --no-manifest")
    dispatch.add_argument("--role", required=True)
    dispatch.add_argument("--profile", required=True)
    dispatch.add_argument("--prompt-file", required=True, help="the job packet")
    dispatch.add_argument("--contract-revision", type=int)
    dispatch.add_argument("--approved-by-preflight")
    dispatch.add_argument("--slice", dest="slice_kind",
                          help="visual | prose | critical-combined | exceptional")
    dispatch.add_argument("--for", dest="gate", default="preflight",
                          choices=("preflight", "postflight", "review", "diagnosis"),
                          help="the phase a specialist serves")
    dispatch.add_argument("--lookup", nargs="?", const="medium", choices=("low", "medium", "high"),
                          help="bounded factual lookup on Haiku (default medium)")
    dispatch.add_argument("--runner", help="exact agent-runner path the user supplied")
    dispatch.add_argument("--vendor", default="auto", type=_vendor_argument, choices=VENDOR_CHOICES,
                          help="gemini is Antigravity")
    dispatch.add_argument("--model", help="override the routed model; needs --reason")
    dispatch.add_argument("--effort", help="override the routed effort; needs --reason")
    dispatch.add_argument("--reason")
    dispatch.add_argument("--job-id")
    dispatch.add_argument("--unrestricted", action="store_true",
                          help="full access for a writer, only when the user allowed it")
    dispatch.add_argument("--read-dir", dest="read_dirs", action="append",
                          help="a directory outside the worktree the job may read; repeatable")
    dispatch.add_argument("--include-diff", help="inject git diff (<base> against working tree + untracked, or <base>..<head>)")
    dispatch.add_argument("--requirements-file", help="inject source requirements file without copying through main")
    dispatch.add_argument("--attach-report", dest="attach_reports", action="append",
                          help="attach a prior job's report by job id or file path; repeatable")
    dispatch.add_argument("--ephemeral-copy", action="store_true",
                          help="run in an automatically created and cleaned disposable git worktree copy")
    dispatch.add_argument("--ref", help="git commit SHA or ref to check out in --ephemeral-copy")
    dispatch.add_argument("--resume-job", dest="resume_job",
                          help="resume a prior implementation-worker job's live session within the same revision when context < 200k")
    dispatch.add_argument("--print-report", action="store_true",
                          help="print the full report in stdout instead of truncating large reports")
    dispatch.add_argument("--respect-reserve", action="store_true",
                          help="fall back to home vendor when the target vendor has less than the reserve (15%%) left")
    dispatch.add_argument("--no-manifest", action="store_true")
    dispatch.add_argument("--workspace", help="worktree, with --no-manifest")
    dispatch.add_argument("--ceiling", help="model ceiling, with --no-manifest")
    routing = commands.add_parser("route", help="print the model and effort for one job")
    routing.add_argument("--role", required=True)
    routing.add_argument("--profile", required=True)
    routing.add_argument("--slice", dest="slice_kind")
    routing.add_argument("--for", dest="gate", default="preflight",
                         choices=("preflight", "postflight", "review", "diagnosis"))
    routing.add_argument("--lookup", nargs="?", const="medium", choices=("low", "medium", "high"))
    routing.add_argument("--ceiling", help="cap the model")
    routing.add_argument("--vendor", default="auto", type=_vendor_argument, choices=VENDOR_CHOICES,
                         help="gemini is Antigravity")
    routing.add_argument("--model", help="override the matrix model, with --effort and --reason")
    routing.add_argument("--effort", choices=("low", "medium", "high", "xhigh"))
    routing.add_argument("--reason", help="why this job overrides the matrix")
    usage = commands.add_parser("usage", help="print the agent usage table")
    usage.add_argument("run_manifest", help="absolute path to run.yaml")
    chat = commands.add_parser(
        "chat", help="start a full chat with the application's skills and connections, and record it"
    )
    chat.add_argument("--workspace", required=True, help="the repository folder the chat works in")
    chat.add_argument("--model", required=True, help="any accepted name, such as opus, haiku, or a full id")
    chat.add_argument("--effort", required=True, choices=("low", "medium", "high", "xhigh"))
    chat.add_argument("--prompt-file", required=True, help="the first message of the chat")
    chat.add_argument("--vendor", default="auto", type=_vendor_argument, choices=VENDOR_CHOICES,
                      help="home picks the caller's own vendor; auto follows the model's own name; cross picks the cross-review peer")
    chat.add_argument("--run-dir", help="where to keep the chat's record; a temporary folder by default")
    chat.add_argument("--name", help="a display name for the chat")
    chat.add_argument("--worktree", help="run in a worktree of its own with this name")
    chat.add_argument("--ref", help="git commit SHA or ref to check out when creating --worktree")
    chat.add_argument("--ephemeral-worktree", action="store_true",
                      help="create the worktree in Python without Claude --worktree and remove it on exit")
    chat.add_argument("--print-report", action="store_true",
                      help="print the full report in stdout instead of truncating large reports")
    chat.add_argument("--respect-reserve", action="store_true",
                      help="skip starting when the target vendor has less than the reserve (15%%) of its usage limit left")
    chat.add_argument("--ignore-reserve", action="store_true",
                      help="start even if `--vendor cross` targets a vendor below the usage reserve")
    chat.add_argument("--unrestricted", action="store_true",
                      help="no approvals and no sandbox, only when the user allowed it; the same as --access full")
    chat.add_argument("--access", choices=("full", "no_writes", "notes", "message"),
                      help="what a chat that nobody approves may do; see run_chat.ACCESS")
    chat.add_argument("--timeout-minutes", type=float, default=180.0)
    chat.add_argument("--profile", default="deep", choices=("fast", "standard", "deep", "critical", "exceptional"),
                      help="the context budget of each turn, as for a job of this profile")
    chat_resume = commands.add_parser("chat-resume", help="send the next message to a recorded chat")
    chat_resume.add_argument("run_dir", help="the folder a chat command printed")
    chat_resume.add_argument("--prompt-file", required=True, help="the next message")
    chat_resume.add_argument("--timeout-minutes", type=float, default=180.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _argument_parser().parse_args(argv)
    try:
        if args.command == "init":
            output = str(init_manifest(args.workspace, args.mode, args.maximum_model, args.main_model))
        elif args.command == "current-model":
            output = str(main_chat.model_info()["model"])
        elif args.command == "new-job":
            path = new_job_manifest(
                args.run_manifest,
                args.task_source,
                args.role,
                args.contract_revision,
                args.approved_by_preflight,
            )
            output = str(path.resolve())
        elif args.command == "reconcile":
            path = reconcile_manifest(args.run_manifest)
            output = str(path.resolve())
        elif args.command == "amend-requirement":
            path = amend_requirement_manifest(
                args.run_manifest,
                args.requirement_id,
                args.before,
                args.after,
                args.source,
                args.reason,
            )
            output = str(path.resolve())
        elif args.command == "dispatch":
            import run_dispatch

            if bool(args.run_manifest) == args.no_manifest:
                raise RunnerError("pass run.yaml, or --no-manifest, not both")
            code, output = run_dispatch.dispatch(
                role=args.role, profile=args.profile, prompt_file=args.prompt_file,
                run_manifest=args.run_manifest, workspace=args.workspace,
                ceiling=args.ceiling, contract_revision=args.contract_revision,
                approved_by_preflight=args.approved_by_preflight,
                slice_kind=args.slice_kind, gate=args.gate, lookup=args.lookup,
                vendor=args.vendor, model=args.model, effort=args.effort,
                reason=args.reason, job_id=args.job_id, unrestricted=args.unrestricted,
                runner=args.runner, read_dirs=args.read_dirs,
                include_diff=args.include_diff, requirements_file=args.requirements_file,
                attach_reports=args.attach_reports, ephemeral_copy=args.ephemeral_copy,
                ref=args.ref, resume_job=args.resume_job,
                print_report=args.print_report, respect_reserve=args.respect_reserve,
            )
            print(output, end="")
            return code
        elif args.command == "route":
            import run_dispatch

            if (args.model or args.effort) and not (args.model and args.effort and args.reason):
                raise RunnerError("--model and --effort need each other and a --reason")
            vendor = run_dispatch.target_vendor(args.role, args.gate, args.vendor)
            if args.model:
                override_model = agent_models.model_id(args.model)
                selected = run_dispatch.capped(agent_models.peer(override_model, vendor), args.ceiling)
                effort = args.effort
                rule = f"override: {args.reason}"
            else:
                model, effort, rule = run_dispatch.route(
                    args.role, args.profile, slice_kind=args.slice_kind, gate=args.gate,
                    lookup=args.lookup,
                )
                model, effort, rule = run_dispatch.resolve(
                    model, effort, rule, vendor, agent_models.ceiling_policy(args.ceiling)
                )
                selected = run_dispatch.capped(model, args.ceiling)
            output = f"{selected} {effort} ({rule}; {vendor} vendor)"
        elif args.command == "usage":
            import run_dispatch

            output = run_dispatch.usage_table(args.run_manifest)
        elif args.command in ("chat", "chat-resume"):
            import run_chat

            if args.command == "chat":
                code, output = run_chat.start(
                    workspace=args.workspace, model=args.model, effort=args.effort,
                    prompt_file=args.prompt_file, vendor=args.vendor, run_dir=args.run_dir,
                    name=args.name, worktree=args.worktree, ref=args.ref, unrestricted=args.unrestricted,
                    access=args.access, timeout_minutes=args.timeout_minutes, profile=args.profile,
                    ephemeral_worktree=args.ephemeral_worktree, print_report=args.print_report,
                    respect_reserve=args.respect_reserve, ignore_reserve=args.ignore_reserve,
                )
            else:
                code, output = run_chat.resume(
                    run_dir=args.run_dir, prompt_file=args.prompt_file,
                    timeout_minutes=args.timeout_minutes,
                )
            print(output, end="")
            return code
        elif args.command == "finish":
            path = finish_manifest(args.run_manifest, args.status)
            import run_dispatch

            # The closing table comes with the call that closes the run: one call, not three.
            output = f"{path.resolve()}\n\n{run_dispatch.usage_table(str(path))}"
        else:
            path = resume_manifest(args.run_manifest)
            output = str(path.resolve())
    except (RunnerError, OSError) as exc:
        print(f"agent-run-manifest: {exc}", file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
