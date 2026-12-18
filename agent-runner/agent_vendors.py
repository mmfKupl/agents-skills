"""The vendors the runner can start. Each is one module; this file finds it by name.

To add a vendor, write `vendor_<name>.py` with the names in `INTERFACE`, list it in
`VENDORS`, and give its models rows in `agent_models`. Nothing else names a vendor.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from types import ModuleType
from typing import Mapping

import vendor_claude
import vendor_gemini
from agent_models import RunnerError

# What every vendor module has, by what it is for. A test holds each module to it.
INTERFACE = {
    "session": ("NAME", "LABEL", "PROGRAM", "BINARY_ENV", "SESSION_VARS", "in_session", "session_id"),
    "transcript": ("transcript", "entries", "user_text", "main_model", "human_messages", "main_usage"),
    "limits": ("limits", "parse_limits"),
    "stream": ("TEXT_JOIN", "STEERS", "stream_message", "stream_step", "step_usage", "stream_actions", "stream_outputs",
               "usage", "result"),
    "jobs": ("MISSING_BINARY", "RUNNER_KEY", "BUDGETS", "UPGRADES", "job_configuration", "run_environment",
             "job_launch", "job_result", "job_rerun"),
    "messages": ("running_chats", "message_command"),
    "chats": ("CHAT_ACCESS", "MAKES_WORKTREE", "CHAT_BUDGETS", "chat_command", "parse_chat", "chat_answer", "limit_fallback"),
}

VENDORS: dict[str, ModuleType] = {vendor.NAME: vendor for vendor in (vendor_claude, vendor_gemini)}
NAMES = tuple(VENDORS)
DEFAULT = vendor_claude.NAME
# The vendor that reviews Claude's work in cross review, unless the environment names another.
CROSS = vendor_gemini.NAME
CROSS_ENV = "AGENT_RUNNER_CROSS_VENDOR"
ALIASES = {"antigravity": vendor_gemini.NAME}
# Vendors people still name that have no module yet.
NOT_IMPLEMENTED = {"codex": "Codex"}
SESSION_VARS = tuple(name for vendor in VENDORS.values() for name in vendor.SESSION_VARS)


def stored_name(value: str) -> str:
    """A vendor as a record on disk names it: an older name becomes today's, and a vendor
    the runner no longer has stays as written, so that old records still read."""
    return ALIASES.get(value, value)


def vendor_name(value: str) -> str:
    """The runner's name for a vendor. A word that is not a vendor, such as `auto`, stays as it is."""
    name = stored_name(value)
    if name in NOT_IMPLEMENTED:
        raise RunnerError(
            f"{NOT_IMPLEMENTED[name]} is not implemented in the runner yet; use one of: {', '.join(NAMES)}"
        )
    return name


def get(name: str) -> ModuleType:
    try:
        return VENDORS[vendor_name(name)]
    except KeyError:
        raise RunnerError(f"unknown vendor: {name!r}; known: {', '.join(NAMES)}") from None


def label(name: str) -> str:
    return get(name).LABEL


def session_vendor(env: Mapping[str, str] | None = None) -> str | None:
    """The vendor whose chat started this process, or None outside any chat."""
    source = os.environ if env is None else env
    # Antigravity is asked first: its chat may itself be started from a Claude Code terminal.
    for name in (vendor_gemini.NAME, vendor_claude.NAME):
        if VENDORS[name].in_session(source):
            return name
    return None


def home_vendor() -> str:
    """The vendor a job runs on when nobody names one: the chat's own."""
    return session_vendor() or DEFAULT


def cross_vendor(home: str | None = None) -> str:
    """The vendor that gives a second opinion on the work of `home`, the chat's own vendor when
    not given: Claude for every other vendor, and for Claude the one `CROSS_ENV` names."""
    if (home or home_vendor()) != DEFAULT:
        return DEFAULT
    vendor = vendor_name(os.environ.get(CROSS_ENV) or CROSS)
    if vendor not in NAMES or vendor == DEFAULT:
        others = ", ".join(name for name in NAMES if name != DEFAULT)
        raise RunnerError(f"{CROSS_ENV} must be one of: {others}; not {vendor!r}")
    return vendor


def session_id(env: Mapping[str, str] | None = None) -> tuple[str, str] | None:
    """`(vendor, id)` of the chat that started this process, when it has an id."""
    source = os.environ if env is None else env
    name = session_vendor(source)
    found = VENDORS[name].session_id(source) if name else None
    return (name, found) if name and found else None


def binary(name: str) -> str:
    vendor = get(name)
    found = vendor.binary()
    if not found:
        raise RunnerError(f"cannot find `{vendor.PROGRAM}`; add it to PATH or set {vendor.BINARY_ENV}")
    return found


def default_chrome_bin(env: Mapping[str, str] | None = None) -> str | None:
    source = os.environ if env is None else env
    if source.get("CHROME_BIN"):
        return None
    path_env = source.get("PATH")
    if any(shutil.which(name, path=path_env) for name in ("google-chrome", "chromium", "chromium-browser")):
        return None
    cache = Path.home() / ".cache" / "ms-playwright"
    if not cache.is_dir():
        return None
    candidates = sorted(cache.glob("chromium-*/chrome-linux*/chrome"), reverse=True)
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def scrub_env(env: Mapping[str, str]) -> dict[str, str]:
    """A copy of `env` without the variables of the chat that started this process, so
    that a child CLI does not take itself for that chat or write to its ticket record."""
    cleaned = {key: value for key, value in env.items() if key not in SESSION_VARS}
    entries = [item for item in cleaned.get("PATH", "").split(os.pathsep) if item]
    if "/usr/bin" in entries:
        node_bins = sorted(
            (str(path) for path in (Path.home() / ".local").glob("node-v*/bin") if (path / "node").is_file()),
            reverse=True,
        )
        if node_bins and node_bins[0] not in entries:
            cleaned["PATH"] = os.pathsep.join([node_bins[0], *entries])
    prefix = cleaned.get("AGENT_RUNNER_PATH_PREFIX")
    if prefix:
        cleaned["PATH"] = f"{prefix}{os.pathsep}{cleaned.get('PATH', '')}".rstrip(os.pathsep)
    return cleaned
