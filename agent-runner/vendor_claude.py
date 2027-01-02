"""Claude Code as a vendor: its session, its transcript, its usage limits, and its CLI."""

from __future__ import annotations

import contextlib
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Iterator

import agent_models
import closed_folders
import safe_files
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


# The CLI in stream-json mode, as `cli_supervisor` drives it. A reply's text comes in whole
# blocks, and the CLI reads a further message while a turn runs.
TEXT_JOIN = "\n"
STEERS = True


def stream_message(text: str) -> str:
    """One user message in the CLI's stream-json input."""
    return json.dumps({"type": "user", "message": {"role": "user", "content": text},
                       "parent_tool_use_id": None, "session_id": ""}) + "\n"


def usage(value: Any) -> dict[str, int]:
    # Claude reports uncached input, cache reads, and cache writes separately;
    # input_tokens here includes all three.
    usage = value if isinstance(value, dict) else {}

    def count(raw: Any) -> int:
        return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0

    cached = count(usage.get("cache_read_input_tokens"))
    cache_write = count(usage.get("cache_creation_input_tokens"))
    input_tokens = count(usage.get("input_tokens")) + cached + cache_write
    output = count(usage.get("output_tokens"))
    details = usage.get("output_tokens_details")
    return {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached,
        "cache_write_input_tokens": cache_write,
        "output_tokens": output,
        "reasoning_output_tokens": count(details.get("thinking_tokens")) if isinstance(details, dict) else 0,
        "total_tokens": input_tokens + output,
    }


def _main_step(event: dict[str, Any]) -> dict[str, Any] | None:
    """The message of a model step of the session itself. A subagent's steps are its own
    context, not the session's."""
    message = event.get("message")
    if event.get("type") != "assistant" or not isinstance(message, dict) or event.get("parent_tool_use_id"):
        return None
    return message


def stream_step(event: dict[str, Any]) -> tuple[int | None, str, str | None, bool, str | None]:
    """Read one stream-json event: the context of a model step, the text it wrote, the
    session it belongs to, whether it is the run's result, and the id of its message."""
    session = event.get("session_id")
    if event.get("type") == "result":
        return None, "", session, True, None
    message = _main_step(event)
    if message is None:
        return None, "", session, False, None
    text = "\n".join(block["text"] for block in message.get("content") or []
                     if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str))
    step = message.get("id")
    return (usage(message.get("usage"))["total_tokens"] or None, text, session, False,
            step if isinstance(step, str) else None)


def stream_actions(event: dict[str, Any]) -> list[tuple[str, str, str]]:
    """The files a model step read or changed, the commands it ran and the tools of a server it called, as commands: kind, target, and line range."""
    message = _main_step(event)
    actions: list[tuple[str, str, str]] = []
    for block in (message or {}).get("content") or []:
        if not isinstance(block, dict) or block.get("type") != "tool_use" or not isinstance(block.get("input"), dict):
            continue
        name, given = block.get("name"), block["input"]
        if name == "Read" and given.get("file_path"):
            offset, limit = given.get("offset"), given.get("limit")
            lines = f"{offset or 1}-{(offset or 1) + limit - 1 if limit else ''}" if offset or limit else ""
            actions.append(("read", str(given["file_path"]), lines))
        elif name == "Bash" and given.get("command"):
            actions.append(("command", str(given["command"]), ""))
        elif name in ("Edit", "Write", "NotebookEdit") and (given.get("file_path") or given.get("notebook_path")):
            actions.append(("edit", str(given.get("file_path") or given.get("notebook_path")), ""))
        elif str(name).startswith("mcp__"):
            actions.append(("command", f"{name} {json.dumps(given, ensure_ascii=False)}", ""))
    return actions


SHOWS_COMPACTIONS = True


def compacted(event: dict[str, Any]) -> str | None:
    """The name of the compaction of its history that this event reports."""
    if event.get("type") != "system" or event.get("subtype") != "compact_boundary":
        return None
    return str(event.get("uuid"))


def stream_outputs(stdout: str) -> list[Any]:
    """The outputs a session tried to return through the CLI's final-output tool, oldest first."""
    outputs: list[Any] = []
    for line in stdout.splitlines():
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            message = _main_step(event) if isinstance(event, dict) else None
            outputs += [block.get("input") for block in (message or {}).get("content") or []
                        if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == "StructuredOutput"]
    return outputs


