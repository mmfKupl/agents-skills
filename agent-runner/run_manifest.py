#!/usr/bin/env python3
"""Atomically register, reconcile, and finalize a develop-task run manifest."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import glob
import hashlib
import json
import os
import queue
import re
import shutil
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
MODEL_ORDER = (
    "gpt-6-luna",
    "gpt-6.1-terra",
    "gpt-6-sol",
    "gpt-6.1-sol",
    "gpt-6.2-sol",
    "gpt-6-astra",
    "gpt-6.2-astra",
)
# Claude models share the rank of their GPT peer, so one ceiling covers both
# vendors. A capped job keeps its vendor.
CLAUDE_MODEL_PEERS = {
    "claude-haiku-5-5": "gpt-6-luna",
    "claude-sonnet-5-5": "gpt-6.1-terra",
    "claude-opus-5-5": "gpt-6.2-sol",
    "claude-fable-5-2": "gpt-6.2-astra",
}
# Earlier Claude models keep their rank so `M` and older runs still resolve; new jobs use the peers.
PREVIOUS_CLAUDE_MODELS = {"claude-fable-5-1": "gpt-6.2-astra"}
# The Antigravity peer of each Claude model, at the job's effort (modelmenu.dev, Nov 2026).
# Antigravity has no fourth tier, so Fable shares Opus's peer. Hydrogen is close to Sonnet
# on code and agent benchmarks and the cheapest Gemini model. Carbon is nobody's peer: it
# burns the Gemini quota several times faster. It still runs when a job names it.
GEMINI_MODEL_PEERS = {
    "claude-haiku-5-5": "gemini-4-hydrogen",
    "claude-sonnet-5-5": "gemini-4-hydrogen",
    "claude-opus-5-5": "gemini-4-neon",
    "claude-fable-5-2": "gemini-4-neon",
}
# Back from Antigravity to Claude, weakest first. An Antigravity model has the rank of
# this Claude peer, so the same ceiling covers it too.
GEMINI_MODELS = {
    "gemini-4-hydrogen": "claude-haiku-5-5",
    "gemini-4-carbon": "claude-sonnet-5-5",
    "gemini-4-neon": "claude-opus-5-5",
}
MODEL_RANK = {model: rank for rank, model in enumerate(MODEL_ORDER)}
MODEL_RANK.update(
    {model: MODEL_RANK[peer] for model, peer in {**PREVIOUS_CLAUDE_MODELS, **CLAUDE_MODEL_PEERS}.items()}
)
MODEL_RANK.update({model: MODEL_RANK[peer] for model, peer in GEMINI_MODELS.items()})
LEGACY_MODELS = {"gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol"}
MODEL_POLICY_MODES = {"adaptive", "explicit_ceiling", "main_ceiling"}
DEVELOP_TASK_INVOCATION = re.compile(
    r"(?<![\w/.-])(?:\[\$?develop-task\]\([^\n)]*\)|\$?develop-task)(?![\w/-])"
)
TIER_MODELS = {
    "t1": "claude-haiku-5-5",
    "t2": "claude-sonnet-5-5",
    "t3": "claude-opus-5-5",
    "t4": "claude-fable-5-2",
}
VENDOR_SESSION_VARS = (
    "CODEX_THREAD_ID",
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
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


def scrub_vendor_env(env: dict[str, str] | os._Environ[str]) -> dict[str, str]:
    """Return a copy of `env` without parent chat/agent session variables so a spawned
    child CLI cannot misdetect `home_vendor()` or overwrite the parent's ticket record."""
    cleaned = {key: value for key, value in env.items() if key not in VENDOR_SESSION_VARS}
    current_path = cleaned.get("PATH", "")
    path_entries = [item for item in current_path.split(os.pathsep) if item]
    if "/usr/bin" in path_entries:
        local_root = Path.home() / ".local"
        node_bins = sorted((str(p) for p in local_root.glob("node-v*/bin") if (p / "node").is_file()), reverse=True)
        if node_bins and node_bins[0] not in path_entries:
            path_entries = [node_bins[0], *path_entries]
            current_path = os.pathsep.join(path_entries)
            cleaned["PATH"] = current_path
    path_prefix = cleaned.get("AGENT_RUNNER_PATH_PREFIX")
    if path_prefix:
        cleaned["PATH"] = f"{path_prefix}{os.pathsep}{cleaned.get('PATH', '')}".rstrip(os.pathsep)
    return cleaned


class ManifestError(ValueError):
    """Raised when a run manifest or linked result violates schema v1."""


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
            raise ManifestError("mapping keys must be scalar values") from exc
        if duplicate:
            raise ManifestError(f"duplicate YAML key: {key!r}")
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
        raise ManifestError(f"{location} must be a mapping")
    if any(not isinstance(key, str) for key in value):
        raise ManifestError(f"{location} keys must be strings")
    unknown = sorted(set(value) - required - optional)
    if unknown:
        raise ManifestError(f"unknown {location} key(s): {', '.join(unknown)}")
    missing = sorted(required - set(value))
    if missing:
        raise ManifestError(f"missing {location} key(s): {', '.join(missing)}")
    return value


