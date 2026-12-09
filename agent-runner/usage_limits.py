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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import run_chat
import run_manifest as manifest

# The agents whose limits are read here; the limit of any other is not known.
VENDORS = ("claude", "gemini", "codex")
READ_SECONDS = 25
# Claude Code answers these two control requests without starting a turn.
CLAUDE_REQUESTS = (
    {"type": "control_request", "request_id": "init", "request": {"subtype": "initialize"}},
    {"type": "control_request", "request_id": "usage", "request": {"subtype": "get_usage", "skip_behaviors": True}},
)
CLAUDE_ARGUMENTS = ("-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                    "--no-session-persistence", "--setting-sources", "user", "--strict-mcp-config")
# Antigravity counts its own models apart from the others it resells.
GEMINI_GROUP = "Gemini"
GEMINI_WINDOWS = {"5h": "five_hour", "weekly": "seven_day"}
# `codex app-server` speaks JSON-RPC over its standard streams, one object per line.
CODEX_REQUESTS = (
    {"id": 1, "method": "initialize", "params": {
        "clientInfo": {"name": "agent-runner", "version": "1.0.0"},
        "capabilities": {"experimentalApi": False, "requestAttestation": False, "optOutNotificationMethods": []}}},
    {"id": 2, "method": "account/rateLimits/read"},
)
# Codex names a window by its length in minutes.
CODEX_WINDOWS = {300: "five_hour", 10080: "seven_day"}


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


def parse_gemini(text: str) -> list[dict[str, Any]]:
    """The windows in what `agy usage --json` printed, for Antigravity's own models."""
    try:
        groups = json.loads(text)["command"]["data"]["groups"]
        buckets = next(group["buckets"] for group in groups if str(group.get("name")).startswith(GEMINI_GROUP))
        return [{"name": GEMINI_WINDOWS[bucket["window"]], "left": 100 * float(bucket["remaining_fraction"]),
                 "resets": bucket.get("reset_time")} for bucket in buckets if bucket.get("window") in GEMINI_WINDOWS]
    except (ValueError, KeyError, TypeError, StopIteration) as error:
        raise LimitsError(f"`agy usage --json` printed nothing this script reads: {type(error).__name__}") from error


def parse_codex(message: dict[str, Any]) -> list[dict[str, Any]]:
    """The windows in Codex's answer to `account/rateLimits/read`."""
    if not isinstance(message.get("result"), dict):
        # The error quotes the whole answer of Codex's server; its first words say what it is.
        reason = str((message.get("error") or {}).get("message") or "no result").split(";")[0]
        raise LimitsError(f"Codex did not give its limits: {reason[:160]}")
    by_limit = message["result"].get("rateLimitsByLimitId") or {}
    # Before limits had ids, the answer held the one snapshot.
    snapshot = by_limit.get("codex") or next(iter(by_limit.values()), None) or message["result"].get("rateLimits") or {}
    windows = []
    for window in (snapshot.get("primary"), snapshot.get("secondary")):
        if isinstance(window, dict) and window.get("windowDurationMins") in CODEX_WINDOWS:
            resets = window.get("resetsAt")
            windows.append({"name": CODEX_WINDOWS[window["windowDurationMins"]], "left": 100 - float(window["usedPercent"]),
                            "resets": datetime.fromtimestamp(resets, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                            if resets else None})
    return windows


@contextlib.contextmanager
def _talking(command: list[str], environment: dict[str, str]) -> Iterator[subprocess.Popen[str]]:
    """A CLI that answers requests on its standard streams and then waits for more: it
    is stopped on the way out, and after `READ_SECONDS` in any case."""
    program = Path(command[0]).name
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True, cwd=Path.home(), env=environment)
    except OSError as error:
        raise LimitsError(f"`{program}` did not start: {error}") from error
    timer = threading.Timer(READ_SECONDS, process.kill)
    timer.start()
    try:
        yield process
    except OSError as error:
        raise LimitsError(f"`{program}` did not take the request for its limits: {error}") from error
    finally:
        timer.cancel()
        process.kill()
        process.wait()
        for pipe in (process.stdin, process.stdout):
            with contextlib.suppress(OSError):
                pipe.close()  # type: ignore[union-attr]


def _send(process: subprocess.Popen[str], *messages: dict[str, Any]) -> None:
    process.stdin.write("".join(json.dumps(message) + "\n" for message in messages))  # type: ignore[union-attr]
    process.stdin.flush()  # type: ignore[union-attr]


def _claude_lines(command: list[str], environment: dict[str, str]) -> list[str]:
    """What Claude Code prints up to its answer to the `usage` request."""
    lines = []
    with _talking(command, environment) as process:
        _send(process, *CLAUDE_REQUESTS)
        for line in process.stdout:  # type: ignore[union-attr]
            lines.append(line)
            if _usage_response(line):
                break
    return lines


def _codex_answer(command: list[str]) -> dict[str, Any]:
    """Codex's answer to the request for its limits, asked once it has answered the first."""
    with _talking(command, dict(os.environ)) as process:
        for request in CODEX_REQUESTS:
            _send(process, request)
            for line in process.stdout:  # type: ignore[union-attr]
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(message, dict) or "id" not in message:
                    continue  # a notification
                if "method" in message:
                    # The server asks its client for something; this one can do nothing.
                    _send(process, {"id": message["id"], "error": {"code": -32601, "message": "Unsupported server request"}})
                elif message["id"] == request["id"]:
                    break
            else:
                raise LimitsError("`codex app-server` stopped before it answered")
    return message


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
    if vendor == "codex":
        return parse_codex(_codex_answer([binary, "app-server"]))
    try:
        done = subprocess.run([binary, "usage", "--json"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, timeout=READ_SECONDS, cwd=Path.home())
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LimitsError(f"`agy usage` did not answer: {type(error).__name__}") from error
    return parse_gemini(done.stdout)


def left(windows: list[dict[str, Any]], model: str) -> dict[str, Any] | None:
    """The window that leaves a run on `model` the least: any window of the whole limit,
    or the cap of that model's family. None when no window is known."""
    counted = [window for window in windows
               if window["name"] != "model" or str(window.get("model", "")).lower() in model.lower()]
    return min(counted, key=lambda window: window["left"], default=None)


DEFAULT_RESERVE_PERCENT = 15
CACHE_MAX_AGE = timedelta(minutes=5)


def _watch_state() -> dict[str, Any]:
    """Read `watch.yaml` when `agent-projects` has one on this machine, without locking or failing."""
    configured = os.environ.get("AGENT_PROJECTS_HOME")
    if not configured and any(
        os.environ.get(var)
        for var in ("AGENT_RUNNER_CLAUDE_BIN", "AGENT_RUNNER_CODEX_BIN", "AGENT_RUNNER_ANTIGRAVITY_BIN")
    ):
        return {}
    home = Path(configured).expanduser() if configured else Path.home() / "agent-projects"
    path = home / "watch.yaml"
    if not path.is_file():
        return {}
    try:
        import yaml

        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    with contextlib.suppress(ValueError):
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
    return None


def _active_limit_window(state: dict[str, Any], vendor: str, now_utc: datetime) -> dict[str, Any] | None:
    """Return a 0%-left synthetic window if `watch.yaml` recorded an active hard limit for `vendor`."""
    limited = (state.get("limited") or {}).get(vendor)
    if not isinstance(limited, dict):
        return None
    until_dt = _parse_iso_utc(limited.get("until"))
    at_dt = _parse_iso_utc(limited.get("at"))
    if (until_dt is not None and until_dt > now_utc) or (
        until_dt is None and at_dt is not None and now_utc - at_dt < CACHE_MAX_AGE
    ):
        return {
            "name": str(limited.get("window") or "limited"),
            "left": 0.0,
            "resets": limited.get("until"),
        }
    return None


def configured_reserve() -> int:
    """How much of a vendor's usage limit must remain for automatic/paired cross-vendor runs."""
    override = os.environ.get("AGENT_RUNNER_RESERVE_PERCENT")
    if override is not None:
        with contextlib.suppress(ValueError):
            return max(0, min(100, int(override)))
    raw = _watch_state().get("reserve")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return max(0, min(100, raw))
    return DEFAULT_RESERVE_PERCENT


def cached_or_live_windows(vendor: str, state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return recent windows from `watch.yaml` if fresh (<5m), else query the vendor CLI."""
    snapshot = _watch_state() if state is None else state
    now_utc = datetime.now(timezone.utc)
    active_lim = _active_limit_window(snapshot, vendor, now_utc)
    if active_lim is not None:
        return [active_lim]
    kept = (snapshot.get("usage") or {}).get(vendor)
    if isinstance(kept, dict):
        stamp = _parse_iso_utc(kept.get("at"))
        if stamp is not None and now_utc - stamp < CACHE_MAX_AGE:
            if kept.get("error"):
                raise LimitsError(str(kept["error"]))
            if isinstance(kept.get("windows"), list):
                return kept["windows"]
    return read(vendor)


def vendor_limiting_window(
    vendor: str, model: str, state: dict[str, Any] | None = None
) -> tuple[dict[str, Any] | None, bool]:
    """Return `(limiting_window, readable)` for `vendor` and `model` using `watch.yaml` cache or CLI."""
    snapshot = _watch_state() if state is None else state
    try:
        windows = cached_or_live_windows(vendor, snapshot)
    except LimitsError:
        return None, False
    return left(windows, model), True


def below_reserve(vendor: str, model: str, reserve: int | None = None) -> dict[str, Any] | None:
    """Return details of the limiting window when `vendor` has less than `reserve`% left for
    `model`, or None when enough is left, reserve is 0, or limits cannot be read."""
    threshold = configured_reserve() if reserve is None else reserve
    if threshold <= 0 or vendor not in VENDORS:
        return None
    window, readable = vendor_limiting_window(vendor, model)
    if not readable or window is None or float(window["left"]) >= threshold:
        return None
    return {
        "vendor": vendor,
        "model": model,
        "left": round(float(window["left"]), 1),
        "window": window["name"],
        **({"window_model": window["model"]} if window.get("model") else {}),
        "resets": window.get("resets"),
        "reserve": threshold,
    }