def step_usage(event: dict[str, Any], steps: dict[str, dict[str, int]]) -> None:
    """Record a step's tokens, so that a run stopped at the hard limit does not report zero."""
    message = _main_step(event)
    if message is not None and isinstance(message.get("usage"), dict):
        steps[str(message.get("id") or event.get("uuid") or len(steps))] = usage(message["usage"])


# Jobs: one task run to its structured output, as `agent_runner` starts it.

MISSING_BINARY = "Claude Code CLI not found on PATH; install it, add `claude` to PATH, or set AGENT_RUNNER_CLAUDE_BIN."
RUNNER_KEY = "claude_bin"

# Claude's sandbox auto-allows plain commands but asks for approval, which a
# headless job cannot give, for shell expansions such as `$?` and for
# `VAR=value` prefixes. A script in the job's scratch directory needs neither.
# The longest a job may let one command run, for a suite that needs it.
JOB_COMMAND_MS = 30 * 60 * 1000
BASH_NOTE = """\
Bash runs in a sandbox with no approval prompts. Run each check as a plain command,
without `$?`, `$VAR`, `$(...)`, `;` chaining, or `VAR=value` prefixes: the exit status
is reported to you. A command runs in the foreground and is stopped after two minutes, so
give a longer one, such as a test suite, its own `timeout`, up to 30 minutes.
If a command is denied, rerun it once in its plainest form before reporting it as not run.
"""
SCRATCH_NOTE = """\
For a check that needs environment variables, pipes, or several steps, write a script in
{scratch} with the Write tool and run `bash {scratch}/<name>.sh`. Put temporary files
there too, never in the worktree. The directory is deleted when the job ends.
"""
# A review job reads GitHub with commands that run outside the sandbox, each held to an allow rule.
HOST_COMMANDS_NOTE = """\
Bash has no network{hosts}, and the repository's .git folder is read-only: read another
revision with `git show <revision>:<path>`. Only these commands reach GitHub, to read it:
{commands}.
Run each alone and directly, not from a script or after `&&`; `gh api` takes a path and no
method or field.
"""
# The sandbox has a loopback of its own and tells programs to go to loopback directly, so a local address outside
# is reached only by a program that is given the proxy (checked with curl and Chromium on sandbox-runtime 0.0.84).
RUNNING_NOTE = """\
From Bash, {hosts} can be reached with any method, only through the sandbox's proxy; every other
address is refused. For an address on this machine a program has to be given the proxy, from a
script: `curl --noproxy '' -x "$HTTP_PROXY" <url>`; in Playwright, with `const p = new
URL(process.env.HTTP_PROXY)`, launch with `proxy: {{ server: p.origin, username:
decodeURIComponent(p.username), password: decodeURIComponent(p.password), bypass: '<-loopback>' }}`.
"""
DOCKER_SOCKETS = ("/var/run/docker.sock", "/run/docker.sock", "~/.docker/run/docker.sock")
# Claude Code system events for a refusal, with and without its own model fallback.
REFUSAL_EVENTS = {"model_refusal_fallback", "model_refusal_no_fallback"}


# The base name of the tracker's MCP server a reader may read; Claude names the server by it.
TRACKER_ENV = "AGENT_RUNNER_TRACKER_MCP"
# Wildcards match inside MCP tool names; a denied tool leaves the tool list (checked on Claude Code 2.1.340).
# Linear renamed its tools from get_issue to RetrieveEntities and the like; rules match the case, so both are named.
TRACKER_READS = ("get_*", "list_*", "search_*", "extract_images", "whoami",
                 "Get*", "List*", "Search*", "Retrieve*", "Query*", "Aggregate*", "Describe*", "ExtractImages",
                 "ViewImage", "ReadFile", "ReadSkillGuide")
MCP_TIMEOUTS = {"MCP_TIMEOUT": "30000", "MCP_TOOL_TIMEOUT": "120000"}