def _nonempty(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{location} must be a nonempty string")
    return value


def _absolute_path(value: Any, location: str) -> Path:
    path = Path(_nonempty(value, location))
    if not path.is_absolute():
        raise ManifestError(f"{location} must be absolute")
    return path


def _validate_model_policy(
    value: Any, location: str, *, allow_historical: bool = False
) -> dict[str, Any]:
    policy = _mapping(value, location, {"mode", "maximum_model"})
    mode = policy["mode"]
    if mode not in MODEL_POLICY_MODES:
        raise ManifestError(f"unsupported {location}.mode: {mode!r}")
    maximum_model = policy["maximum_model"]
    if mode == "adaptive":
        if maximum_model is not None:
            raise ManifestError(f"{location}.maximum_model must be null in adaptive mode")
    elif maximum_model not in (set(MODEL_RANK) | (LEGACY_MODELS if allow_historical else set())):
        supported = ", ".join((*MODEL_ORDER, *CLAUDE_MODEL_PEERS, *GEMINI_MODELS))
        raise ManifestError(
            f"{location}.maximum_model must be one of {supported} in {mode} mode"
        )
    return policy


def _model_policy(run: dict[str, Any]) -> dict[str, Any]:
    value = run.get("model_policy")
    if value is None:
        return {"mode": "adaptive", "maximum_model": None}
    return _validate_model_policy(value, "run.model_policy", allow_historical=True)


def _requirements(run: dict[str, Any]) -> dict[str, Any]:
    value = run.get("requirements")
    if value is None:
        return {"revision": 1, "amendments": []}
    state = _mapping(value, "run.requirements", {"revision", "amendments"})
    amendments = state["amendments"]
    if not isinstance(amendments, list):
        raise ManifestError("run.requirements.amendments must be a list")
    if type(state["revision"]) is not int or state["revision"] != len(amendments) + 1:
        raise ManifestError("run.requirements.revision must equal amendment count + 1")
    fields = {"requirement_id", "before", "after", "source", "reason"}
    for index, raw_amendment in enumerate(amendments):
        location = f"run.requirements.amendments[{index}]"
        amendment = _mapping(raw_amendment, location, fields | {"revision"})
        if type(amendment["revision"]) is not int or amendment["revision"] != index + 2:
            raise ManifestError(f"{location}.revision must be {index + 2}")
        for field in fields:
            _nonempty(amendment[field], f"{location}.{field}")
    return state


def _select_model(
    requested_model: str, policy: dict[str, Any], *, allow_historical: bool = False
) -> tuple[str, str | None]:
    requested_model = _nonempty(requested_model, "requested model")
    mode = policy["mode"]
    if requested_model not in MODEL_RANK and not allow_historical:
        raise ManifestError(f"unsupported requested model for a new job: {requested_model!r}")
    if mode == "adaptive":
        return requested_model, None
    maximum_model = policy["maximum_model"]
    if maximum_model not in MODEL_RANK and not allow_historical:
        raise ManifestError(f"legacy model ceiling cannot dispatch a new job: {maximum_model!r}")
    if allow_historical and (requested_model not in MODEL_RANK or maximum_model not in MODEL_RANK):
        historical_order = ("gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol", "gpt-6-astra")
        if requested_model in historical_order and maximum_model in historical_order:
            if historical_order.index(requested_model) > historical_order.index(maximum_model):
                return maximum_model, mode
            return requested_model, None
        raise ManifestError("cannot validate historical model selection")
    ceiling_rank = (
        MODEL_RANK["claude-sonnet-5-5"]
        if maximum_model == "gemini-4-hydrogen"
        else MODEL_RANK[maximum_model]
    )
    if MODEL_RANK[requested_model] > ceiling_rank:
        vendor_models = next(
            (models for models in (CLAUDE_MODEL_PEERS, GEMINI_MODELS) if requested_model in models),
            MODEL_ORDER,
        )
        # Carbon burns the Gemini quota, so a cap picks it only when the ceiling names it.
        allowed = [model for model in vendor_models if MODEL_RANK[model] <= ceiling_rank
                   and (model != "gemini-4-carbon" or maximum_model == model)]
        return max(allowed, key=MODEL_RANK.__getitem__), mode
    return requested_model, None


def _load_yaml(path: Path, location: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestError(f"cannot read {location} {path}: {exc}") from exc
    try:
        value = yaml.load(text, Loader=UniqueKeyLoader)
    except ManifestError:
        raise
    except yaml.YAMLError as exc:
        raise ManifestError(f"invalid YAML in {location} {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ManifestError(f"{location} {path} must contain a mapping")
    return value


def _rollout_paths(thread_id: str, codex_home: Path | None = None) -> list[Path]:
    if codex_home is None:
        configured_home = os.environ.get("CODEX_HOME")
        codex_home = (
            Path(configured_home).expanduser()
            if configured_home
            else Path.home() / ".codex"
        )
    sessions_dir = codex_home / "sessions"
    candidates = sorted(
        path
        for path in sessions_dir.rglob("*.jsonl")
        if thread_id in path.name
    )
    if not candidates:
        raise ManifestError(
            f"cannot find rollout for CODEX_THREAD_ID {thread_id!r} "
            f"under {sessions_dir}"
        )
    return candidates


def _claude_transcript(session_id: str) -> Path | None:
    configured_home = os.environ.get("CLAUDE_CONFIG_DIR")
    home = Path(configured_home).expanduser() if configured_home else Path.home() / ".claude"
    matches = sorted((home / "projects").glob(f"*/{glob.escape(session_id)}.jsonl"))
    return matches[0] if matches else None


def _antigravity_roots() -> list[Path]:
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


def _antigravity_transcript(conversation_id: str) -> Path | None:
    if not conversation_id:
        return None
    for root in _antigravity_roots():
        logs = root / "brain" / conversation_id / ".system_generated" / "logs"
        for filename in ("transcript_full.jsonl", "transcript.jsonl"):
            candidate = logs / filename
            if candidate.is_file():
                return candidate
    return None


def _antigravity_entries(path: Path) -> Iterator[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise ManifestError(f"cannot read transcript {path}: {exc}") from exc
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            yield entry


_ANTIGRAVITY_EFFORT_SUFFIX = re.compile(r"-(none|low|medium|high|xhigh|max)$")


def _antigravity_raw_model(entry: dict[str, Any]) -> tuple[str, str, str | None] | None:
    if entry.get("type") != "PLANNER_RESPONSE":
        return None
    raw = entry.get("model")
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip()
    effort_match = _ANTIGRAVITY_EFFORT_SUFFIX.search(cleaned.lower())
    effort = effort_match.group(1) if effort_match else None
    normalized = _model_id(cleaned)
    if normalized in GEMINI_MODELS or normalized in CLAUDE_MODEL_PEERS or normalized in MODEL_ORDER:
        return normalized, cleaned, effort
    return None


def _antigravity_model(entry: dict[str, Any]) -> str | None:
    found = _antigravity_raw_model(entry)
    return found[0] if found else None


def _antigravity_user_text(entry: dict[str, Any]) -> str:
    if entry.get("type") != "USER_INPUT" or entry.get("source") not in (None, "USER_EXPLICIT"):
        return ""
    content = entry.get("content")
    if not isinstance(content, str):
        return ""
    match = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", content, re.DOTALL)
    if match:
        content = match.group(1)
    return re.sub(r"(?<![\w/.-])/develop-task(?![\w/-])", "$develop-task", content)


def _antigravity_invocation(
    conversation_id: str, path: Path, source: dict[str, Any] | None
) -> Invocation:
    selected: Invocation | None = None
    selected_model: str | None = None
    awaiting_model = False
    fallback: Invocation | None = None
    fallback_model: str | None = None
    fallback_awaiting = False
    last_seen_model: str | None = None
    has_explicit_dev_call = False
    for index, entry in enumerate(_antigravity_entries(path)):
        model = _antigravity_model(entry)
        if model:
            last_seen_model = model
            if awaiting_model and selected_model is None:
                selected_model = model
            if fallback_awaiting and fallback_model is None:
                fallback_model = model
        message = _antigravity_user_text(entry)
        if not message.strip():
            continue
        is_dev_call = bool(DEVELOP_TASK_INVOCATION.search(_invocation_text(message)))
        if is_dev_call:
            has_explicit_dev_call = True
        turn_id = str(entry.get("step_index") if entry.get("step_index") is not None else index)
        candidate = Invocation(conversation_id, turn_id, message, None)
        if source is not None:
            if candidate.source == source:
                selected, selected_model, awaiting_model = candidate, None, True
            continue
        if is_dev_call:
            selected, selected_model, awaiting_model = candidate, None, True
        else:
            fallback, fallback_model, fallback_awaiting = candidate, None, True
    if selected is not None:
        if source is not None and has_explicit_dev_call and not DEVELOP_TASK_INVOCATION.search(_invocation_text(selected.message)):
            raise ManifestError("source does not reference a develop-task invocation even though the transcript contains one")
        return Invocation(conversation_id, selected.turn_id, selected.message, selected_model or last_seen_model)
    if source is None and fallback is not None:
        return Invocation(conversation_id, fallback.turn_id, fallback.message, fallback_model or last_seen_model)
    raise ManifestError("cannot find a user invocation in the Antigravity transcript")


def _not_claude_session() -> bool:
    # Codex has a rollout and Antigravity has no Claude transcript.
    return bool(os.environ.get("CODEX_THREAD_ID") or os.environ.get("ANTIGRAVITY_CONVERSATION_ID"))


def _antigravity_session() -> bool:
    return os.environ.get("ANTIGRAVITY_AGENT") == "1" or bool(os.environ.get("ANTIGRAVITY_CONVERSATION_ID"))


def _session_id() -> str:
    return _nonempty(
        os.environ.get("CODEX_THREAD_ID")
        or os.environ.get("CLAUDE_CODE_SESSION_ID")
        or os.environ.get("ANTIGRAVITY_CONVERSATION_ID"),
        "CODEX_THREAD_ID / CLAUDE_CODE_SESSION_ID / ANTIGRAVITY_CONVERSATION_ID",
    )


def _claude_entries(path: Path) -> Iterator[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ManifestError(f"cannot read transcript {path}: {exc}") from exc
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and not entry.get("isSidechain"):
            yield entry


def _claude_model(entry: dict[str, Any]) -> str | None:
    message = entry.get("message")
    model = message.get("model") if isinstance(message, dict) else None
    if entry.get("type") != "assistant" or not isinstance(model, str):
        return None
    return None if model.startswith("<") else model


def _claude_user_text(entry: dict[str, Any]) -> str:
    """Return a real user message with slash commands in the skill's $ spelling."""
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
        content = f"${command[1]} {arguments[1] if arguments else ''}".rstrip()
    return re.sub(r"(?<![\w/.-])/develop-task(?![\w/-])", "$develop-task", content)


def _claude_invocation(session_id: str, path: Path, source: dict[str, Any] | None) -> Invocation:
    selected: Invocation | None = None
    selected_model: str | None = None
    awaiting_model = False
    fallback: Invocation | None = None
    fallback_model: str | None = None
    fallback_awaiting = False
    has_explicit_dev_call = False
    for entry in _claude_entries(path):
        model = _claude_model(entry)
        if model:
            if awaiting_model and selected_model is None:
                selected_model = model
            if fallback_awaiting and fallback_model is None:
                fallback_model = model
        message = _claude_user_text(entry)
        if not message.strip():
            continue
        is_dev_call = bool(DEVELOP_TASK_INVOCATION.search(_invocation_text(message)))
        if is_dev_call:
            has_explicit_dev_call = True
        candidate = Invocation(session_id, _nonempty(entry.get("uuid"), "message uuid"), message, None)
        if source is not None:
            if candidate.source == source:
                selected, selected_model, awaiting_model = candidate, None, True
            continue
        if is_dev_call:
            selected, selected_model, awaiting_model = candidate, None, True
        else:
            fallback, fallback_model, fallback_awaiting = candidate, None, True
    if selected is not None:
        if source is not None and has_explicit_dev_call and not DEVELOP_TASK_INVOCATION.search(_invocation_text(selected.message)):
            raise ManifestError("source does not reference a develop-task invocation even though the transcript contains one")
        return Invocation(session_id, selected.turn_id, selected.message, selected_model)
    if source is None and fallback is not None:
        return Invocation(session_id, fallback.turn_id, fallback.message, fallback_model)
    raise ManifestError("cannot find a user invocation in the Claude transcript")


def _rollout_items(path: Path) -> Iterator[dict[str, Any]]:
    try:
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict) and isinstance(item.get("payload"), dict):
                    yield item
    except OSError as exc:
        raise ManifestError(f"cannot read rollout {path}: {exc}") from exc


def _recorded_model(item: dict[str, Any]) -> str | None:
    payload = item["payload"]
    candidate: Any = None
    if item.get("type") == "turn_context":
        candidate = payload.get("model")
    elif (
        item.get("type") == "event_msg"
        and payload.get("type") == "thread_settings_applied"
    ):
        settings = payload.get("thread_settings")
        if isinstance(settings, dict):
            candidate = settings.get("model")
    elif item.get("type") == "world_state":
        state = payload.get("state")
        if isinstance(state, dict):
            candidate = state.get("model")
    return candidate if isinstance(candidate, str) and candidate.strip() else None


def resolve_main_model_info(
    thread_id: str | None = None, codex_home: Path | None = None
) -> dict[str, Any]:
    """Return normalized model ID, raw model slug, optional effort, and vendor for the active chat."""
    thread_id = thread_id or _session_id()
    agy_transcript = _antigravity_transcript(thread_id) if _antigravity_session() or not os.environ.get("CODEX_THREAD_ID") else None
    if agy_transcript is not None:
        models = [m for m in map(_antigravity_raw_model, _antigravity_entries(agy_transcript)) if m]
        if not models:
            raise ManifestError("the Antigravity transcript does not record the current model")
        normalized, raw, effort = models[-1]
        return {"vendor": "gemini", "model": normalized, "raw_model": raw, "effort": effort}
    transcript = None if _not_claude_session() else _claude_transcript(thread_id)
    if transcript is not None:
        models = [m for m in map(_claude_model, _claude_entries(transcript)) if m]
        if not models:
            raise ManifestError("the Claude transcript does not record the current model")
        raw = models[-1]
        return {"vendor": "claude", "model": _model_id(raw) or raw, "raw_model": raw, "effort": None}
    paths = _rollout_paths(thread_id, codex_home)
    model = None
    effort = None
    model_order: tuple[str, int, int] | None = None
    for path_index, path in enumerate(paths):
        for item_index, item in enumerate(_rollout_items(path)):
            candidate = _recorded_model(item)
            if candidate is None:
                continue
            timestamp = item.get("timestamp")
            order = (
                timestamp if isinstance(timestamp, str) else "",
                path_index,
                item_index,
            )
            if model_order is None or order > model_order:
                model = candidate
                payload = item.get("payload") or {}
                raw_effort = (
                    payload.get("effort")
                    or (payload.get("thread_settings") or {}).get("reasoning_effort")
                    or (payload.get("state") or {}).get("reasoning_effort")
                )
                effort = str(raw_effort).strip().lower() if isinstance(raw_effort, str) and raw_effort.strip() else None
                model_order = order
    if model is None:
        raise ManifestError("matching rollouts do not record the current model")
    return {"vendor": "codex", "model": _model_id(model) or model, "raw_model": model, "effort": effort}


def resolve_main_model(
    thread_id: str | None = None, codex_home: Path | None = None
) -> str:
    return str(resolve_main_model_info(thread_id=thread_id, codex_home=codex_home)["model"])


def _invocation_text(message: str) -> str:
    # Skill/context injections and quoted examples are not user invocations.
    if message.lstrip().startswith(
        ("<skill>", "<environment_context>", "<recommended_plugins>", "# AGENTS.md")
    ):
        return ""
    if "<response-annotations>" in message:
        message = message.partition("## My request:")[2]
    lines = []
    fence = None
    for line in message.splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            continue
        if fence is None and not line.lstrip().startswith(">"):
            lines.append(re.sub(r"`+[^`\n]*`+", "", line))
    return "\n".join(lines)


@dataclass(frozen=True)
class Invocation:
    thread_id: str
    turn_id: str
    message: str
    model: str | None
    # Antigravity has no log: the main chat states its message and model, and the
    # manifest keeps both because there is nothing to read them from later.
    stated: bool = False

    @property
    def source(self) -> dict[str, str]:
        source = {
            "thread_id": self.thread_id,
            "turn_id": self.turn_id,
            "message_sha256": hashlib.sha256(self.message.encode("utf-8")).hexdigest(),
        }
        if self.stated:
            source.update(message=self.message, main_model=_nonempty(self.model, "main model"))
        return source


def stated_invocation(invocation_file: str | None, main_model: str | None) -> Invocation:
    for flag, value in (("--invocation-file", invocation_file), ("--main-model", main_model)):
        if not value:
            raise ManifestError(f"{flag} is required in an Antigravity session")
    try:
        raw_message = Path(invocation_file).expanduser().read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestError(f"cannot read --invocation-file {invocation_file}: {exc}") from exc
    message = re.sub(r"(?<![\w/.-])/develop-task(?![\w/-])", "$develop-task", raw_message)
    if not message.strip():
        raise ManifestError("--invocation-file must not be empty")
    model = _model_id(main_model)
    if model not in GEMINI_MODELS:
        raise ManifestError(f"--main-model must be one of: {', '.join(GEMINI_MODELS)}")
    return Invocation(
        _nonempty(os.environ.get("ANTIGRAVITY_CONVERSATION_ID"), "ANTIGRAVITY_CONVERSATION_ID"), "stated", message, model, stated=True
    )


def blueprint_invocation(
    run_id: str,
    mode: str | None = None,
    maximum_model: str | None = None,
    main_model: str | None = None,
) -> Invocation:
    """Build a verifiable stated invocation for Blueprint CLI runs outside a develop-task chat."""
    clean_id = _nonempty(run_id, "blueprint_run_id")
    effective_mode = mode or ("explicit_ceiling" if maximum_model else "adaptive")
    if effective_mode not in MODEL_POLICY_MODES:
        raise ManifestError(f"unsupported model policy mode: {effective_mode!r}")
    resolved_main = _model_id(main_model) if main_model else TIER_MODELS["t2"]
    if resolved_main not in MODEL_RANK:
        raise ManifestError(f"unsupported --blueprint-main-model: {main_model!r}")
    if effective_mode == "explicit_ceiling":
        resolved_max = _model_id(maximum_model)
        if resolved_max not in MODEL_RANK:
            raise ManifestError("explicit_ceiling blueprint requires a supported --maximum-model")
        message = f"$develop-task E {resolved_max}"
    elif effective_mode == "main_ceiling":
        message = "$develop-task M"
    else:
        message = "$develop-task"
    return Invocation(f"blueprint:{clean_id}", "cli", message, resolved_main, stated=True)


def resolve_invocation(source: dict[str, Any] | None = None) -> Invocation:
    if source is not None and "message" in source:
        invocation = Invocation(
            source["thread_id"], source["turn_id"], source["message"], source["main_model"], stated=True
        )
        if invocation.source != source:
            raise ManifestError("run.model_policy_source message does not match its digest")
        return invocation
    thread_id = _nonempty(source["thread_id"], "source thread_id") if source is not None else _session_id()
    agy_transcript = _antigravity_transcript(thread_id) if not os.environ.get("CODEX_THREAD_ID") else None
    if agy_transcript is not None:
        return _antigravity_invocation(thread_id, agy_transcript, source)
    transcript = None if _not_claude_session() else _claude_transcript(thread_id)
    if transcript is not None:
        return _claude_invocation(thread_id, transcript, source)
    paths = _rollout_paths(thread_id)
    turn_models: dict[str, str] = {}
    selected: Invocation | None = None
    selected_order: tuple[str, int, int] | None = None
    fallback: Invocation | None = None
    fallback_order: tuple[str, int, int] | None = None
    has_explicit_dev_call = False
    for path_index, path in enumerate(paths):
        turn_id = None
        for item_index, item in enumerate(_rollout_items(path)):
            payload = item["payload"]
            if item.get("type") == "turn_context" or (
                item.get("type") == "event_msg"
                and payload.get("type") == "task_started"
            ):
                turn_id = payload.get("turn_id") or turn_id
            # Use the model of the invocation turn, never a later turn's settings.
            if item.get("type") == "turn_context":
                model = _recorded_model(item)
                if model and turn_id:
                    turn_models.setdefault(turn_id, model)
            if not (
                item.get("type") == "response_item"
                and payload.get("type") == "message"
                and payload.get("role") == "user"
            ):
                continue
            message = "\n".join(
                part["text"]
                for part in payload.get("content", [])
                if isinstance(part, dict) and isinstance(part.get("text"), str)
            )
            if not message.strip() or not _invocation_text(message).strip():
                continue
            is_dev_call = bool(DEVELOP_TASK_INVOCATION.search(_invocation_text(message)))
            if is_dev_call:
                has_explicit_dev_call = True
            metadata = payload.get("internal_chat_message_metadata_passthrough") or {}
            message_turn_id = metadata.get("turn_id") or turn_id
            candidate = Invocation(thread_id, message_turn_id, message, None)
            timestamp = item.get("timestamp")
            order = (
                timestamp if isinstance(timestamp, str) else "",
                path_index,
                item_index,
            )
            if source is not None:
                if candidate.source == source and (selected_order is None or order > selected_order):
                    selected = candidate
                    selected_order = order
                continue
            if is_dev_call:
                if selected_order is None or order > selected_order:
                    selected = candidate
                    selected_order = order
            elif fallback_order is None or order > fallback_order:
                fallback = candidate
                fallback_order = order
    chosen = selected if selected is not None else (fallback if source is None else None)
    if chosen is None:
        raise ManifestError(
            "cannot find a user invocation in matching rollouts"
        )
    if source is not None and has_explicit_dev_call and not DEVELOP_TASK_INVOCATION.search(_invocation_text(chosen.message)):
        raise ManifestError("source does not reference a develop-task invocation even though the rollout contains one")
    return Invocation(
        thread_id,
        _nonempty(chosen.turn_id, "invocation turn_id"),
        chosen.message,
        turn_models.get(chosen.turn_id),
    )


_SHORT_TRIGGER_STRIP_RE = re.compile(
    r"(?:[$!/]?develop-task|[$!/]?post-scope|[$!/]?brainstorm-task|[$!/]?ui-mockup|\b[A-Z]{2,10}-\d+\b|\b[ME]\b)",
    re.IGNORECASE,
)


def _surrounding_human_messages(
    invocation: Invocation, max_chars: int = 4000
) -> tuple[list[str], list[str]]:
    """Return `(before, after)` human user messages around `invocation.turn_id` in the same session."""
    if invocation.stated or invocation.thread_id.startswith("blueprint:"):
        return [], []
    ordered: list[tuple[str, str]] = []
    agy_transcript = _antigravity_transcript(invocation.thread_id) if not os.environ.get("CODEX_THREAD_ID") else None
    if agy_transcript is not None:
        for index, entry in enumerate(_antigravity_entries(agy_transcript)):
            msg = _antigravity_user_text(entry).strip()
            if not msg:
                continue
            tid = str(entry.get("step_index") if entry.get("step_index") is not None else index)
            ordered.append((tid, msg))
    else:
        transcript = None if _not_claude_session() else _claude_transcript(invocation.thread_id)
        if transcript is not None:
            for entry in _claude_entries(transcript):
                msg = _claude_user_text(entry).strip()
                if not msg:
                    continue
                ordered.append((str(entry.get("uuid") or ""), msg))
        else:
            with contextlib.suppress(ManifestError):
                for path in _rollout_paths(invocation.thread_id):
                    turn_id = None
                    for item in _rollout_items(path):
                        payload = item["payload"]
                        if item.get("type") == "turn_context" or (
                            item.get("type") == "event_msg" and payload.get("type") == "task_started"
                        ):
                            turn_id = payload.get("turn_id") or turn_id
                        if not (
                            item.get("type") == "response_item"
                            and payload.get("type") == "message"
                            and payload.get("role") == "user"
                        ):
                            continue
                        msg = "\n".join(
                            part["text"]
                            for part in payload.get("content", [])
                            if isinstance(part, dict) and isinstance(part.get("text"), str)
                        ).strip()
                        if not msg or not _invocation_text(msg).strip():
                            continue
                        meta = payload.get("internal_chat_message_metadata_passthrough") or {}
                        ordered.append((str(meta.get("turn_id") or turn_id or ""), msg))

    pivot = next((i for i, (tid, _) in enumerate(ordered) if tid == invocation.turn_id), None)
    if pivot is None:
        return [], []

    def _clip_tail(msgs: list[str], budget: int) -> list[str]:
        kept: list[str] = []
        used = 0
        for m in reversed(msgs):
            clipped = m if len(m) <= 1500 else m[:1500].rstrip() + " [...]"
            if used + len(clipped) > budget and kept:
                break
            kept.append(clipped)
            used += len(clipped) + 8
        kept.reverse()
        return kept

    before = _clip_tail([m for _, m in ordered[:pivot]], max_chars)
    after = _clip_tail([m for _, m in ordered[pivot + 1:]], max_chars)
    return before, after


def resolve_verbatim_request(source: dict[str, Any] | None = None, *, max_prior_chars: int = 4000) -> str | None:
    """Return the developer's verbatim request when backed by a real chat or stated invocation,
    including preceding chat turns when the triggering turn is brief (<15 non-command words)
    and any subsequent human follow-up messages after the triggering turn."""
    if source is not None:
        thread_id = str(source.get("thread_id") or "")
        turn_id = str(source.get("turn_id") or "")
        if thread_id.startswith("blueprint:") and turn_id == "cli":
            return None
    try:
        invocation = resolve_invocation(source)
    except ManifestError:
        return None
    if invocation.thread_id.startswith("blueprint:") and invocation.turn_id == "cli":
        return None
    text = invocation.message.strip()
    if not text:
        return None
    non_cmd = _SHORT_TRIGGER_STRIP_RE.sub(" ", text)
    words = [w for w in re.findall(r"\w+", non_cmd) if len(w) > 1]
    before, after = _surrounding_human_messages(invocation, max_chars=max_prior_chars)
    include_before = bool(before) and len(words) < 15
    if not include_before and not after:
        return text
    blocks: list[str] = []
    if include_before:
        blocks.append("Earlier developer messages in this chat (verbatim):\n" + "\n\n---\n\n".join(before))
    blocks.append(f"Triggering message:\n{text}")
    if after:
        blocks.append("Subsequent developer messages in this chat (verbatim):\n" + "\n\n---\n\n".join(after))
    return "\n\n".join(blocks)


def _model_id(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if normalized in TIER_MODELS:
        return TIER_MODELS[normalized]
    stripped = re.sub(r"-(?:low|medium|high|xhigh)$", "", normalized)
    if stripped in GEMINI_MODELS or stripped in CLAUDE_MODEL_PEERS or stripped in MODEL_ORDER:
        return stripped
    if stripped.startswith("gemini-pro-orchestrator") or normalized.startswith("gemini-pro-orchestrator"):
        return "gemini-4-neon"
    aliases = {model.rsplit("-", 1)[-1]: model for model in MODEL_ORDER}
    aliases.update({model.split("-")[1]: model for model in CLAUDE_MODEL_PEERS})
    aliases.update({model.rsplit("-", 1)[-1]: model for model in GEMINI_MODELS})
    return aliases.get(stripped, aliases.get(normalized, normalized))


def gemini_slug(model: str, effort: str) -> str:
    """The name the Antigravity CLI takes for a model at an effort: there the effort is
    part of the model's name. Carbon has no xhigh, so it runs at high instead."""
    if model == "gemini-4-carbon" and effort == "xhigh":
        effort = "high"
    return f"{model}-{effort}"


# Records and commands written before the vendor was named after the agent say `antigravity`.
VENDOR_ALIASES = {"antigravity": "gemini"}


def vendor_name(value: str) -> str:
    return VENDOR_ALIASES.get(value, value)


def antigravity_binary() -> str | None:
    """The Antigravity CLI. Another `agy`, in `~/.antigravity` or in an application
    bundle, opens the desktop application instead, so the CLI's own place wins over
    such a hit on PATH."""
    named = os.environ.get("AGENT_RUNNER_ANTIGRAVITY_BIN")
    if named:
        return named
    found = shutil.which("agy")
    own = Path.home() / ".local" / "bin" / "agy"
    desktop = found is None or ".app/" in found or "/.antigravity/" in found
    return str(own) if desktop and os.access(own, os.X_OK) else found


def gemini_result(stdout: str) -> dict[str, Any] | None:
    """What a stream-json run of the Antigravity CLI ended with: its last `result` event."""
    for line in reversed(stdout.splitlines()):
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            if isinstance(event, dict) and event.get("event") == "result" and isinstance(event.get("result"), dict):
                return event["result"]
    return None


def gemini_usage(value: Any) -> dict[str, int]:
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
        context = gemini_usage(step["usage"])["total_tokens"] if isinstance(step.get("usage"), dict) else None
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
            steps[key] = gemini_usage(step["usage"])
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


def _invocation_routing(invocation: Invocation) -> tuple[str, str]:
    """Read the optional matrix prefix before the independent ceiling policy."""
    text = _invocation_text(invocation.message)
    matches = list(DEVELOP_TASK_INVOCATION.finditer(text))
    if not matches:
        return "D", ""
    policy_hint = re.compile(
        r"\s+(?:(?:D|A)\s+)?(M|E|main_ceiling|explicit_ceiling|adaptive)(?=\s|:|,|$)"
    )
    matrix_hint = re.compile(r"\s+(D|A)(?=\s|$)")
    chosen = matches[-1]
    if len(matches) > 1:
        policy_matches = []
        for m in matches:
            tail = text[m.end():]
            pm = policy_hint.match(tail)
            mm = matrix_hint.match(tail)
            if pm or mm:
                norm_mode = {"M": "main_ceiling", "E": "explicit_ceiling"}.get(pm.group(1), pm.group(1)) if pm else None
                norm_target = None
                if pm and norm_mode == "explicit_ceiling":
                    tok = re.match(r"\s*:?\s*([^\s,;]+)", tail[pm.end():])
                    norm_target = _model_id(tok.group(1)) if tok else None
                policy_matches.append((m, norm_mode, norm_target, mm.group(1) if mm else None))
        distinct_policies = {(p, tgt, m_val) for _, p, tgt, m_val in policy_matches}
        if len(distinct_policies) > 1:
            raise ManifestError(
                "source message must contain at most one unquoted develop-task ceiling/matrix policy"
            )
        if policy_matches:
            chosen = policy_matches[-1][0]
    suffix = text[chosen.end():]
    matrix = re.match(r"\s+(D|A)(?=\s|$)", suffix)
    if matrix:
        suffix = suffix[matrix.end():]
        if re.match(r"\s+(D|A)(?=\s|$)", suffix):
            raise ManifestError("source invocation must select only one routing matrix")
        if matrix[1] == "A":
            raise ManifestError("routing matrix A is removed; use develop-task without A")
    return matrix[1] if matrix else "D", suffix


def _routing_matrix(run: dict[str, Any]) -> str:
    matrix = run.get("routing_matrix", "D")
    if matrix not in ("D", "A"):
        raise ManifestError("run.routing_matrix must be D or A")
    return matrix


def _invocation_policy(
    invocation: Invocation, mode: str | None = None, maximum_model: str | None = None,
    *, preserve_pinned_alias: bool = False,
) -> dict[str, Any]:
    _, suffix = _invocation_routing(invocation)
    parameter = re.match(
        r"\s+(M|E|main_ceiling|explicit_ceiling|adaptive)(?=\s|:|,|$)", suffix
    )
    explicit_maximum = None
    if parameter:
        explicit_mode = {"M": "main_ceiling", "E": "explicit_ceiling"}.get(
            parameter[1], parameter[1]
        )
        if mode is not None and mode != explicit_mode:
            raise ManifestError(
                f"model policy contradicts source invocation: requires {explicit_mode}, not {mode}"
            )
        mode = explicit_mode
        if mode == "explicit_ceiling":
            model_token = re.match(r"\s*:?\s*([^\s,;]+)", suffix[parameter.end():])
            explicit_maximum = _model_id(model_token[1]) if model_token else None
            # Older runs pinned a short alias such as Sol or Astra to an earlier
            # model of that family. Re-check that source without raising the
            # recorded ceiling.
            if (
                preserve_pinned_alias
                and model_token is not None
                and maximum_model in MODEL_ORDER
                and maximum_model.endswith("-" + model_token[1].lower())
            ):
                explicit_maximum = maximum_model
            if explicit_maximum not in MODEL_RANK:
                raise ManifestError(
                    "source E requires Luna, Terra, Sol, Astra, Haiku, Sonnet, Opus, "
                    "Fable, or a supported model ID"
                )
    mode = mode or "adaptive"
    maximum_model = _model_id(maximum_model)
    expected_maximum = explicit_maximum
    if mode == "main_ceiling":
        expected_maximum = invocation.model
        if expected_maximum not in MODEL_RANK:
            raise ManifestError(
                "source invocation turn does not record a supported main model"
            )
    if expected_maximum is not None:
        if maximum_model is not None and maximum_model != expected_maximum:
            raise ManifestError(
                f"model ceiling contradicts source invocation: requires {expected_maximum}"
            )
        maximum_model = expected_maximum
    return _validate_model_policy(
        {"mode": mode, "maximum_model": maximum_model}, "resolved model policy"
    )


def _verify_model_policy(run: dict[str, Any]) -> None:
    # Legacy/manual manifests get the same source check, not an adaptive bypass.
    invocation = resolve_invocation(run.get("model_policy_source"))
    policy = _model_policy(run)
    if _invocation_policy(invocation, **policy, preserve_pinned_alias=True) != policy:
        raise ManifestError("run.model_policy does not match its source invocation")
    matrix, _ = _invocation_routing(invocation)
    if _routing_matrix(run) != matrix:
        raise ManifestError("run.routing_matrix does not match its source invocation")
    run["routing_matrix"] = matrix
    run["model_policy"] = policy
    run["model_policy_source"] = invocation.source


def _validate_manifest(value: dict[str, Any], path: Path) -> dict[str, Any]:
    root = _mapping(value, "run manifest", {"kind", "schema_version", "run", "jobs"})
    if root["kind"] != "develop-task-run":
        raise ManifestError("run manifest kind must be 'develop-task-run'")
    if type(root["schema_version"]) is not int or root["schema_version"] != 1:
        raise ManifestError("run manifest schema_version must be integer 1")

    run = _mapping(
        root["run"],
        "run",
        {"id", "backend", "workspace", "status", "started_at", "finished_at"},
        {"model_policy", "model_policy_source", "requirements", "routing_matrix"},
    )
    _nonempty(run["id"], "run.id")
    if run["backend"] != "runner":
        raise ManifestError("run.backend must be 'runner'")
    _absolute_path(run["workspace"], "run.workspace")
    if run["status"] not in RUN_STATUSES:
        raise ManifestError(f"unsupported run.status: {run['status']!r}")
    _nonempty(run["started_at"], "run.started_at")
    if run["finished_at"] is not None and not isinstance(run["finished_at"], str):
        raise ManifestError("run.finished_at must be a string or null")
    policy = _model_policy(run)
    _routing_matrix(run)
    if "model_policy_source" in run:
        source = _mapping(
            run["model_policy_source"],
            "run.model_policy_source",
            {"thread_id", "turn_id", "message_sha256"}
            | ({"message", "main_model"} if "message" in run["model_policy_source"] else set()),
        )
        for key in ("thread_id", "turn_id", "message_sha256"):
            _nonempty(source[key], f"run.model_policy_source.{key}")
        if not re.fullmatch(r"[0-9a-f]{64}", source["message_sha256"]):
            raise ManifestError(
                "run.model_policy_source.message_sha256 must be a SHA-256 digest"
            )
    requirements = _requirements(run)

    jobs = root["jobs"]
    if not isinstance(jobs, list):
        raise ManifestError("jobs must be a list")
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
            raise ManifestError(f"duplicate job id: {job_id}")
        seen.add(job_id)
        _nonempty(job["role"], f"jobs[{index}].role")
        revision = job["contract_revision"]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision <= 0:
            raise ManifestError(f"jobs[{index}].contract_revision must be a positive integer")
        if "requirements_revision" in job:
            requirements_revision = job["requirements_revision"]
            if (
                type(requirements_revision) is not int
                or not 1 <= requirements_revision <= requirements["revision"]
            ):
                raise ManifestError(
                    f"jobs[{index}].requirements_revision must name a recorded revision"
                )
        approval = job["approved_by_preflight"]
        if approval is not None and not isinstance(approval, str):
            raise ManifestError(f"jobs[{index}].approved_by_preflight must be a string or null")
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
            raise ManifestError(
                f"jobs[{index}] model selection is missing: {', '.join(missing)}"
            )
        if present_selection_fields:
            requested_model = _nonempty(
                job["requested_model"], f"jobs[{index}].requested_model"
            )
            selected_model = _nonempty(
                job["selected_model"], f"jobs[{index}].selected_model"
            )
            expected_model, expected_limit = _select_model(requested_model, policy, allow_historical=True)
            if selected_model != expected_model:
                raise ManifestError(
                    f"jobs[{index}].selected_model does not match run.model_policy"
                )
            if job["limited_by"] != expected_limit:
                raise ManifestError(
                    f"jobs[{index}].limited_by does not match run.model_policy"
                )
            if model != selected_model:
                raise ManifestError(
                    f"jobs[{index}].model must equal jobs[{index}].selected_model"
                )
        else:
            selected_model, _ = _select_model(model, policy, allow_historical=True)
            if selected_model != model:
                raise ManifestError(f"jobs[{index}].model exceeds run.model_policy")
        if "execution_id" in job and job["execution_id"] is not None:
            _nonempty(job["execution_id"], f"jobs[{index}].execution_id")
        if "usage" in job and job["usage"] is not None and not isinstance(job["usage"], dict):
            raise ManifestError(f"jobs[{index}].usage must be a mapping or null")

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
        raise ManifestError(f"result {result_path} is not agent-result schema v1")
    execution = root["execution"]
    task = root["task"]
    if not isinstance(execution, dict) or not isinstance(task, dict):
        raise ManifestError(f"result {result_path} has invalid execution or task metadata")
    execution_id = _nonempty(execution.get("id"), f"result {result_path} execution.id")
    status = execution.get("status")
    if status not in RESULT_STATUSES:
        raise ManifestError(f"result {result_path} has unsupported status {status!r}")
    recorded_task = _absolute_path(task.get("path"), f"result {result_path} task.path")
    if recorded_task.resolve() != task_path.resolve():
        raise ManifestError(f"result {result_path} points to a different task")
    if task.get("sha256") != task_sha256:
        raise ManifestError(f"result {result_path} task hash does not match immutable task.yaml")
    recorded_job_id = task.get("job_id")
    if status != "invalid_task" and recorded_job_id != job_id:
        raise ManifestError(f"result {result_path} job id does not match {job_id}")
    if status == "invalid_task" and recorded_job_id not in {None, job_id}:
        raise ManifestError(f"invalid-task result {result_path} belongs to another job")
    usage = root["usage"]
    if not isinstance(usage, dict):
        raise ManifestError(f"result {result_path} usage must be a mapping")
    return status, execution_id, usage


def _reconcile_document(document: dict[str, Any], manifest_path: Path) -> dict[str, Any]:
    manifest = _validate_manifest(document, manifest_path)
    for raw_job in manifest["jobs"]:
        job = raw_job
        task_path = Path(job["task_path"])
        try:
            task_bytes = task_path.read_bytes()
        except OSError as exc:
            raise ManifestError(f"cannot read immutable task {task_path}: {exc}") from exc
        result_dir = task_path.parent / "results"
        result_paths = sorted(path.resolve() for path in result_dir.glob("*.yaml"))
        if len(result_paths) > 1:
            raise ManifestError(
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
        raise ManifestError(f"cannot read task source {source_path}: {exc}") from exc

    from agent_runner import TaskValidationError, parse_task

    try:
        task = parse_task(task_bytes, source_path)
    except TaskValidationError as exc:
        raise ManifestError(f"invalid task source {source_path}: {exc}") from exc
    return task_bytes, task


def _create_immutable_task(job_dir: Path, task_bytes: bytes) -> Path:
    jobs_dir = job_dir.parent
    jobs_dir.mkdir(parents=True, exist_ok=True)
    if job_dir.exists():
        raise ManifestError(f"job directory already exists: {job_dir}")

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
        raise ManifestError("run manifest path must be absolute")
    lock_path = path.with_name(f"{path.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        document = _load_yaml(path, "run manifest")
        yield document
        _atomic_write(path, document)


def init_manifest(
    workspace_argument: str, mode: str | None = None, maximum_model: str | None = None,
    invocation_file: str | None = None, main_model: str | None = None,
    *, blueprint_run_id: str | None = None, blueprint_main_model: str | None = None,
) -> Path:
    workspace = _absolute_path(workspace_argument, "workspace").resolve()
    if not workspace.is_dir():
        raise ManifestError(f"workspace is not a directory: {workspace}")
    has_live_session = bool(
        os.environ.get("CODEX_THREAD_ID")
        or os.environ.get("CLAUDECODE") == "1"
        or os.environ.get("CLAUDE_CODE_SESSION_ID")
        or _antigravity_session()
    )
    if _antigravity_session():
        conversation_id = os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or ""
        if not invocation_file and not main_model and _antigravity_transcript(conversation_id) is not None:
            try:
                invocation = resolve_invocation()
            except ManifestError as exc:
                if blueprint_run_id and "cannot find a user invocation" in str(exc):
                    invocation = blueprint_invocation(blueprint_run_id, mode, maximum_model, blueprint_main_model)
                else:
                    raise
        else:
            invocation = stated_invocation(invocation_file, main_model)
    elif invocation_file or main_model:
        raise ManifestError("--invocation-file and --main-model are only for an Antigravity session")
    elif blueprint_run_id and not has_live_session:
        invocation = blueprint_invocation(blueprint_run_id, mode, maximum_model, blueprint_main_model)
    else:
        try:
            invocation = resolve_invocation()
        except ManifestError as exc:
            if blueprint_run_id and "cannot find a user invocation" in str(exc):
                invocation = blueprint_invocation(blueprint_run_id, mode, maximum_model, blueprint_main_model)
            else:
                raise
    policy = _invocation_policy(invocation, mode, maximum_model)
    matrix, _ = _invocation_routing(invocation)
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
            "routing_matrix": matrix,
            "model_policy_source": invocation.source,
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
        raise ManifestError("contract revision must be a positive integer")
    if approved_by_preflight is not None:
        approved_by_preflight = _nonempty(
            approved_by_preflight, "approved_by_preflight"
        )

    job_id = task["job"]["id"]
    if job_id in {".", ".."} or Path(job_id).name != job_id:
        raise ManifestError("task job.id must be a safe job directory name")

    with _locked_manifest(path) as document:
        manifest = _reconcile_document(document, path)
        if manifest["run"]["status"] != "running":
            raise ManifestError("cannot add a job to a terminal run; resume it first")
        _verify_model_policy(manifest["run"])
        unregistered = _unregistered_task_paths(manifest, path)
        if unregistered:
            raise ManifestError(
                "cannot add a job while unregistered task files exist: "
                + ", ".join(str(item) for item in unregistered)
            )
        if any(job["id"] == job_id for job in manifest["jobs"]):
            raise ManifestError(f"duplicate job id: {job_id}")

        workspace = Path(task["workspace"]["cwd"]).resolve()
        run_workspace = Path(manifest["run"]["workspace"]).resolve()
        if workspace != run_workspace:
            raise ManifestError(
                f"task workspace {workspace} does not match run workspace {run_workspace}"
            )

        requested_model = task["agent"]["model"]
        selected_model, limited_by = _select_model(
            requested_model, _model_policy(manifest["run"])
        )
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
            raise ManifestError("cannot amend requirements of a terminal run; resume it first")
        state = _requirements(manifest["run"])
        state["revision"] += 1
        amendment["revision"] = state["revision"]
        state["amendments"].append(amendment)
        manifest["run"]["requirements"] = state
    return path


def finish_manifest(path_argument: str, status: str) -> Path:
    if status not in FINAL_RUN_STATUSES:
        raise ManifestError(f"unsupported final run status: {status}")
    path = Path(os.path.abspath(os.path.expanduser(path_argument)))
    with _locked_manifest(path) as document:
        manifest = _reconcile_document(document, path)
        unregistered = _unregistered_task_paths(manifest, path)
        if unregistered:
            raise ManifestError(
                "cannot finish run with unregistered task files: "
                + ", ".join(str(item) for item in unregistered)
            )
        active = [job["id"] for job in manifest["jobs"] if job["status"] in ACTIVE_JOB_STATUSES]
        if active:
            raise ManifestError(f"cannot finish run with active jobs: {', '.join(active)}")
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


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-run-manifest",
        description=(
            "Initialize, register, amend, reconcile, and finalize "
            "one develop-task run.yaml."
        ),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    initialize = commands.add_parser(
        "init", help="create a private run directory with a source-verified model policy"
    )
    initialize.add_argument("--workspace", required=True, help="absolute worktree path")
    initialize.add_argument(
        "--mode", choices=sorted(MODEL_POLICY_MODES),
        help="interpret a natural-language constraint; cannot override explicit M/E",
    )
    initialize.add_argument(
        "--maximum-model", help="ceiling for a natural-language E constraint"
    )
    initialize.add_argument(
        "--invocation-file", help="Antigravity only: the user's develop-task message, verbatim"
    )
    initialize.add_argument(
        "--main-model", help="Antigravity only: the model id of the main chat"
    )
    initialize.add_argument(
        "--blueprint-run-id", help="Blueprint CLI run id when initialized outside a develop-task chat"
    )
    initialize.add_argument(
        "--blueprint-main-model", help="optional model id for Blueprint CLI stated invocation"
    )
    commands.add_parser(
        "current-model", help="print the model recorded for the current Codex thread"
    )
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
    dispatch.add_argument("--vendor", default="auto", type=vendor_name, help="gemini is the old antigravity",
                          choices=("auto", "home", "cross", "codex", "claude", "gemini"))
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
    routing.add_argument("--ceiling", help="cap the model, as subagent mode must at every spawn")
    routing.add_argument("--vendor", default="auto", type=vendor_name, help="gemini is the old antigravity",
                         choices=("auto", "home", "cross", "codex", "claude", "gemini"))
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
    chat.add_argument("--vendor", default="auto", type=vendor_name,
                      choices=("auto", "home", "cross", "codex", "claude", "gemini"),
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
            output = str(init_manifest(
                args.workspace, args.mode, args.maximum_model, args.invocation_file, args.main_model,
                blueprint_run_id=args.blueprint_run_id, blueprint_main_model=args.blueprint_main_model,
            ))
        elif args.command == "current-model":
            output = resolve_main_model()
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
                raise ManifestError("pass run.yaml, or --no-manifest, not both")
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
                raise ManifestError("--model and --effort need each other and a --reason")
            vendor = run_dispatch.target_vendor(args.role, args.gate, args.vendor)
            if args.model:
                override_model = _model_id(args.model)
                selected = run_dispatch.capped(run_dispatch.vendor_model(override_model, vendor), args.ceiling)
                effort = args.effort
                rule = f"override: {args.reason}"
            else:
                model, effort, rule = run_dispatch.route(
                    args.role, args.profile, slice_kind=args.slice_kind, gate=args.gate,
                    lookup=args.lookup,
                )
                model, effort, rule = run_dispatch.resolve(
                    model, effort, rule, vendor, run_dispatch.ceiling_policy(args.ceiling)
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
    except (ManifestError, OSError) as exc:
        print(f"agent-run-manifest: {exc}", file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
