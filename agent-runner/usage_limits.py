#!/usr/bin/env python3
"""How much of a vendor's usage limit is left, read from the vendor's own CLI with no
model call. The watching script asks before it starts a run by itself.

A limit has windows, such as five hours and a week, and each window is a mapping:
`name` (`five_hour`, `seven_day`, or `model` for the weekly cap of one model, which
then has `model`, such as "Fable"), `left` in percent, and `resets`, an ISO time or None.
"""

from __future__ import annotations

import contextlib
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import agent_vendors
from agent_models import LimitsError, RunnerError


def read(vendor: str) -> list[dict[str, Any]]:
    """The windows of the limit of one vendor now. Raises LimitsError when they cannot be read."""
    try:
        return agent_vendors.get(vendor).limits(agent_vendors.binary(vendor))
    except RunnerError as error:
        raise LimitsError(str(error)) from error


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
    if not configured and any(os.environ.get(vendor.BINARY_ENV) for vendor in agent_vendors.VENDORS.values()):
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
    if threshold <= 0 or vendor not in agent_vendors.NAMES:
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