# Claude Code file tools have no OS sandbox, so each mode limits the tool list
# and runs Bash inside Claude's own sandbox. A sandbox that cannot start fails
# the job instead of running unsandboxed. Read-only jobs also deny writes to the
# worktree root by absolute path; a relative "." also blocked Claude's own
# temp files.
PERMISSIONS: dict[str, dict[str, Any]] = {
    "read_only": {
        "tools": "Read,Grep,Glob,Bash",
        # dontAsk would deny every Bash call, including git diff; the sandbox
        # blocks writes and network, and prompts are off.
        "permission_mode": "default",
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": True,
        },
    },
    "workspace_write": {
        "tools": "Read,Grep,Glob,Bash,Edit,Write,NotebookEdit",
        "permission_mode": "acceptEdits",
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": True,
        },
    },
    # A disposable copy that a review job works in: it writes there and nowhere else.
    "review_copy": {
        "tools": "Read,Grep,Glob,Bash,Edit,Write",
        "permission_mode": "acceptEdits",
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": True,
        },
    },
    "danger_full_access": {
        "tools": "Read,Grep,Glob,Bash,Edit,Write,NotebookEdit,WebFetch,WebSearch",
        "permission_mode": "bypassPermissions",
        "sandbox": None,
    },
}


def _writer_sandbox_filesystem(task_path: Path) -> dict[str, list[str]]:
    """Let writers run browser and JVM tests without reaching Docker or the run's files.

    Chrome and JVM self-attach (Mockito) need Unix sockets, and the JVM attach
    socket lives in /tmp. Docker's socket is root-equivalent, and the job's run
    directory holds the manifest and results the writer must not edit.
    """
    temp_roots = {str(Path(path).resolve()) for path in ("/tmp", tempfile.gettempdir()) if Path(path).is_dir()}
    sockets: set[str] = set()
    for candidate in DOCKER_SOCKETS:
        path = Path(candidate).expanduser()
        if path.exists():
            sockets.update({str(path), str(path.resolve())})
    run_root = task_path.parent
    if len(task_path.parents) > 2 and (task_path.parents[2] / "run.yaml").exists():
        run_root = task_path.parents[2]
    return {
        "allowWrite": sorted(temp_roots),
        "denyRead": sorted(sockets),
        "denyWrite": sorted(sockets | {str(run_root.resolve())}),
    }


def _json_file(path: Path) -> dict[str, Any]:
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return {}


def tracker_server() -> str:
    return os.environ.get(TRACKER_ENV) or "linear"


def _tracker_entry(name: str) -> dict[str, Any] | None:
    """The tracker's server as the user's own Claude config or the synced plugin defines it.
    Only a remote entry with nothing but its type and a plain URL is copied: anything else
    may carry a credential of its own."""
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    home = Path(configured).expanduser() if configured else Path.home() / ".claude"
    configs = [Path(configured).expanduser() / ".claude.json"] if configured else []
    configs.append(Path.home() / ".claude.json")
    servers = [_json_file(path).get("mcpServers") for path in configs]
    for path in sorted((home / "plugins" / "synced").glob("**/.mcp.json")):
        data = _json_file(path)
        servers.append(data.get("mcpServers", data))
    for found in servers:
        entry = found.get(name) if isinstance(found, dict) else None
        if isinstance(entry, dict) and _credential_free(entry):
            return entry
    return None


def _credential_free(entry: dict[str, Any]) -> bool:
    url = entry.get("url")
    if set(entry) - {"type", "url"} or entry.get("type") not in ("http", "sse") or not isinstance(url, str):
        return False
    parts = urllib.parse.urlsplit(url)
    return not (parts.username or parts.password or parts.query)


# Read-only commands that the sandbox's own check sends to an approval prompt, which a job
# cannot answer. `gh api` stays a read: a method, a field or an input file is denied wherever
# it stands. Reaching GitHub still depends on the sandbox's network rules.
READER_COMMANDS = ("helm template", "awk", "sed -n", "git archive", "gh api")
GH_API_WRITE_FLAGS = ("-X", "--method", "-f", "-F", "--field", "--raw-field", "--input")
READER_ALLOW = [f"Bash({command}:*)" for command in READER_COMMANDS]
READER_DENY = [rule for flag in GH_API_WRITE_FLAGS for rule in (f"Bash(gh api {flag}*)", f"Bash(gh api * {flag}*)")]


