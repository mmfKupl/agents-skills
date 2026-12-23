"""Start or continue a full agent chat from a script, and record what it did.

A job from `run_dispatch` is closed on purpose: a fixed tool list, no skills, no
tracker, one attempt. A chat is the application's normal session, with its skills and
connections, kept so that it can be continued after a person answers.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

import agent_models
import agent_vendors
import cli_supervisor
import run_dispatch
import run_manifest as manifest
import safe_files
import usage_limits

DEFAULT_TIMEOUT_MINUTES = 180.0
# A chat's turns get the context budget of a job of this profile, from the vendor's CHAT_BUDGETS.
DEFAULT_PROFILE = "deep"
# A chat has no structured output, so its checkpoint is a reply that starts with this line.
CHECKPOINT = "CHECKPOINT"
_STOP_SIGNAL: str | None = None


def request_stop(name: str = "SIGTERM") -> None:
    global _STOP_SIGNAL
    if _STOP_SIGNAL is None:
        _STOP_SIGNAL = name


def _stop_signal() -> str | None:
    return _STOP_SIGNAL or ("signal" if run_dispatch.is_stopping() else None)
CHECKPOINT_STEER = f"""\
Stop new work now: this session has reached its context budget. Finish any operation that
cannot safely be left half-applied, then reply with a message whose first line is
`{CHECKPOINT}`, followed by durable progress, important decisions, and exact continuation
guidance, so that a fresh session can finish this turn without this conversation's history.
"""


# How much of one command a handoff shows: the head of a script the chat wrote says which one it is.
HANDOFF_COMMAND_CHARS = 600


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def chat_route(model: str, vendor: str) -> tuple[str, str]:
    """Return the vendor and its model id for a model named any accepted way.

    Unlike a job, a chat does not follow the vendor of the caller: the model's own name
    decides, so that a trigger file means the same thing whoever starts it.
    """
    named_tier = (model or "").strip().lower() in agent_models.TIER_MODELS
    model_id = agent_models.model_id(model)
    vendor = agent_vendors.vendor_name(vendor)
    if vendor == "home":
        vendor = agent_vendors.home_vendor()
    elif vendor == "cross":
        vendor = agent_vendors.cross_vendor()
    elif vendor == "auto":
        # A tier such as `t3` names no vendor, so inside a chat it means the chat's own.
        in_chat = named_tier and agent_vendors.session_vendor() is not None
        vendor = agent_vendors.home_vendor() if in_chat else agent_models.vendor_of(model_id)
    return vendor, agent_models.peer(model_id, vendor)


# How much a chat may do. Nobody approves a tool call in a chat that runs by itself, so
# each level is a hard limit of Claude Code, not words in the prompt:
# - full: everything (bypassPermissions);
# - no_writes: everything on the machine, but nothing that writes to GitHub or Linear,
#   and no git push or commit (deny rules hold in bypassPermissions, checked 2026-11-30);
# - notes: read the code, the tracker, and the pull request, and write only in its own
#   worktree and the project files: Bash runs in Claude's sandbox, and the tools that
#   change files are not there.
# Antigravity runs only `full` and `no_writes`; its `no_writes` denies only the tracker's
# tools that write, not git push or GitHub writes.
# A vendor's `CHAT_ACCESS` names the levels it runs, and its `chat_command` enforces them.
ACCESS = ("full", "no_writes", "notes")
def access_of(record: dict[str, Any]) -> str:
    """The level of a chat; a record from before levels says only whether it was unlimited."""
    return str(record.get("access") or ("full" if record.get("unrestricted") else "default"))


def _child_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    env = agent_vendors.scrub_env(os.environ)
    env["AGENT_RUNNER_HEADLESS_CHAT"] = "1"
    if extra_env:
        for key, value in extra_env.items():
            if key not in agent_vendors.SESSION_VARS and value is not None:
                env[str(key)] = str(value)
    return env


def _supervised(
    record: dict[str, Any], binary: str, first: bool, prompt: str, files: dict[str, Path], timeout: float,
    *, extra_env: dict[str, str] | None = None,
) -> tuple[int | None, str, str | None, list[dict[str, Any]], str | None, dict[str, int] | None]:
    """Run one turn of a chat under its context budget, as a job runs: past the soft limit a
    CLI that takes a message while it runs is asked for a checkpoint, and past the hard limit, or the
    grace after the request, the session stops. A fresh session then goes on from the
    checkpoint, or from what the stopped one's event log shows it did, and becomes the chat's
    session; one that only read the same files again ends the turn.
    Return the last session's exit code, output, and session, the sessions that were
    rotated, `timed_out` or `context_exhausted` when the turn ended so, and fallback step usage."""
    vendor = agent_vendors.get(record["vendor"])
    soft, hard, grace, attempts = vendor.CHAT_BUDGETS[record.get("profile") or DEFAULT_PROFILE]
    environment = {**_child_env(extra_env), **vendor.run_environment(hard)}
    steer = CHECKPOINT_STEER if vendor.STEERS else None
    deadline = time.monotonic() + timeout
    message, rotated = prompt, []
    last_usage: dict[str, int] | None = None
    handoff: dict[str, Any] | None = None
    # What every session of the turn did, and the last checkpoint, for whoever goes on when none of them finished.
    log: dict[str, Any] | None = None
    checkpoint = ""
    for number in range(1, attempts + 1):
        if _stop_signal():
            return None, "", None, rotated, "stopped", last_usage
        # A session after the first one runs in the worktree the first one made.
        made = Path(record["cwd"]) != Path(record["workspace"])
        run = cli_supervisor.supervise_cli(
            vendor.chat_command(binary, {**record, "worktree": None} if made else record, first, access_of(record)),
            vendor=vendor,
            cwd=record["cwd"], env=environment, prompt=message, limits=(soft, hard, float(grace)), steer=steer,
            signal_name=_stop_signal, deadline=deadline,
        )
        if run.usage is not None:
            last_usage = run.usage
        record["context_tokens"] = run.context_peak
        with files["output"].open("a", encoding="utf-8") as out:
            out.write(run.stdout)
        with files["stderr"].open("a", encoding="utf-8") as err:
            err.write(run.stderr)
        if first and vendor.MAKES_WORKTREE and record["worktree"] and not made:
            # Claude Code keeps a session with the folder it ran in, so later sessions run in
            # the worktree it made, when the first one got far enough to make it.
            copy = Path(record["workspace"]) / ".claude" / "worktrees" / record["worktree"]
            if copy.is_dir():
                record["cwd"] = str(copy)
        did = cli_supervisor.handoff(vendor, run.stdout, run.text)
        log = cli_supervisor.merge_handoffs(log, did)
        if run.stopped in ("signal", "timeout"):
            _write_handoff(files["handoff"], checkpoint, log)
            if run.stopped == "signal":
                return run.returncode, run.stdout, run.session, rotated, "stopped", last_usage
            return None, run.stdout, run.session, rotated, "timed_out", last_usage
        carry: dict[str, Any] | None = None
        if run.stopped == "context":
            # A session stopped before a checkpoint hands over what its event log shows it did.
            stopped = did
            if cli_supervisor.looping(handoff, stopped):
                rotated.append({"session": run.session, "context_peak_tokens": run.context_peak,
                                "ended": "interrupted_for_context"})
                _write_handoff(files["handoff"], checkpoint, log)
                return run.returncode, run.stdout, run.session, rotated, "context_exhausted", last_usage
            carry = handoff = cli_supervisor.merge_handoffs(handoff, stopped)
        elif run.steered:
            reply = str(vendor.parse_chat(run.stdout).get("result") or "")
            if reply.lstrip().startswith(CHECKPOINT):
                carry = {"kind": "checkpoint", "text": reply.strip()}
                checkpoint = carry["text"]
        if carry is None:
            return run.returncode, run.stdout, run.session, rotated, None, last_usage
        rotated.append({"session": run.session, "context_peak_tokens": run.context_peak,
                        "ended": "checkpoint" if carry["kind"] == "checkpoint" else "interrupted_for_context"})
        # The next session is a new one, in the folder this one worked in; it gets the
        # turn's message again, so that a skill's command stays its first word.
        first = True
        message = (f"{prompt}\n\nA previous session of this chat stopped at its context budget "
                   f"(attempt {number} of {attempts}). Continue from only this handoff; do not infer "
                   f"or request its dialogue history:\n{json.dumps(carry, ensure_ascii=False)}")
    _write_handoff(files["handoff"], checkpoint, log)
    return run.returncode, run.stdout, run.session, rotated, "context_exhausted", last_usage


def _write_handoff(path: Path, checkpoint: str, log: dict[str, Any]) -> None:
    """What a chat did in a turn it did not finish, for a fresh chat to read."""
    commands = [f"{command[:HANDOFF_COMMAND_CHARS]}\n... [{len(command) - HANDOFF_COMMAND_CHARS} more characters]"
                if len(command) > HANDOFF_COMMAND_CHARS else command for command in log["commands_run"]]
    parts = ["# What a chat did in a turn it did not finish",
             *([f"## Its last checkpoint\n\n{checkpoint}"] if checkpoint else []),
             *([f"## What it wrote on the way\n\n{log['text']}"] if log["text"] else []),
             *(["## The files it changed\n\n" + "\n".join(f"- {name}" for name in log["files_edited"])] if log["files_edited"] else []),
             *(["## The files it read\n\n" + "\n".join(f"- {item['path']}" for item in log["files_read"])] if log["files_read"] else []),
             *(["## The commands it ran and the tools it called, in order\n\n" + "\n\n".join(f"````\n{command}\n````" for command in commands)] if commands else [])]
    path.write_text("\n\n".join(parts) + "\n", encoding="utf-8")


def crowded(record: dict[str, Any]) -> bool:
    """Whether a chat has used more than half of what a session may hold, however its turn ended. On 2026-12-23 a
    chat that went on with a new step at 125k of 155k tokens was out of room within a minute, before any work on it."""
    soft = agent_vendors.get(record["vendor"]).CHAT_BUDGETS[record.get("profile") or DEFAULT_PROFILE][0] if record.get("vendor") else 0
    return bool(soft) and int(record.get("context_tokens") or 0) > soft / 2


def _make_worktree(workspace: str, name: str, ref: str | None = None, *, link_deps: bool = False) -> str:
    """Make the worktree of a chat in Python, where Claude Code would put it and on the
    branch it would name, so that cleaning finds it the same way."""
    copy = Path(workspace) / ".claude" / "worktrees" / name
    cmd = ["git", "-C", workspace, "worktree", "add", "-b", f"worktree-{name}", str(copy)]
    if ref:
        cmd.append(ref)
    made = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if made.returncode != 0:
        raise agent_models.RunnerError(
            f"cannot make the worktree {copy}: {(made.stdout.strip().splitlines() or ['git failed'])[-1]}")
    if link_deps:
        run_dispatch.populate_worktree_dependencies(Path(workspace), copy, hardlink=True)
    return str(copy)


def _remove_ephemeral_worktree(workspace: str, copy: str, name: str) -> None:
    """Remove an ephemeral worktree created for a one-shot chat, unless a shared stand still bind-mounts it."""
    with contextlib.suppress(Exception):
        import project_stands

        if project_stands.defer_ephemeral_worktree_removal(workspace, copy, name):
            return
    subprocess.run(["git", "-C", workspace, "worktree", "unlock", copy],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "-C", workspace, "worktree", "remove", "--force", copy],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.rmtree(copy, ignore_errors=True)
    subprocess.run(["git", "-C", workspace, "worktree", "prune"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "-C", workspace, "branch", "-D", f"worktree-{name}"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


REPORT_STDOUT_LIMIT = 2000


def _save(path: Path, record: dict[str, Any]) -> None:
    safe_files.atomic_write(path, yaml.safe_dump(record, sort_keys=False, allow_unicode=True))


def _turn(
    run_dir: Path, record: dict[str, Any], prompt: str, timeout_minutes: float,
    *, print_report: bool = False, extra_env: dict[str, str] | None = None,
) -> tuple[int, str]:
    record_path = run_dir / "chat.yaml"
    record["vendor"] = agent_vendors.vendor_name(record["vendor"])
    vendor = agent_vendors.get(record["vendor"])
    with (run_dir / "chat.lock").open("a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise agent_models.RunnerError(f"a turn of this chat is still running: {run_dir}") from exc
        number = len(record["turns"]) + 1
        prev_session = record.get("session")
        first = prev_session is None
        files = {name: run_dir / f"{name}-{number}.{suffix}" for name, suffix in (
            ("prompt", "md"), ("result", "md"), ("output", "jsonl"), ("stderr", "log"), ("handoff", "md"))}
        files["prompt"].write_text(prompt, encoding="utf-8")
        turn: dict[str, Any] = {"number": number, "started": _now(), "status": "running",
                                **{name: str(path) for name, path in files.items() if name != "handoff"}}
        record["turns"].append(turn)
        record["status"] = "running"
        record.pop("finished", None)
        record.pop("error", None)
        _save(record_path, record)

        try:
            code, text, session, rotated, ended, step_usage = _supervised(
                record, agent_vendors.binary(record["vendor"]), first, prompt, files, timeout_minutes * 60,
                extra_env=extra_env,
            )
            parsed = vendor.parse_chat(text)
            if not parsed.get("usage") and step_usage is not None:
                parsed["usage"] = {
                    key: step_usage.get(key, 0)
                    for key in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")
                }
            if ended == "stopped":
                status, error = "stopped", f"stopped by {_stop_signal() or 'signal'}"
            elif ended == "timed_out":
                status, error = "timed_out", f"stopped after {timeout_minutes:g} minutes"
            elif ended == "context_exhausted":
                status, error = "context_exhausted", f"every one of {len(rotated)} sessions reached the context budget"
            elif code != 0 or parsed["error"]:
                tail = files["stderr"].read_text(encoding="utf-8", errors="replace").strip()[-500:]
                # What the application wrote on its way out says why, for example a lost login.
                reason = parsed["error"] or f"exit code {code}"
                status, error = "failed", f"{reason}: {tail}" if code and tail else reason
            else:
                status, error = "completed", None
            # A session the runner stopped printed no result, but a later turn continues it.
            parsed["session"] = parsed.get("session") or session
            if getattr(vendor, "CUMULATIVE_USAGE", False) and isinstance(parsed.get("usage"), dict):
                raw = {k: int(v) for k, v in parsed["usage"].items() if isinstance(v, int) and not isinstance(v, bool)}
                cur, totals = parsed.get("session"), record.setdefault("session_usage", {})
                prior = totals.get(cur) if (not first and cur and cur == prev_session and not rotated) else None
                if isinstance(prior, dict):
                    parsed["usage"] = {k: max(0, v - int(prior.get(k, 0))) for k, v in raw.items()}
                if cur:
                    existing = totals.get(cur) or {}
                    totals[cur] = {k: max(v, int(existing.get(k, 0))) for k, v in raw.items()}
            if parsed.get("session"):
                parsed["result"] = vendor.chat_answer(str(parsed["session"]), turn["started"], parsed.get("result") or "")
            full_report = parsed.get("result") or ""
            files["result"].write_text(full_report, encoding="utf-8")
            if parsed.get("session"):
                record["session"] = parsed["session"]
            if rotated:
                turn["rotated"] = rotated
            if files["handoff"].is_file():
                turn["handoff"] = str(files["handoff"])
            finished = _now()
            turn.update(finished=finished, status=status, exit_code=code, usage=parsed.get("usage"),
                        cost_usd=parsed.get("cost_usd"), error=error)
            record["status"] = status
            if status == "stopped":
                record.update(finished=finished, error=error)
            _save(record_path, record)
        except BaseException as exc:
            if not isinstance(exc, Exception):
                finished = _now()
                sig = _stop_signal() or ("SIGINT" if isinstance(exc, KeyboardInterrupt) else "signal")
                error = f"stopped by {sig}"
                turn.update(finished=finished, status="stopped", error=error)
                record.update(status="stopped", finished=finished, error=error)
                _save(record_path, record)
            raise
    shown_report = full_report
    truncated = False
    if not print_report and len(full_report) > REPORT_STDOUT_LIMIT:
        shown_report = (
            full_report[:REPORT_STDOUT_LIMIT].rstrip()
            + f"\n\n... [truncated {len(full_report) - REPORT_STDOUT_LIMIT} chars; full report saved at {turn['result']}]"
        )
        truncated = True
    summary = {
        "chat": str(run_dir), "vendor": record["vendor"], "model": record["model"],
        "effort": record["effort"], "session": record["session"], "turn": number,
        "status": status, "result": turn["result"], "usage": turn["usage"],
        "cost_usd": turn["cost_usd"], "error": error, "report": shown_report,
        **({"report_truncated": True} if truncated else {}),
    }
    return (0 if status == "completed" else 1), yaml.safe_dump(summary, sort_keys=False, allow_unicode=True)


def _turn_on_opus_past_fable_limit(
    run_dir: Path, record: dict[str, Any], prompt: str, timeout_minutes: float,
    *, print_report: bool = False, extra_env: dict[str, str] | None = None,
) -> tuple[int, str]:
    """Run one turn; when the usage limit of its own model stops it (Fable's), send the same
    message again on the model its vendor names (Opus). A stopped first turn starts over in the same worktree: its message may be a
    skill's command, which must stay the first thing a session gets."""
    code, output = _turn(run_dir, record, prompt, timeout_minutes, print_report=print_report, extra_env=extra_env)
    last = record["turns"][-1]
    fallback = agent_vendors.get(record["vendor"]).limit_fallback(
        record["model"], record["effort"], str(last.get("error") or "")) if last["status"] == "failed" else None
    if fallback is None:
        return code, output
    stopped = {"turn": last["number"], "model": record["model"], "error": last["error"]}
    record.update(model=fallback[0], effort=fallback[1], fable_limit=stopped)
    if len(record["turns"]) == 1:
        record.update(session=None)
        if not record.get("precreated_worktree"):
            record.update(cwd=record["workspace"])
    code, output = _turn(run_dir, record, prompt, timeout_minutes, print_report=print_report, extra_env=extra_env)
    summary = yaml.safe_load(output)
    summary["fable_limit"] = stopped
    return code, yaml.safe_dump(summary, sort_keys=False, allow_unicode=True)


def start(
    *, workspace: str, model: str, effort: str, prompt_file: str, vendor: str = "auto",
    run_dir: str | None = None, name: str | None = None, worktree: str | None = None,
    ref: str | None = None,
    unrestricted: bool = False, access: str | None = None, timeout_minutes: float = DEFAULT_TIMEOUT_MINUTES,
    profile: str = DEFAULT_PROFILE, ephemeral_worktree: bool = False, print_report: bool = False,
    respect_reserve: bool = False, ignore_reserve: bool = False,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, str]:
    stopped = _stop_signal()
    if stopped:
        raise agent_models.RunnerError(f"stopped by {stopped}")
    prompt = Path(prompt_file).read_text(encoding="utf-8")
    access = access or ("full" if unrestricted else "default")
    if access not in (*ACCESS, "default"):
        raise agent_models.RunnerError(f"unsupported access: {access!r}; use one of {', '.join(ACCESS)}")
    if ephemeral_worktree and not worktree:
        raise agent_models.RunnerError("--ephemeral-worktree requires --worktree")
    if ref and not worktree:
        raise agent_models.RunnerError("--ref requires --worktree")
    if not prompt.strip():
        raise agent_models.RunnerError("the prompt is empty")
    if effort not in agent_models.EFFORTS:
        raise agent_models.RunnerError(
            f"unsupported effort: {effort!r}; use one of {', '.join(agent_models.EFFORTS)}")
    if profile not in run_dispatch.PROFILES:
        raise agent_models.RunnerError(f"unsupported profile: {profile!r}; use one of {', '.join(run_dispatch.PROFILES)}")
    folder = Path(workspace).expanduser().resolve()
    if not folder.is_dir():
        raise agent_models.RunnerError(f"workspace is not a folder: {folder}")
    normalized_vendor = agent_vendors.vendor_name(vendor)
    chosen_vendor, chosen_model = chat_route(model, normalized_vendor)
    if access != "default" and access not in agent_vendors.get(chosen_vendor).CHAT_ACCESS:
        able = " or ".join(one.LABEL for one in agent_vendors.VENDORS.values() if access in one.CHAT_ACCESS)
        raise agent_models.RunnerError(
            f"access {access} needs a {able} model: {agent_vendors.label(chosen_vendor)} cannot hold a chat to it")
    target = Path(run_dir).expanduser().resolve() if run_dir else Path(tempfile.mkdtemp(prefix="agent-chat-"))
    target.mkdir(parents=True, exist_ok=True)
    if (target / "chat.yaml").exists():
        raise agent_models.RunnerError(f"{target} already holds a chat; continue it with chat-resume")
    home = agent_vendors.home_vendor()
    cross_from_auto = (agent_vendors.session_vendor() is not None and normalized_vendor == "auto"
                       and chosen_vendor != home and access != "notes")
    check_reserve = (normalized_vendor == "cross" or respect_reserve or cross_from_auto) and not ignore_reserve
    if check_reserve:
        low = usage_limits.below_reserve(chosen_vendor, chosen_model)
        if low is not None:
            if cross_from_auto and not respect_reserve:
                chosen_vendor = home
                chosen_model = agent_models.peer(agent_models.model_id(model), home)
            else:
                note = (
                    f"skipped: {agent_vendors.label(chosen_vendor)} has {low['left']:.0f}% "
                    f"of its {low['window']} limit left, below the {low['reserve']}% reserve"
                )
                record = {
                    "kind": "agent-chat", "schema_version": 1, "vendor": chosen_vendor, "model": chosen_model,
                    "effort": effort, "workspace": str(folder), "cwd": str(folder), "worktree": worktree,
                    "name": name, "access": access, "profile": profile, "session": None,
                    "status": "skipped_reserve", "reserve": low, "note": note, "created": _now(), "turns": [],
                }
                _save(target / "chat.yaml", record)
                summary = {
                    "chat": str(target), "vendor": chosen_vendor, "model": chosen_model,
                    "effort": effort, "session": None, "turn": 0, "status": "skipped_reserve",
                    "reserve": low, "note": note, "error": None, "report": "",
                }
                return 0, yaml.safe_dump(summary, sort_keys=False, allow_unicode=True)
    effort = agent_models.peer_route(agent_models.model_id(model), effort, chosen_vendor)[1]
    precreated = bool(worktree and (
        not agent_vendors.get(chosen_vendor).MAKES_WORKTREE or ephemeral_worktree or ref))
    record: dict[str, Any] = {
        "kind": "agent-chat", "schema_version": 1, "vendor": chosen_vendor, "model": chosen_model,
        "effort": effort, "workspace": str(folder), "cwd": str(folder), "worktree": worktree,
        **({"ref": ref} if ref else {}),
        "name": name, "access": access, "profile": profile, "session": None, "status": "running",
        "created": _now(), "turns": [],
        **({"precreated_worktree": True} if precreated else {}),
        **({"ephemeral_worktree": True} if ephemeral_worktree else {}),
    }
    created_copy: str | None = None
    if precreated and worktree:
        created_copy = _make_worktree(str(folder), worktree, ref=ref, link_deps=ephemeral_worktree)
        record["cwd"] = created_copy
    try:
        return _turn_on_opus_past_fable_limit(
            target, record, prompt, timeout_minutes, print_report=print_report, extra_env=extra_env
        )
    finally:
        if ephemeral_worktree and created_copy and worktree:
            _remove_ephemeral_worktree(str(folder), created_copy, worktree)


def resume(
    *, run_dir: str, prompt_file: str, timeout_minutes: float = DEFAULT_TIMEOUT_MINUTES,
    print_report: bool = False, extra_env: dict[str, str] | None = None,
) -> tuple[int, str]:
    stopped = _stop_signal()
    if stopped:
        raise agent_models.RunnerError(f"stopped by {stopped}")
    prompt = Path(prompt_file).read_text(encoding="utf-8")
    if not prompt.strip():
        raise agent_models.RunnerError("the prompt is empty")
    target = Path(run_dir).expanduser().resolve()
    record = manifest._load_yaml(target / "chat.yaml", "chat record")
    if record.get("kind") != "agent-chat":
        raise agent_models.RunnerError(f"{target / 'chat.yaml'} is not a chat record")
    if record.get("ephemeral_worktree"):
        raise agent_models.RunnerError("cannot resume a chat whose ephemeral worktree was removed on exit")
    if not record.get("session"):
        raise agent_models.RunnerError("this chat has no session to continue: its first turn did not start one")
    return _turn_on_opus_past_fable_limit(
        target, record, prompt, timeout_minutes, print_report=print_report, extra_env=extra_env
    )
