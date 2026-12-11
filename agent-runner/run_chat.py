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
import re
import shutil
import signal
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

import run_dispatch
import run_manifest as manifest
import usage_limits

EFFORTS = ("low", "medium", "high", "xhigh")
# Fable high stands in for Opus xhigh, so a chat that Fable's own usage limit stopped
# goes on Opus one effort higher.
OPUS_EFFORT = {"low": "medium", "medium": "high", "high": "xhigh", "xhigh": "xhigh"}
BINARIES = {"claude": "AGENT_RUNNER_CLAUDE_BIN", "codex": "AGENT_RUNNER_CODEX_BIN",
            "gemini": "AGENT_RUNNER_ANTIGRAVITY_BIN"}
VENDOR_NAMES = {"claude": "Claude", "codex": "Codex", "gemini": "Antigravity"}
DEFAULT_TIMEOUT_MINUTES = 180.0
# A chat's turns get the context budget of a job of this profile, from run_dispatch.BUDGETS.
DEFAULT_PROFILE = "deep"
# A chat has no structured output, so its checkpoint is a reply that starts with this line.
CHECKPOINT = "CHECKPOINT"
CHECKPOINT_STEER = f"""\
Stop new work now: this session has reached its context budget. Finish any operation that
cannot safely be left half-applied, then reply with a message whose first line is
`{CHECKPOINT}`, followed by durable progress, important decisions, and exact continuation
guidance, so that a fresh session can finish this turn without this conversation's history.
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _binary(vendor: str) -> str:
    if vendor == "gemini":
        found, program = manifest.antigravity_binary(), "agy"
    else:
        found, program = os.environ.get(BINARIES[vendor]) or shutil.which(vendor), vendor
    if not found:
        raise manifest.ManifestError(f"cannot find `{program}`; add it to PATH or set {BINARIES[vendor]}")
    return found


def _in_agent_session() -> bool:
    return bool(
        os.environ.get("ANTIGRAVITY_AGENT") == "1"
        or os.environ.get("CLAUDECODE") == "1"
        or os.environ.get("CODEX_THREAD_ID")
    )


def chat_route(model: str, vendor: str) -> tuple[str, str]:
    """Return the vendor and its model id for a model named any accepted way.

    Unlike a job, a chat does not follow the vendor of the caller: the model's own name
    decides, so that a trigger file means the same thing whoever starts it.
    """
    raw_norm = (model or "").strip().lower()
    model_id = manifest._model_id(model)
    vendor = manifest.vendor_name(vendor)
    if vendor == "home":
        vendor = run_dispatch.home_vendor()
    elif vendor == "cross":
        vendor = run_dispatch.cross_vendor() if run_dispatch.home_vendor() == "claude" else "claude"
    elif vendor == "auto":
        if raw_norm in manifest.TIER_MODELS and _in_agent_session():
            vendor = run_dispatch.home_vendor()
        else:
            vendor = "claude" if model_id.startswith("claude-") else "gemini" if model_id.startswith("gemini-") else "codex"
    return vendor, run_dispatch.vendor_model(model_id, vendor)


# How much a chat may do. Nobody approves a tool call in a chat that runs by itself, so
# each level is a hard limit of Claude Code, not words in the prompt:
# - full: everything (bypassPermissions);
# - no_writes: everything on the machine, but nothing that writes to GitHub or Linear,
#   and no git push or commit (deny rules hold in bypassPermissions, checked 2026-11-30);
# - notes: read the code, the tracker, and the pull request, and write only in its own
#   worktree and the project files: Bash runs in Claude's sandbox, and the tools that
#   change files are not there;
# - message: send one message to another chat, and nothing else.
# Codex and Antigravity have no deny rules, so there only `full` and `no_writes` run, both
# unlimited.
ACCESS = ("full", "no_writes", "notes", "message")
LINEAR_SERVERS = ("mcp__linear", "mcp__plugin_linear_linear")
LINEAR_WRITES = ("save", "create", "delete", "update", "merge", "resolve", "submit", "share", "unshare", "mark",
                 "restore", "retire", "prepare")
SHELL_WRITES = (
    "git push", "git commit",
    "gh api", "gh auth", "gh issue", "gh release", "gh repo", "gh secret", "gh variable", "gh label",
    "gh workflow run", "gh run rerun", "gh run cancel",
    *(f"gh pr {verb}" for verb in ("create", "edit", "comment", "review", "merge", "close", "reopen", "ready", "lock", "unlock")),
)
# `git -C x push` and `git --no-pager push` too: a `*` in the middle matches them (checked
# on Claude Code 2.1.332; `Bash(git -C * push:*)` did not).
DENIED = [*(f"Bash({command}:*)" for command in SHELL_WRITES),
          *(f"Bash(git * {verb}{tail})" for verb in ("push", "commit") for tail in ("", " *")),
          *(f"{server}__{verb}_*" for server in LINEAR_SERVERS for verb in LINEAR_WRITES)]
NOTES_TOOLS = "Read,Grep,Glob,Bash,ToolSearch,Skill"
MESSAGE_TOOLS = "ToolSearch,SendMessage,ListAgents"


def _notes_settings() -> str:
    """Bash in the sandbox: it writes only in the worktree and the project files."""
    home = os.environ.get("AGENT_PROJECTS_HOME") or str(Path.home() / "agent-projects")
    return json.dumps({"sandbox": {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
                                   "autoAllowBashIfSandboxed": True, "filesystem": {"allowWrite": [home]}}})


def access_of(record: dict[str, Any]) -> str:
    """The level of a chat; a record from before levels says only whether it was unlimited."""
    return str(record.get("access") or ("full" if record.get("unrestricted") else "default"))


def _command(record: dict[str, Any], binary: str, first: bool) -> list[str]:
    model, effort, session = record["model"], record["effort"], record["session"]
    if record["vendor"] == "claude":
        command = [binary, "-p"]
        if first:
            if record["worktree"]:
                command += ["--worktree", record["worktree"]]
            if record["name"]:
                command += ["--name", record["name"]]
        else:
            command += ["--resume", session]
        # Stream input lets the runner ask for a checkpoint while the turn runs.
        command += ["--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                    "--model", model, "--effort", effort]
        access = access_of(record)
        if access != "default":
            command += ["--permission-mode", "bypassPermissions"]
        if access in ("no_writes", "notes"):
            command += ["--disallowedTools", *DENIED]
        if access == "notes":
            command += ["--tools", NOTES_TOOLS, "--settings", _notes_settings()]
        if access == "message":
            command += ["--tools", MESSAGE_TOOLS, "--strict-mcp-config", "--no-session-persistence", "--setting-sources", ""]
        return command
    if record["vendor"] == "gemini":
        # Antigravity works in the folder it starts in and has no name for a chat. Without
        # the last flag a run that nobody approves is denied its tools and still exits 0.
        command = [binary, "--input-format", "stream-json", "--output-format", "stream-json",
                   "--model", manifest.gemini_slug(model, effort)]
        if not first:
            command += ["--conversation", session]
        return [*command, "--dangerously-skip-permissions"]
    command = [binary, "exec"] if first else [binary, "exec", "resume", session]
    command += ["--json", "--skip-git-repo-check", "-m", model, "-c", f'model_reasoning_effort="{effort}"']
    if first:
        command += ["-C", record["cwd"]]
        if record["worktree"]:
            command.append("--worktree")
    if access_of(record) != "default":
        command.append("--dangerously-bypass-approvals-and-sandbox")
    # Every application reads the prompt from standard input, so its length and quoting do not matter.
    return [*command, "-"] if record["vendor"] == "codex" else command


def _child_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    env = manifest.scrub_vendor_env(os.environ)
    env["AGENT_RUNNER_HEADLESS_CHAT"] = "1"
    if extra_env:
        for key, value in extra_env.items():
            if key not in manifest.VENDOR_SESSION_VARS and value is not None:
                env[str(key)] = str(value)
    return env


def _run(
    command: list[str], cwd: str, prompt: str, stdout: Path, stderr: Path, timeout: float,
    *, extra_env: dict[str, str] | None = None,
) -> int | None:
    """Run one turn; return its exit code, or None when it was stopped for running too long."""
    environment = _child_env(extra_env)
    with stdout.open("wb") as out, stderr.open("wb") as err:
        process = subprocess.Popen(
            command, cwd=cwd, env=environment, stdin=subprocess.PIPE, stdout=out, stderr=err, start_new_session=True,
        )
        try:
            process.communicate(prompt.encode("utf-8"), timeout=timeout)
            return process.returncode
        except subprocess.TimeoutExpired:
            # The chat starts its own children, so stop the whole process group.
            for sign, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, sign)
                try:
                    process.wait(timeout=wait)
                    break
                except subprocess.TimeoutExpired:
                    continue
            return None


def _worktree_paths(workspace: str) -> set[str]:
    """Return the worktrees Git knows for the repository, or nothing outside Git."""
    listing = subprocess.run(
        ["git", "-C", workspace, "worktree", "list", "--porcelain"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    if listing.returncode != 0:
        return set()
    return {line.split(" ", 1)[1] for line in listing.stdout.splitlines() if line.startswith("worktree ")}


def _supervised(
    record: dict[str, Any], binary: str, first: bool, prompt: str, files: dict[str, Path], timeout: float,
    *, extra_env: dict[str, str] | None = None,
) -> tuple[int | None, str, str | None, list[dict[str, Any]], str | None, dict[str, int] | None]:
    """Run one turn of a Claude or Antigravity chat under its context budget, as a job runs:
    past the soft limit Claude is asked for a checkpoint, and past the hard limit, or the
    grace after the request, the session stops. A fresh session then goes on from the
    checkpoint, or from what the stopped one wrote, and becomes the chat's session.
    Return the last session's exit code, output, and session, the sessions that were
    rotated, `timed_out` or `context_exhausted` when the turn ended so, and fallback step usage."""
    soft, hard, grace, attempts = run_dispatch.chat_budget_for(
        record.get("profile") or DEFAULT_PROFILE, record["vendor"]
    )
    environment = _child_env(extra_env)
    steer = None
    if record["vendor"] == "claude":
        # Claude's own compaction waits until past the hard limit, so the rotation comes first.
        environment["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(hard + 20000)
        steer = CHECKPOINT_STEER
    deadline = time.monotonic() + timeout
    message, rotated = prompt, []
    last_usage: dict[str, int] | None = None
    for number in range(1, attempts + 1):
        # A session after the first one runs in the worktree the first one made.
        made = Path(record["cwd"]) != Path(record["workspace"])
        run = manifest.supervise_cli(
            _command({**record, "worktree": None} if made else record, binary, first), vendor=record["vendor"],
            cwd=record["cwd"], env=environment, prompt=message, limits=(soft, hard, float(grace)), steer=steer, deadline=deadline,
        )
        if run.usage is not None:
            last_usage = run.usage
        with files["output"].open("a", encoding="utf-8") as out:
            out.write(run.stdout)
        with files["stderr"].open("a", encoding="utf-8") as err:
            err.write(run.stderr)
        if first and record["vendor"] == "claude" and record["worktree"] and not made:
            # Claude Code keeps a session with the folder it ran in, so later sessions run in
            # the worktree it made, when the first one got far enough to make it.
            copy = Path(record["workspace"]) / ".claude" / "worktrees" / record["worktree"]
            if copy.is_dir():
                record["cwd"] = str(copy)
        if run.stopped == "timeout":
            return None, run.stdout, run.session, rotated, "timed_out", last_usage
        carry: dict[str, Any] | None = None
        if run.stopped == "context":
            if record["vendor"] == "gemini" and not run.text.strip() and access_of(record) != "full":
                rotated.append({"session": run.session, "context_peak_tokens": run.context_peak,
                                "ended": "interrupted_for_context"})
                return run.returncode, run.stdout, run.session, rotated, "context_exhausted", last_usage
            carry = {"kind": "fallback_partial_agent_output", "text": run.text.strip(),
                     "note": "The prior session crossed its context limit before a checkpoint."}
        elif run.steered:
            reply = str(PARSERS[record["vendor"]](run.stdout).get("result") or "")
            if reply.lstrip().startswith(CHECKPOINT):
                carry = {"kind": "checkpoint", "text": reply.strip()}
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
    return run.returncode, run.stdout, run.session, rotated, "context_exhausted", last_usage


def _make_worktree(workspace: str, name: str, ref: str | None = None, *, link_deps: bool = False) -> str:
    """Make the worktree of a chat in Python, where Claude Code would put it and on the
    branch it would name, so that cleaning finds it the same way."""
    copy = Path(workspace) / ".claude" / "worktrees" / name
    cmd = ["git", "-C", workspace, "worktree", "add", "-b", f"worktree-{name}", str(copy)]
    if ref:
        cmd.append(ref)
    made = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if made.returncode != 0:
        raise manifest.ManifestError(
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


def _json_lines(text: str) -> list[dict[str, Any]]:
    values = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            values.append(value)
    return values


def _parse_claude(text: str) -> dict[str, Any]:
    # In stream-json every event names the session; the result is the turn's end.
    events = [event for event in _json_lines(text) if "session_id" in event and event.get("type") == "result"]
    if not events:
        return {"error": "the Claude run printed no result"}
    last = events[-1]
    usage = last.get("usage") or {}
    cached, write = usage.get("cache_read_input_tokens", 0), usage.get("cache_creation_input_tokens", 0)
    error = None
    if last.get("is_error"):
        # Claude Code says `subtype: success` also for a turn that an API error ended.
        subtype = last.get("subtype")
        text = str(last.get("result") or "")[:500]
        error = text if subtype in (None, "success") and text else f"{subtype or 'error'}: {text}"
    return {
        "session": last.get("session_id"),
        "result": last.get("result") or "",
        "error": error,
        # As in a job's result, input_tokens counts uncached, cached, and cache-write input together.
        "usage": {
            "input_tokens": usage.get("input_tokens", 0) + cached + write,
            "cached_input_tokens": cached,
            "cache_write_input_tokens": write,
            "output_tokens": usage.get("output_tokens", 0),
        },
        "cost_usd": last.get("total_cost_usd"),
    }


def _parse_codex(text: str) -> dict[str, Any]:
    session, result, error = None, "", None
    usage = dict.fromkeys(
        ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens"), 0)
    events = _json_lines(text)
    for event in events:
        kind, item = event.get("type"), event.get("item") or {}
        if kind == "thread.started":
            session = event.get("thread_id")
        elif kind == "item.completed" and item.get("type") == "agent_message":
            result = item.get("text") or ""
        elif kind == "turn.completed":
            for key in usage:
                usage[key] += (event.get("usage") or {}).get(key, 0)
        elif kind in ("turn.failed", "error"):
            detail = event.get("error") or event.get("message") or kind
            error = str(detail.get("message") if isinstance(detail, dict) else detail)[:500]
    if not events:
        error = "the Codex run printed no events"
    return {"session": session, "result": result, "error": error, "usage": usage, "cost_usd": None}


def _parse_gemini(text: str) -> dict[str, Any]:
    last = manifest.gemini_result(text)
    if last is None:
        return {"error": "the Antigravity run printed no result"}
    usage = manifest.gemini_usage(last.get("usage"))
    error = None
    if last.get("status") != "SUCCESS":
        # The application's own words, such as "authentication failed or timed out".
        error = str(last.get("error") or last.get("status") or "error")[:500]
    return {
        "session": last.get("conversation_id"),
        "result": last.get("response") or "",
        "error": error,
        "usage": {key: usage[key] for key in (
            "input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")},
        "cost_usd": None,
    }


PARSERS = {"claude": _parse_claude, "codex": _parse_codex, "gemini": _parse_gemini}


def _save(path: Path, record: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(yaml.safe_dump(record, sort_keys=False, allow_unicode=True), encoding="utf-8")
    os.replace(temporary, path)


def _main_answer(session: str, started: str, last: str) -> str:
    """The answer of a Claude turn. Claude Code prints only the text of the turn's very
    last reply, and a run that left a background command going replies once more when it
    ends: one review's result was only its answer to its own timer, and the report was in
    the transcript. So the longest reply of this turn in the session's transcript is the
    answer, and a different last reply follows it under a rule."""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    replies: list[str] = []
    for path in home.glob(f"projects/*/{session}.jsonl"):
        with contextlib.suppress(OSError):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                with contextlib.suppress(ValueError, AttributeError, TypeError):
                    entry = json.loads(line)
                    if entry.get("type") != "assistant" or str(entry.get("timestamp") or "") < started:
                        continue
                    replies += [block["text"] for block in entry["message"].get("content") or []
                                if isinstance(block, dict) and block.get("type") == "text" and block.get("text")]
    main = max(replies, key=len, default="")
    if len(main) <= len(last) or main.strip() in last:
        return last
    return main if not last.strip() or last.strip() in main else f"{main}\n\n---\n\n{last}"


def _gemini_main_answer(session: str, last: str) -> str:
    """Extract the final report of an Antigravity turn without glued reactive-wakeup blurbs.
    `agy --output-format stream-json` concatenates every assistant reply of a multi-wakeup turn
    into `result.response` (e.g. 'Waiting for diff-review passes...\\n### Verdict...')."""
    path = manifest._antigravity_transcript(session)
    if path is None:
        return last
    replies: list[str] = []
    with contextlib.suppress(manifest.ManifestError, OSError):
        for entry in manifest._antigravity_entries(path):
            etype = entry.get("type")
            if etype == "USER_INPUT" and entry.get("source") in (None, "USER_EXPLICIT"):
                replies.clear()
            elif etype == "PLANNER_RESPONSE":
                content = entry.get("content")
                if isinstance(content, str) and content.strip():
                    replies.append(content.strip())
    if len(replies) < 2:
        return replies[0] if len(replies) == 1 and len(replies[0]) >= len(last.strip()) else last
    final_reply = replies[-1]
    structured = [r for r in replies if re.search(r"(?m)^#{2,3}\s+\S", r)]
    main = max(structured, key=len, default="")
    if main and main != final_reply and len(main) > len(final_reply):
        return f"{main}\n\n---\n\n{final_reply}"
    return final_reply


def _turn(
    run_dir: Path, record: dict[str, Any], prompt: str, timeout_minutes: float,
    *, print_report: bool = False, extra_env: dict[str, str] | None = None,
) -> tuple[int, str]:
    record_path = run_dir / "chat.yaml"
    record["vendor"] = manifest.vendor_name(record["vendor"])
    with (run_dir / "chat.lock").open("a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise manifest.ManifestError(f"a turn of this chat is still running: {run_dir}") from exc
        number = len(record["turns"]) + 1
        first = record["session"] is None
        files = {name: run_dir / f"{name}-{number}.{suffix}" for name, suffix in (
            ("prompt", "md"), ("result", "md"), ("output", "jsonl"), ("stderr", "log"))}
        files["prompt"].write_text(prompt, encoding="utf-8")
        turn: dict[str, Any] = {"number": number, "started": _now(), "status": "running",
                                **{name: str(path) for name, path in files.items()}}
        record["turns"].append(turn)
        record["status"] = "running"
        _save(record_path, record)

        binary = _binary(record["vendor"])
        ended, rotated, step_usage = None, [], None
        if record["vendor"] == "codex":
            precreated = Path(record["cwd"]) != Path(record["workspace"])
            managed = first and bool(record["worktree"]) and not precreated
            before = _worktree_paths(record["workspace"]) if managed else set()
            # A first turn starts in the repository folder, or in the worktree made for it.
            cmd_record = {**record, "worktree": None} if precreated else record
            code = _run(_command(cmd_record, binary, first), record["cwd"], prompt,
                        files["output"], files["stderr"], timeout_minutes * 60, extra_env=extra_env)
            if managed:
                # Codex names its managed worktree itself and does not print the path, so
                # it is the one that appeared during the turn. With none or several, later
                # turns stay in the repository folder.
                made = sorted(_worktree_paths(record["workspace"]) - before)
                if len(made) == 1 and Path(made[0]).is_dir():
                    record["cwd"] = made[0]
            text, session = files["output"].read_text(encoding="utf-8", errors="replace"), None
            ended = "timed_out" if code is None else None
        else:
            code, text, session, rotated, ended, step_usage = _supervised(
                record, binary, first, prompt, files, timeout_minutes * 60, extra_env=extra_env
            )
        parsed = PARSERS[record["vendor"]](text)
        if not parsed.get("usage") and step_usage is not None:
            parsed["usage"] = {
                key: step_usage.get(key, 0)
                for key in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")
            }
        if ended == "timed_out":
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
        if record["vendor"] == "claude" and parsed.get("session") and access_of(record) != "message":
            parsed["result"] = _main_answer(str(parsed["session"]), turn["started"], parsed.get("result") or "")
        elif record["vendor"] == "gemini" and parsed.get("session"):
            parsed["result"] = _gemini_main_answer(str(parsed["session"]), parsed.get("result") or "")
        full_report = parsed.get("result") or ""
        files["result"].write_text(full_report, encoding="utf-8")
        if parsed.get("session") and access_of(record) != "message":
            record["session"] = parsed["session"]
        if rotated:
            turn["rotated"] = rotated
        turn.update(finished=_now(), status=status, exit_code=code, usage=parsed.get("usage"),
                    cost_usd=parsed.get("cost_usd"), error=error)
        record["status"] = status
        _save(record_path, record)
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
    """Run one turn; when Fable's own usage limit stops it, send the same message again on
    Opus. A stopped first turn starts over in the same worktree: its message may be a
    skill's command, which must stay the first thing a session gets."""
    code, output = _turn(run_dir, record, prompt, timeout_minutes, print_report=print_report, extra_env=extra_env)
    last = record["turns"][-1]
    if not (record["vendor"] == "claude" and record["model"].startswith("claude-fable-")
            and last["status"] == "failed" and run_dispatch.FABLE_LIMIT.search(str(last.get("error") or ""))):
        return code, output
    stopped = {"turn": last["number"], "model": record["model"], "error": last["error"]}
    record.update(model=chat_route("opus", "claude")[1], effort=OPUS_EFFORT[record["effort"]],
                  fable_limit=stopped)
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
    prompt = Path(prompt_file).read_text(encoding="utf-8")
    access = access or ("full" if unrestricted else "default")
    if access not in (*ACCESS, "default"):
        raise manifest.ManifestError(f"unsupported access: {access!r}; use one of {', '.join(ACCESS)}")
    if ephemeral_worktree and not worktree:
        raise manifest.ManifestError("--ephemeral-worktree requires --worktree")
    if ref and not worktree:
        raise manifest.ManifestError("--ref requires --worktree")
    if not prompt.strip():
        raise manifest.ManifestError("the prompt is empty")
    if effort not in EFFORTS:
        raise manifest.ManifestError(f"unsupported effort: {effort!r}; use one of {', '.join(EFFORTS)}")
    if profile not in run_dispatch.BUDGETS:
        raise manifest.ManifestError(f"unsupported profile: {profile!r}; use one of {', '.join(run_dispatch.BUDGETS)}")
    folder = Path(workspace).expanduser().resolve()
    if not folder.is_dir():
        raise manifest.ManifestError(f"workspace is not a folder: {folder}")
    normalized_vendor = manifest.vendor_name(vendor)
    chosen_vendor, chosen_model = chat_route(model, normalized_vendor)
    if chosen_vendor != "claude" and access in ("notes", "message"):
        raise manifest.ManifestError(
            f"access {access} needs a Claude model: {VENDOR_NAMES[chosen_vendor]} cannot hold a chat to it")
    target = Path(run_dir).expanduser().resolve() if run_dir else Path(tempfile.mkdtemp(prefix="agent-chat-"))
    target.mkdir(parents=True, exist_ok=True)
    if (target / "chat.yaml").exists():
        raise manifest.ManifestError(f"{target} already holds a chat; continue it with chat-resume")
    home = run_dispatch.home_vendor()
    cross_from_auto = _in_agent_session() and normalized_vendor == "auto" and chosen_vendor != home and access not in ("notes", "message")
    check_reserve = (normalized_vendor == "cross" or respect_reserve or cross_from_auto) and not ignore_reserve
    if check_reserve:
        low = usage_limits.below_reserve(chosen_vendor, chosen_model)
        if low is not None:
            if cross_from_auto and not respect_reserve:
                chosen_vendor = home
                chosen_model = run_dispatch.vendor_model(manifest._model_id(model), home)
            else:
                note = (
                    f"skipped: {VENDOR_NAMES.get(chosen_vendor, chosen_vendor)} has {low['left']:.0f}% "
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
    precreated = bool(worktree and (chosen_vendor == "gemini" or ephemeral_worktree or ref))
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
    prompt = Path(prompt_file).read_text(encoding="utf-8")
    if not prompt.strip():
        raise manifest.ManifestError("the prompt is empty")
    target = Path(run_dir).expanduser().resolve()
    record = manifest._load_yaml(target / "chat.yaml", "chat record")
    if record.get("kind") != "agent-chat":
        raise manifest.ManifestError(f"{target / 'chat.yaml'} is not a chat record")
    if access_of(record) == "message":
        raise manifest.ManifestError("cannot resume a message-only chat: it runs with --no-session-persistence")
    if record.get("ephemeral_worktree"):
        raise manifest.ManifestError("cannot resume a chat whose ephemeral worktree was removed on exit")
    if not record.get("session"):
        raise manifest.ManifestError("this chat has no session to continue: its first turn did not start one")
    return _turn_on_opus_past_fable_limit(
        target, record, prompt, timeout_minutes, print_report=print_report, extra_env=extra_env
    )