def _common_git_dir(worktree: Path) -> str | None:
    done = subprocess.run(["git", "-C", str(worktree), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                          capture_output=True, text=True, check=False)
    return str(Path(done.stdout.strip()).resolve()) if done.returncode == 0 and done.stdout.strip() else None


def _review_copy_settings(task: dict[str, Any], sandbox: dict[str, Any], task_path: Path, worktree_root: Path) -> dict[str, Any]:
    """The copy is the only place to write: the packet's folders and the .git folder that a linked worktree
    shares with the developer's checkout are closed to writes. The commands that read GitHub run outside the
    sandbox, so that nothing inside it, a script included, has the network."""
    read_dirs = task["workspace"].get("read_dirs", [])
    commands = task["permissions"].get("host_commands", [])
    filesystem = _writer_sandbox_filesystem(task_path)
    shared = _common_git_dir(worktree_root)
    filesystem["denyWrite"] = sorted({*filesystem["denyWrite"], *read_dirs, *([shared] if shared else [])})
    sandbox["filesystem"] = filesystem
    sandbox["network"] = {"allowAllUnixSockets": True, "allowedDomains": task["permissions"].get("read_hosts", [])}
    sandbox["excludedCommands"] = [f"{command} *" for command in commands]
    allow = dict.fromkeys([*READER_ALLOW, *(f"Bash({command}:*)" for command in commands),
                           *(f"Read(/{folder}/**)" for folder in read_dirs)])
    return {"sandbox": sandbox, "permissions": {"allow": list(allow), "deny": list(READER_DENY)}}


def _tracker_permissions(name: str) -> dict[str, list[str]]:
    return {"allow": ["ToolSearch", *(f"mcp__{name}__{tool}" for tool in TRACKER_READS)],
            "deny": [f"mcp__{name}__*diff*", f"mcp__{name}__*Diff*", *(f"mcp__{name}__{verb}*" for verb in LINEAR_WRITES)]}


def job_configuration(task: dict[str, Any], task_path: Path, worktree_root: Path) -> dict[str, Any]:
    """How a job of this task runs: its tools, its permission mode, its sandbox, and the
    tracker server a reader may read, by name."""
    sandbox_mode = task["permissions"]["sandbox_mode"]
    permissions = PERMISSIONS[sandbox_mode]
    sandbox = dict(permissions["sandbox"]) if permissions["sandbox"] else None
    if sandbox_mode == "read_only":
        sandbox["filesystem"] = {"denyWrite": [str(worktree_root)]}
    elif sandbox_mode == "workspace_write":
        hosts = task["permissions"].get("read_hosts")
        sandbox["network"] = {"allowAllUnixSockets": True, **({"allowedDomains": hosts} if hosts else {})}
        sandbox["filesystem"] = _writer_sandbox_filesystem(task_path)
    settings: dict[str, Any] = {"sandbox": sandbox} if sandbox else {}
    if sandbox_mode == "read_only":
        settings["permissions"] = {"allow": list(READER_ALLOW), "deny": list(READER_DENY)}
    elif sandbox_mode == "review_copy":
        settings = _review_copy_settings(task, sandbox, task_path, worktree_root)
    closed = closed_folders.closed(task["workspace"])
    if sandbox and closed:
        # For the shell: the file tools reach a folder that the job was not given only with an approval, and nobody gives one.
        sandbox["filesystem"]["denyRead"] = [*sandbox["filesystem"].get("denyRead", []), *closed]
        sandbox["filesystem"]["allowRead"] = closed_folders.reopened(task)
    tools, tracker = permissions["tools"], None
    if task["permissions"].get("tracker_access") == "read_only" and _tracker_entry(tracker_server()):
        tracker = tracker_server()
        tools += ",ToolSearch"
        allowed = settings.setdefault("permissions", {"allow": [], "deny": []})
        tracker_rules = _tracker_permissions(tracker)
        allowed["allow"] = [*tracker_rules["allow"], *allowed["allow"]]
        allowed["deny"] = [*tracker_rules["deny"], *allowed["deny"]]
    claims_dir = task["job"].get("claims_dir")
    if claims_dir:
        # The shell cannot write a file under the read-only sandbox, so a job keeps its
        # claims with the file-writing tool, allowed in that one directory only. The rule
        # must be an Edit rule with an absolute path written with a leading "//".
        tools += "" if "Write" in tools.split(",") else ",Write"
        allowed = settings.setdefault("permissions", {"allow": [], "deny": []})
        allowed["allow"] = [*allowed.get("allow", []), f"Edit(/{claims_dir}/**)"]
    return {
        "tools": tools,
        "permission_mode": permissions["permission_mode"],
        "permission_prompts": "none",
        "settings": settings or None,
        "strict_mcp_config": True,
        "tracker": tracker,
        "claims_dir": claims_dir,
        # A job that runs out of context is asked for its output in its own session.
        "session_persistence": True,
        "context_rotation": True,
    }


def job_launch(
    binary: str,
    task: dict[str, Any],
    configuration: dict[str, Any],
    *,
    schema: dict[str, Any],
    instructions: str,
    worker_prompt: str,
    scratch: str | None,
    private: str,
    resume_session: str | None,
    wrapup: bool = False,
) -> tuple[list[str], str]:
    """The command of one attempt of a job and the message that starts it. A wrap-up turn
    resumes the attempt's session with the same tools and servers, all of them denied,
    which keeps the session's prompt cache. The tracker's server file sits in `private`,
    a directory only the runner's user reads and no job is pointed at."""
    note = BASH_NOTE + (SCRATCH_NOTE.format(scratch=scratch) if scratch else "")
    hosts = task["permissions"].get("read_hosts")
    if task["permissions"].get("host_commands"):
        note += HOST_COMMANDS_NOTE.format(
            hosts=f" but the proxy's way to {', '.join(hosts)}" if hosts else "",
            commands=", ".join(f"`{item}`" for item in task["permissions"]["host_commands"]))
    if hosts:
        note += RUNNING_NOTE.format(hosts=", ".join(hosts))
    command = [binary, "-p"]
    if resume_session:
        command += ["--resume", resume_session]
    command += [
        # Stream input lets the runner send the checkpoint request while the job runs.
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--verbose",
        "--json-schema", json.dumps(schema),
        "--model", task["agent"]["model"],
        "--effort", task["agent"]["reasoning_effort"],
        "--append-system-prompt", f"{instructions}\n{note}",
        "--tools", configuration["tools"],
        "--permission-mode", configuration["permission_mode"],
        "--permission-prompts", configuration["permission_prompts"],
        "--strict-mcp-config",
        "--disable-slash-commands",
    ]
    tracker = configuration["tracker"]
    entry = _tracker_entry(tracker) if tracker else None
    if entry:
        servers = Path(private) / "mcp.json"
        if not servers.exists():
            safe_files.atomic_write(servers, json.dumps({"mcpServers": {tracker: entry}}))
        command += ["--mcp-config", str(servers)]
    settings = configuration["settings"]
    if wrapup:
        settings = {**(settings or {}), "permissions": {"deny": [*configuration["tools"].split(","), "mcp__*"]}}
    if settings is not None:
        command += ["--settings", json.dumps(settings)]
    if scratch:
        command += ["--add-dir", scratch]
    if configuration.get("claims_dir"):
        command += ["--add-dir", configuration["claims_dir"]]
    # Without this a read-only job cannot open files outside its worktree, such as
    # the screenshots a visual-review job inspects.
    # A review job may edit files, also in an added directory, so a rule opens the packet's folders to it instead.
    for directory in [] if task["permissions"]["sandbox_mode"] == "review_copy" else task["workspace"].get("read_dirs", []):
        command += ["--add-dir", directory]
    return command, worker_prompt


def _results(stdout: str) -> list[dict[str, Any]]:
    """The result events of a stream-json run, one for each of its turns."""
    found = []
    for line in stdout.splitlines():
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            if isinstance(event, dict) and event.get("type", "result") == "result":
                found.append(event)
    return found


def result(stdout: str) -> dict[str, Any] | None:
    """The last result event of a stream-json run; system events may follow it."""
    return next(reversed(_results(stdout)), None)


def _run_usage(stdout: str) -> dict[str, int]:
    """The tokens of all turns: each result counts its own turn only, while its cost is that of the run so far."""
    turns = [usage(event.get("usage")) for event in _results(stdout)]
    return {key: sum(turn[key] for turn in turns) for key in usage(None)}


def _with_compactions(tokens: dict[str, int], entry: dict[str, Any]) -> dict[str, int]:
    """`tokens` with the counts of the job model's `modelUsage` entry, which also has what the run's
    compactions spent; no result's `usage` does."""
    counted = usage({
        "input_tokens": entry.get("inputTokens"), "cache_read_input_tokens": entry.get("cacheReadInputTokens"),
        "cache_creation_input_tokens": entry.get("cacheCreationInputTokens"), "output_tokens": entry.get("outputTokens"),
    })
    # The entry has no thinking tokens of its own.
    return {**counted, "reasoning_output_tokens": tokens["reasoning_output_tokens"]}


def _refused(stdout: str) -> bool:
    """Tell whether a safety refusal stopped the run, in any message or Claude Code event."""
    for line in stdout.splitlines():
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            if not isinstance(event, dict):
                continue
            message = event.get("message")
            reasons = {event.get("stop_reason"), message.get("stop_reason") if isinstance(message, dict) else None}
            if "refusal" in reasons or event.get("subtype") in REFUSAL_EVENTS:
                return True
    return False


def _fable(model: str) -> bool:
    return model.startswith("claude-fable-")


def run_environment(hard_limit: int, *, job_model: str | None = None, window: int | None = None) -> dict[str, str]:
    """What a run under the runner's context budget gets in its environment; `job_model` is set for a job,
    `window` for one whose history is compacted as it goes."""
    # Else Claude's own compaction waits until past the hard limit, so the runner's rotation comes first.
    environment = {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(window or hard_limit + 20000), **MCP_TIMEOUTS}
    if job_model and _fable(job_model):
        # Dispatch reruns a refused Fable job on its Opus route; Claude Code's own
        # fallback would quietly finish it on a model and effort no route chose.
        environment["CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK"] = "1"
    if job_model:
        # Claude Code moves a command that runs long to the background, waits for it after the answer is ready, and
        # then takes one more turn: a verifier whose answer took five minutes ended after 23.
        environment.update(CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1", BASH_MAX_TIMEOUT_MS=str(JOB_COMMAND_MS))
    return environment


def job_result(run: Any, model: str) -> dict[str, Any]:
    """What a finished run says: its session, its tokens, its structured output, and why it failed, if it did."""
    report: dict[str, Any] = {
        "session": None, "usage": None, "context_window": None, "structured_output": None, "failure": None,
    }
    response = result(run.stdout)
    if response is not None:
        model_usage = response.get("modelUsage")
        entry = model_usage.get(model) if isinstance(model_usage, dict) else None
        window = entry.get("contextWindow") if isinstance(entry, dict) else None
        tokens = _run_usage(run.stdout)
        if run.compactions and isinstance(entry, dict):
            tokens = _with_compactions(tokens, entry)
        report.update(
            session=response.get("session_id"),
            usage=tokens,
            context_window=window if isinstance(window, int) and window > 0 else None,
            structured_output=response.get("structured_output"),
        )
    if run.stopped is None:
        if _fable(model) and _refused(run.stdout):
            report["failure"] = ("refusal", "a safety refusal stopped the Claude run")
        elif response is None:
            detail = (run.stderr or run.stdout).strip()[-2000:] or f"exit code {run.returncode}"
            report["failure"] = ("claude_cli", f"Claude Code did not return a JSON result: {detail}")
        elif response.get("is_error") or response.get("subtype") != "success":
            report["failure"] = (
                "worker_turn", str(response.get("result") or response.get("subtype") or "Claude Code run failed"),
            )
    return report


# Chats: a session that takes a message a turn and keeps its history, as `run_chat` starts it.

# The access levels this CLI can hold a chat to; `run_chat.ACCESS` says what each allows.
CHAT_ACCESS = ("full", "no_writes", "notes")
# `--worktree` makes the chat's worktree itself, at `<workspace>/.claude/worktrees/<name>`.
MAKES_WORKTREE = True
LINEAR_SERVERS = ("mcp__linear", "mcp__plugin_linear_linear")
LINEAR_WRITES = ("save", "create", "delete", "update", "merge", "resolve", "submit", "share", "unshare", "mark",
                 "restore", "retire", "prepare", "request",
                 "Add", "Bulk", "Create", "Delete", "Edit", "Enable", "Generate", "Merge", "Pin", "Post", "Prepare",
                 "Remove", "Rerun", "Resolve", "Restore", "Retire", "Retry", "Run", "Save", "Set", "Share", "Submit",
                 "Update", "Upsert")
SHELL_WRITES = (
    "git push", "git commit",
    "gh api", "gh auth", "gh issue", "gh release", "gh repo", "gh secret", "gh variable", "gh label",
    "gh workflow run", "gh run rerun", "gh run cancel",
    *(f"gh pr {verb}" for verb in ("create", "edit", "comment", "review", "merge", "close", "reopen", "ready", "lock", "unlock")),
)
# `git -C x push` and `git --no-pager push` too: a `*` in the middle matches them (checked
# on Claude Code 2.1.332; `Bash(git -C * push:*)` did not).
DENIED = [*(f"Bash({command}:*)" for command in SHELL_WRITES),
          *(f"Bash(git * {verb}{tail})" for verb in ("push", "commit") for tail in ("", " *"))]
NOTES_TOOLS = "Read,Grep,Glob,Bash,ToolSearch,Skill"
# Fable high stands in for Opus xhigh, so a chat that Fable's own usage limit stopped
# goes on Opus one effort higher.
OPUS_EFFORT = {"low": "medium", "medium": "high", "high": "xhigh", "xhigh": "xhigh"}
# Fable has a usage limit of its own, while Opus still runs: "You've hit your Fable
# limit · resets Nov 29, 6am (UTC)". A job stopped by it reruns on the same Opus route.
FABLE_LIMIT = re.compile(r"hit your Fable limit", re.IGNORECASE)
_OPUS, _FABLE = agent_models.TIER_MODELS["t3"], agent_models.TIER_MODELS["t4"]
# Context budget of one job by profile: soft limit, hard limit, grace seconds, attempts.
BUDGETS = {
    "fast": (155000, 180000, 20, 2),
    "standard": (155000, 180000, 30, 3),
    "deep": (210000, 240000, 45, 4),
    "critical": (350000, 400000, 60, 5),
    "exceptional": (220000, 250000, 60, 5),
}
# Readers cannot rotate across sessions like workers and chats, so larger profiles use the 1M window.
READER_BUDGETS = {
    "fast": (155000, 180000, 20, 2),
    "standard": (340000, 400000, 30, 3),
    "deep": (420000, 480000, 45, 4),
    "critical": (480000, 550000, 60, 5),
    "exceptional": (480000, 550000, 60, 5),
}
# The history of a reviewer or a worker is compacted as it goes, at one window for every size: a window of 500k compacts near 467k,
# and after the last compaction it is asked to finish near 430k, which leaves room to answer. Its soft and hard
# limits only stop a CLI that does not compact. Its grace covers its last answer: one with nine claims took two
# minutes, and a job stopped while it writes that answer sends its whole context again, uncached, for the wrap-up turn.
REVIEWER_COMPACTION = {"window_tokens": 500000, "finish_tokens": 430000}
REVIEWER_BUDGETS = {
    "fast": (600000, 680000, 180, 2),
    "standard": (600000, 680000, 180, 3),
    "deep": (600000, 680000, 180, 4),
    "critical": (600000, 680000, 180, 5),
    "exceptional": (600000, 680000, 180, 5),
}
CHAT_BUDGETS = BUDGETS
# Fable high replaces Opus xhigh: it scores higher at about the same cost per task. Its
# safeguards refuse much security work, so a routed Fable job that a safety refusal or
# Fable's own limit stops reruns on the strongest Opus route.
UPGRADES = {(_OPUS, "xhigh"): (_FABLE, "high")}
RERUN_ROUTE = (_OPUS, "xhigh")
RERUN_NOTE = """\
A previous job for this packet ran on Claude Fable and stopped on {why}.
This is the rerun on Claude Opus. The worktree may hold that job's partial edits:
check `git status` before you start.

"""


def job_rerun(model: str, error: dict[str, Any]) -> tuple[tuple[str, str], str, str, str] | None:
    """The route a stopped job reruns on: the route, why, the key the result records it under,
    and the note that opens the rerun's packet. None when the job does not rerun."""
    if not _fable(model):
        return None
    limited = bool(FABLE_LIMIT.search(str(error.get("message") or "")))
    if not limited and error.get("type") != "refusal":
        return None
    why, key = ("Fable's usage limit", "fable_limit") if limited else ("a safety refusal", "refused")
    return RERUN_ROUTE, why, key, RERUN_NOTE.format(why=why)


def _notes_settings() -> str:
    """Bash in the sandbox: it writes only in the worktree and the project files."""
    home = os.environ.get("AGENT_PROJECTS_HOME") or str(Path.home() / "agent-projects")
    return json.dumps({"sandbox": {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
                                   "autoAllowBashIfSandboxed": True, "filesystem": {"allowWrite": [home]}}})


def _tracker_writes() -> list[str]:
    base = tracker_server()
    servers = dict.fromkeys((f"mcp__{base}", f"mcp__plugin_{base}_{base}", *LINEAR_SERVERS))
    return [f"{server}__{verb}*" for server in servers for verb in LINEAR_WRITES]


def chat_command(binary: str, record: dict[str, Any], first: bool, access: str) -> list[str]:
    """The command of one session of a chat, held to its access level by the CLI's own limits."""
    model, effort, session = record["model"], record["effort"], record["session"]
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
    if access != "default":
        command += ["--permission-mode", "bypassPermissions"]
    if access in ("no_writes", "notes"):
        command += ["--disallowedTools", *DENIED, *_tracker_writes()]
    if access == "notes":
        command += ["--tools", NOTES_TOOLS, "--settings", _notes_settings()]
    return command


def parse_chat(text: str) -> dict[str, Any]:
    """What a turn of a chat printed when it ended: its session, its last reply, its tokens, and its error."""
    last = result(text)
    if last is None:
        return {"error": "the Claude run printed no result"}
    error = None
    if last.get("is_error"):
        # Claude Code says `subtype: success` also for a turn that an API error ended.
        subtype = last.get("subtype")
        words = str(last.get("result") or "")[:500]
        error = words if subtype in (None, "success") and words else f"{subtype or 'error'}: {words}"
    tokens = _run_usage(text)
    return {
        "session": last.get("session_id"),
        "result": last.get("result") or "",
        "error": error,
        "usage": {key: tokens[key] for key in (
            "input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")},
        "cost_usd": last.get("total_cost_usd"),
    }


def chat_answer(session: str, started: str, last: str) -> str:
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


def limit_fallback(model: str, effort: str, error: str) -> tuple[str, str] | None:
    """The model and effort a chat goes on with when `error` is the usage limit of its own model."""
    if _fable(model) and FABLE_LIMIT.search(error):
        return agent_models.model_id("opus"), OPUS_EFFORT[effort]
    return None


# Messages: a line for a chat that runs, from a script outside it.

MESSAGE_TOOLS = "ToolSearch,SendMessage"


def running_chats() -> dict[str, str] | None:
    """The chats that run on this machine: the name each has now, by session id; None when
    they cannot be listed. Claude Code keeps listing a chat that it stopped for sitting
    idle, with no process and no status."""
    rows = listed_chats()
    return None if rows is None else {str(row.get("sessionId")): str(row.get("name") or "")
                                      for row in rows if row.get("pid") or row.get("status")}


def listed_chats() -> list[dict[str, Any]] | None:
    """The chats that Claude Code lists on this machine; None when they cannot be listed."""
    try:
        listed = subprocess.run([binary() or PROGRAM, "agents", "--json"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=30)
        return [row for row in json.loads(listed.stdout) if isinstance(row, dict)]
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return None


def message_command(binary: str, chat: dict[str, Any], text: str) -> list[str]:
    """The command that passes `text` to a running chat. Only a chat can write to a chat,
    so a one-shot chat on the cheapest model does it, with no other tool and no settings."""
    prompt = (
        "Send one message to another chat on this machine, then stop.\n\n"
        "1. The tool is SendMessage. If it is not loaded, load it with ToolSearch: `select:SendMessage`.\n"
        f"2. Send the text between the two lines of dashes, unchanged, to the chat named \"{chat['title']}\".\n"
        "3. Answer with one line: `sent` when the tool accepted the message, otherwise `not sent:` and what "
        "the tool said. Try nothing else.\n\n"
        f"---\n{text}\n---\n"
    )
    return [binary, "-p", prompt, "--model", agent_models.cheapest(NAME), "--permission-mode", "bypassPermissions",
            "--tools", MESSAGE_TOOLS, "--strict-mcp-config", "--no-session-persistence", "--setting-sources", ""]
