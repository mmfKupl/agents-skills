"""Antigravity as a vendor (`gemini`): its session, its transcript, its usage limits, and its CLI."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterator

import agent_models
import closed_folders
import compaction
from agent_models import LimitsError, RunnerError

NAME = "gemini"
LABEL = "Antigravity"
PROGRAM = "agy"
BINARY_ENV = "AGENT_RUNNER_ANTIGRAVITY_BIN"
# What marks a process as started from this vendor's chat, or was set for that one session;
# a child run must not inherit it.
SESSION_VARS = (
    "AGY_CLI_AUTO_COMPACT_OVERRIDE",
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


def in_session(env: dict[str, str]) -> bool:
    return env.get("ANTIGRAVITY_AGENT") == "1" or bool(env.get("ANTIGRAVITY_CONVERSATION_ID"))


def session_id(env: dict[str, str]) -> str | None:
    return env.get("ANTIGRAVITY_CONVERSATION_ID") or None


def binary() -> str | None:
    """The Antigravity CLI. Another `agy`, in `~/.antigravity` or in an application
    bundle, opens the desktop application instead, so the CLI's own place wins over
    such a hit on PATH."""
    named = os.environ.get(BINARY_ENV)
    if named:
        return named
    found = shutil.which(PROGRAM)
    own = Path.home() / ".local" / "bin" / PROGRAM
    desktop = found is None or ".app/" in found or "/.antigravity/" in found
    return str(own) if desktop and os.access(own, os.X_OK) else found


def _roots() -> list[Path]:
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


def transcript(conversation_id: str) -> Path | None:
    if not conversation_id:
        return None
    for root in _roots():
        logs = root / "brain" / conversation_id / ".system_generated" / "logs"
        for filename in ("transcript_full.jsonl", "transcript.jsonl"):
            candidate = logs / filename
            if candidate.is_file():
                return candidate
    return None


def entries(path: Path) -> Iterator[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise RunnerError(f"cannot read transcript {path}: {exc}") from exc
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            yield entry


EFFORT_SUFFIX = re.compile(r"-(none|low|medium|high|xhigh|max)$")


def _entry_model(entry: dict[str, Any]) -> tuple[str, str, str | None] | None:
    if entry.get("type") != "PLANNER_RESPONSE":
        return None
    raw = entry.get("model")
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip()
    effort_match = EFFORT_SUFFIX.search(cleaned.lower())
    effort = effort_match.group(1) if effort_match else None
    normalized = agent_models.model_id(cleaned)
    return (normalized, cleaned, effort) if agent_models.known(normalized) else None


def user_text(entry: dict[str, Any]) -> str:
    if entry.get("type") != "USER_INPUT" or entry.get("source") not in (None, "USER_EXPLICIT"):
        return ""
    content = entry.get("content")
    if not isinstance(content, str):
        return ""
    match = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", content, re.DOTALL)
    if match:
        content = match.group(1)
    return content


def result(stdout: str) -> dict[str, Any] | None:
    """What a stream-json run of the Antigravity CLI ended with: its last `result` event."""
    for line in reversed(stdout.splitlines()):
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            if isinstance(event, dict) and event.get("event") == "result" and isinstance(event.get("result"), dict):
                return event["result"]
    return None


# Every result reports the whole conversation's tokens, so a wrap-up turn's usage replaces
# the work's instead of adding to it.
CUMULATIVE_USAGE = True


def usage(value: Any) -> dict[str, int]:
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


def main_model(conversation_id: str) -> dict[str, Any] | None:
    """The model the chat answered with last, or None when the chat has no transcript here."""
    path = transcript(conversation_id)
    if path is None:
        return None
    recorded = [model for model in map(_entry_model, entries(path)) if model]
    if not recorded:
        raise RunnerError("the Antigravity transcript does not record the current model")
    normalized, raw, effort = recorded[-1]
    return {"vendor": NAME, "model": normalized, "raw_model": raw, "effort": effort}


def human_messages(conversation_id: str) -> list[tuple[str, str]]:
    """What the person wrote in the chat, oldest first: `(turn id, text)`."""
    path = transcript(conversation_id)
    if path is None:
        return []
    found = []
    for index, entry in enumerate(entries(path)):
        text = user_text(entry).strip()
        if text:
            step = entry.get("step_index")
            found.append((str(step if step is not None else index), text))
    return found


def main_usage(conversation_id: str) -> dict[str, int] | None:
    """What the chat has spent so far, for its row in a run's usage table."""
    path = transcript(conversation_id)
    if path is None:
        return None
    usage = dict.fromkeys(("uncached", "cached", "write", "output", "reasoning"), 0)
    requests = 0
    for entry in entries(path):
        if entry.get("type") != "PLANNER_RESPONSE":
            continue
        requests += 1
        for column, key in (("uncached", "input_tokens"), ("cached", "cache_read_tokens"), ("output", "output_tokens")):
            value = entry.get(key)
            usage[column] += value if isinstance(value, int) else 0
    if not requests:
        return None
    usage["missing"] = 0
    usage["requests"] = requests
    return usage


LIMITS_SECONDS = 25
# Antigravity counts its own models apart from the others it resells.
LIMITS_GROUP = "Gemini"
LIMITS_WINDOWS = {"5h": "five_hour", "weekly": "seven_day"}


def parse_limits(text: str) -> list[dict[str, Any]]:
    """The windows in what `agy usage --json` printed, for Antigravity's own models."""
    try:
        groups = json.loads(text)["command"]["data"]["groups"]
        buckets = next(group["buckets"] for group in groups if str(group.get("name")).startswith(LIMITS_GROUP))
        return [{"name": LIMITS_WINDOWS[bucket["window"]], "left": 100 * float(bucket["remaining_fraction"]),
                 "resets": bucket.get("reset_time")} for bucket in buckets if bucket.get("window") in LIMITS_WINDOWS]
    except (ValueError, KeyError, TypeError, StopIteration) as error:
        raise LimitsError(f"`agy usage --json` printed nothing this script reads: {type(error).__name__}") from error


def limits(program: str) -> list[dict[str, Any]]:
    """The windows of the limit of Antigravity's own models now, with no model call."""
    try:
        done = subprocess.run([program, "usage", "--json"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, timeout=LIMITS_SECONDS, cwd=Path.home())
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LimitsError(f"`agy usage` did not answer: {type(error).__name__}") from error
    return parse_limits(done.stdout)


# The CLI in stream-json mode, as `cli_supervisor` drives it. A reply's text comes in
# deltas. The CLI reads a second message only after the turn ends, so a run gets no
# checkpoint request: the runner stops it at the soft limit and asks for its output in a
# turn of the same conversation without tools.
TEXT_JOIN = ""
STEERS = False


def stream_message(text: str) -> str:
    """One user message in the CLI's stream-json input."""
    return json.dumps({"event": "user", "message": {"content": text}}) + "\n"


def stream_step(event: dict[str, Any]) -> tuple[int | None, str, str | None, bool, str | None]:
    """Read one stream-json event: the context of a model step, the text it wrote, the
    session it belongs to, whether it is the run's result, and the id of its message,
    which Gemini does not give."""
    if event.get("event") == "result":
        final = event.get("result") if isinstance(event.get("result"), dict) else {}
        return None, "", final.get("conversation_id"), True, None
    step = event.get("step_update") if isinstance(event.get("step_update"), dict) else {}
    context = usage(step["usage"])["total_tokens"] if isinstance(step.get("usage"), dict) else None
    text = step.get("text_delta") if isinstance(step.get("text_delta"), str) else ""
    return context, text, step.get("conversation_id") or event.get("conversation_id"), False, None


def stream_actions(event: dict[str, Any]) -> list[tuple[str, str, str]]:
    """The files a finished tool step read or changed, the command it ran or the tool of a server it called, as a command: kind, target, and line range."""
    step = event.get("step_update") if isinstance(event.get("step_update"), dict) else {}
    if step.get("step_type") != "tool" or step.get("state") != "DONE":
        return []
    info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
    name = str(info.get("name") or step.get("tool_name") or "")
    parameters = info.get("parameters") if isinstance(info.get("parameters"), dict) else {}
    if name in ("read_file", "view_file") and parameters.get("Path"):
        start, end = parameters.get("StartLine"), parameters.get("EndLine")
        lines = f"{start or 1}-{end or ''}" if start or end else ""
        return [("read", str(parameters["Path"]), lines)]
    if name == "run_command" and parameters.get("CommandLine"):
        return [("command", str(parameters["CommandLine"]), "")]
    if name in ("write_file", "edit_file") and parameters.get("Path"):
        return [("edit", str(parameters["Path"]), "")]
    if name == "call_mcp_tool":
        given = json.dumps(parameters.get("Arguments"), ensure_ascii=False)
        return [("command", f"{parameters.get('ServerName')} {parameters.get('ToolName')} {given}", "")]
    return []


SHOWS_COMPACTIONS = True


def compacted(event: dict[str, Any]) -> str | None:
    """The name of the compaction of its history that this event reports: a finished step of
    its own, whose usage is the context from before it."""
    step = event.get("step_update") if isinstance(event.get("step_update"), dict) else {}
    if step.get("step_type") != "checkpoint" or step.get("state") != "DONE":
        return None
    return str(step.get("step_index"))


def stream_outputs(stdout: str) -> list[Any]:
    """The outputs a session tried to return, oldest first: the stream does not show what the
    CLI's final-output tool got, so these are the whole JSON objects of each result's reply."""
    outputs: list[Any] = []
    decoder = json.JSONDecoder()
    for line in stdout.splitlines():
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            if not (isinstance(event, dict) and event.get("event") == "result" and isinstance(event.get("result"), dict)):
                continue
            response = event["result"].get("response")
            text = response if isinstance(response, str) else ""
            index = text.find("{")
            while index != -1:
                try:
                    value, end = decoder.raw_decode(text, index)
                except ValueError:
                    end = index + 1
                else:
                    outputs.append(value)
                index = text.find("{", end)
    return outputs


def step_usage(event: dict[str, Any], steps: dict[str, dict[str, int]]) -> None:
    """Record a step's tokens, so that a run stopped at the hard limit does not report zero."""
    step = event.get("step_update") if isinstance(event.get("step_update"), dict) else {}
    if isinstance(step.get("usage"), dict):
        index = step.get("step_index")
        steps[str(index if index is not None else 0)] = usage(step["usage"])


# Jobs: one task run to its structured output, as `agent_runner` starts it.

MISSING_BINARY = "Antigravity CLI not found; install it, add `agy` to PATH, or set AGENT_RUNNER_ANTIGRAVITY_BIN."
RUNNER_KEY = "antigravity_bin"


# The tracker's MCP server a reader may read, by the base name both vendors share:
# Antigravity names it `<base>`, or `<base>_<base>` when a plugin brings it. Its settings
# hold `permissions.deny` also under --dangerously-skip-permissions, but only `mcp(*)`,
# `mcp(<server>/*)` and an exact `mcp(<server>/<tool>)` match; a prefix glob such as
# `mcp(<server>/save_*)` silently matches nothing (checked on 1.5.31).
TRACKER_ENV = "AGENT_RUNNER_TRACKER_MCP"
# Linear renamed its tools from get_issue to RetrieveEntities and the like, and the cache may hold both.
TRACKER_READS = re.compile(r"^(get_|list_|search_)|^(extract_images|whoami)$|^(Get|List|Search|Retrieve|Query|Aggregate"
                           r"|Describe)[A-Z]|^(ExtractImages|ViewImage|ReadFile|ReadSkillGuide)$")
NO_MCP = ["mcp(*)"]
# Antigravity also starts MCP servers that a workspace's customization folders define,
# from the job's folder up to the repository root; the runner does not read them.
WORKSPACE_DIRS = (".agents", ".agent", "_agents", "_agent")
# A plugin's servers: `mcp_config.json`, or `mcp.json` in an Agent Plugins manifest.
PLUGIN_SERVERS = ("mcp_config.json", "mcp.json")
PLUGIN_MANIFESTS = ("plugin.json", ".antigravity-plugin/plugin.json", ".gemini-plugin/plugin.json")
LINEAR_NAMES = ("linear", "linear_linear")


def _tracker_names() -> tuple[str, str]:
    base = os.environ.get(TRACKER_ENV) or "linear"
    return base, f"{base}_{base}"


def _tracker_server() -> str | None:
    """The tracker's name that is configured and has cached tools: `agy mcp remove` leaves
    a server's cached tools behind."""
    configured = [name for name in _tracker_names() if name in _configured()]
    return next((name for name in configured or _tracker_names() if _tracker_tools(name)), None)


def _json_servers(path: Path) -> list[str]:
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(path.read_text(encoding="utf-8"))
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if isinstance(servers, dict):
            return [str(name) for name in servers]
    return []


def _plugin_names(folder: Path) -> set[str]:
    names = {folder.name}
    for manifest in PLUGIN_MANIFESTS:
        with contextlib.suppress(OSError, ValueError):
            data = json.loads((folder / manifest).read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("name"), str) and data["name"]:
                names.add(data["name"])
    return names


def _configured() -> set[str]:
    """The MCP servers the user's own configs name: global ones and those of installed plugins."""
    config = Path.home() / ".gemini" / "config"
    names = set(_json_servers(config / "mcp_config.json"))
    for folder in config.glob("plugins/*/"):
        servers = [name for file in PLUGIN_SERVERS for name in _json_servers(folder / file)]
        names.update(f"{plugin}_{name}" for plugin in _plugin_names(folder) for name in servers)
    return names


def _servers() -> set[str]:
    """The MCP servers Antigravity may start: those it cached tools of, and those its configs name."""
    return {path.name for root in _roots() for path in (root / "mcp").glob("*") if path.is_dir()} | _configured()


def _workspace_mcp(cwd: Path, worktree_root: Path) -> bool:
    folders = [cwd, *cwd.parents]
    folders = folders[:folders.index(worktree_root) + 1] if worktree_root in folders else [cwd]
    return any(path.is_file() for folder in folders for name in WORKSPACE_DIRS
               for path in (folder / name / "mcp_config.json", folder / name / "plugins.json",
                            *(folder / name / "plugins").glob("*/mcp_config.json"),
                            *(folder / name / "plugins").glob("*/mcp.json")))


def _tracker_tools(server: str) -> list[str]:
    return sorted({path.stem for root in _roots() for path in (root / "mcp" / server).glob("*.json")})


def _tracker_writes(server: str) -> list[str]:
    """Every tool of the tracker but its reads; without its cached tool list, the whole server."""
    tools = _tracker_tools(server)
    if not tools:
        return [f"mcp({server}/*)"]
    return [f"mcp({server}/{tool})" for tool in tools if not TRACKER_READS.search(tool) or "diff" in tool.lower()]


def _mcp_deny(tracker_access: str, cwd: Path, worktree_root: Path) -> list[str]:
    """A reader may read the tracker; nothing else gets MCP. A workspace that defines MCP
    servers of its own, or a registry of external plugins, turns the tracker off, as the
    runner cannot name those servers."""
    server = _tracker_server()
    if (tracker_access != "read_only" or not server or _workspace_mcp(cwd, worktree_root)
            or (Path.home() / ".gemini" / "config" / "plugins.json").is_file()):
        return NO_MCP
    return [*(f"mcp({name}/*)" for name in sorted(_servers() - {server})), *_tracker_writes(server)]


# A review job writes only in its disposable copy. On Linux the runner holds the whole CLI to that with
# bubblewrap: Antigravity's own sandbox needs user namespaces that a stock Ubuntu refuses to it, and without its
# sandbox the CLI refuses every command no rule names. Elsewhere, such as on macOS, the CLI's sandbox does it.
JAIL = "bwrap"
# Antigravity keeps its sign-in, its conversations and its logs here; its settings stay closed to a job.
STATE_DIR = Path(".gemini")
STATE_CLOSED = ("config", "antigravity-cli/settings.json")
# A jailed job still has the network, so what could write elsewhere is out of its sight. `gh` keeps its sign-in:
# the deny rules below hold it to reading.
HIDDEN = (".ssh", ".aws", ".azure", ".gnupg", ".kube", ".git-credentials", ".netrc", ".codex/auth.json",
          ".codex/.credentials.json", ".claude/.credentials.json")
DOCKER_SOCKETS = ("/var/run/docker.sock", "/run/docker.sock", ".docker/run/docker.sock")
GH_API_WRITE_FLAGS = r"(-X|--method|-f|-F|--field|--raw-field|--input).*"
GH_API_POSITIONS = 16
SHELL_WRITES = (
    "git push", "gh auth", "gh repo", "gh secret", "gh variable", "gh label", "gh release", "gh gist", "gh workflow",
    "gh cache", "gh run rerun", "gh run cancel", "gh run delete",
    *(f"gh issue {verb}" for verb in ("create", "edit", "comment", "close", "reopen", "delete", "lock", "transfer")),
    *(f"gh pr {verb}" for verb in ("create", "edit", "comment", "review", "merge", "close", "reopen", "ready", "lock",
                                   "unlock", "update-branch")),
)
HOST_COMMANDS_NOTE = """\
You can write only in {cwd} and the temporary folder. The repository's .git folder is
read-only: read another revision with `git show <revision>:<path>`.
"""
GITHUB_COMMANDS_NOTE = """\
To read GitHub use only
{commands}.
Run each alone and directly, not from a script; `gh api` takes a path and no method or field.
"""


def _jailed() -> bool:
    return sys.platform == "linux" and shutil.which(JAIL) is not None


def _review_copy_settings(task: dict[str, Any], mcp_deny: list[str]) -> dict[str, Any]:
    # A regex rule matches token by token from the start of the command, so each place of a flag has its rule.
    deny = [*mcp_deny, *(f"command({command})" for command in SHELL_WRITES),
            *(f"command(regex:gh api {'.* ' * place}{GH_API_WRITE_FLAGS})" for place in range(GH_API_POSITIONS))]
    if _jailed():
        return {"permissions": {"deny": deny}}
    commands, hosts = (task["permissions"].get(key, []) for key in ("host_commands", "read_hosts"))
    writable = [task["workspace"]["cwd"], *filter(None, [task["job"].get("claims_dir")])]
    server = _tracker_server() if mcp_deny != NO_MCP else None
    allow = [*(f"command({command})" for command in commands), "read_file(*)",
             *(f"write_file({folder})" for folder in writable), *(f"read_url({host})" for host in hosts),
             *([f"mcp({server}/*)"] if server else [])]
    return {"agentMode": "accept-edits", "enableTerminalSandbox": True, "toolPermission": "proceed-in-sandbox",
            "permissions": {"allow": allow, "deny": deny}}


def _jail(task: dict[str, Any], task_dir: str, scratch: str) -> list[str]:
    """The bubblewrap command a review job's CLI runs under: the disk is read-only but for the copy, the claims
    folder and Antigravity's own state. The temporary folder is the job's `scratch`, so that it neither sees nor
    writes what other runs keep in the machine's."""
    home, cwd = Path.home(), Path(task["workspace"]["cwd"]).resolve()
    command = [JAIL, "--die-with-parent", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    for path in dict.fromkeys((Path("/tmp"), Path(tempfile.gettempdir()).resolve())):
        command += ["--bind", scratch, str(path)] if path.is_dir() else []
    if (home / STATE_DIR).is_dir():
        command += ["--bind", str(home / STATE_DIR), str(home / STATE_DIR)]
    git = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True, check=False)
    closed = [Path(folder) for folder in task["workspace"].get("read_dirs", [])] + [Path(task_dir)]
    closed += [Path(git.stdout.strip())] if git.returncode == 0 and git.stdout.strip() else []
    closed += [home / STATE_DIR / name for name in STATE_CLOSED]
    command += closed_folders.mounts(task, "--ro-bind")
    # The machine's temporary folder may hold these and the copy, so they are bound after the job's own took its place.
    for path in dict.fromkeys(path.resolve() for path in closed if path.exists()):
        command += ["--ro-bind", str(path), str(path)]
    for path in filter(None, [cwd, task["job"].get("claims_dir")]):
        command += ["--bind", str(path), str(path)]
    for path in dict.fromkeys((home / name).resolve() for name in (*HIDDEN, *DOCKER_SOCKETS) if (home / name).exists()):
        command += ["--tmpfs", str(path)] if path.is_dir() else ["--ro-bind", "/dev/null", str(path)]
    # `gh` may be git's credential helper; without one a push over https has no sign-in.
    command += ["--setenv", "GIT_CONFIG_COUNT", "1", "--setenv", "GIT_CONFIG_KEY_0", "credential.helper",
                "--setenv", "GIT_CONFIG_VALUE_0", "", "--setenv", "GIT_TERMINAL_PROMPT", "0"]
    return [*command, "--chdir", str(cwd), "--"]


def job_configuration(task: dict[str, Any], task_path: Path, worktree_root: Path) -> dict[str, Any]:
    """How a job of this task runs: its model, whether it is sandboxed, and the MCP tools it is denied."""
    review_copy = task["permissions"]["sandbox_mode"] == "review_copy"
    mcp_deny = _mcp_deny(task["permissions"].get("tracker_access", "none"),
                         Path(task["workspace"]["cwd"]).resolve(), worktree_root)
    jailed = review_copy and _jailed()
    return {
        "model": agent_models.slug(task["agent"]["model"], task["agent"]["reasoning_effort"]),
        # Antigravity's sandbox still reads the worktree and runs git and grep there
        # (checked on 1.5.26). It does not stop writes in the worktree, so a read-only
        # job is held to reading by its role.
        "jail": str(task_path.parent) if jailed else None,
        "sandbox": (review_copy and not jailed) or task["permissions"]["sandbox_mode"] == "read_only",
        "permission_prompts": "refused" if review_copy and not jailed else "skipped",
        "settings": (_review_copy_settings(task, mcp_deny) if review_copy
                     else {"permissions": {"deny": mcp_deny}}),
        # The CLI reads a second message only after the turn ends, so a job gets no
        # checkpoint request: it is stopped at the soft limit and asked for its output.
        "context_rotation": True,
        "checkpoint_steer": False,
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
    resumes the attempt's conversation with every tool denied and gets only its message."""
    review_copy = task["permissions"]["sandbox_mode"] == "review_copy"
    settings = {"permissions": {"deny": NO_MCP}} if wrapup else configuration["settings"]
    command = [
        *(_jail(task, configuration["jail"], str(scratch)) if configuration["jail"] else closed_folders.curtain(task)), binary,
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--json-schema", json.dumps(schema),
        "--model", configuration["model"],
    ]
    if not wrapup and configuration["permission_prompts"] == "skipped":
        # Without it a headless run is denied its tools and still exits 0.
        command.append("--dangerously-skip-permissions")
    command += ["--disable-slash-commands", "--settings", json.dumps(settings)]
    if resume_session:
        command += ["--conversation", resume_session]
    if configuration["sandbox"]:
        command.append("--sandbox")
    # An added directory is one the job may write in, so a review job reads the packet's folders by a rule instead.
    for directory in [] if review_copy else task["workspace"].get("read_dirs", []):
        command += ["--add-dir", directory]
    # The sandbox lets a job write only in the directories it is given.
    if task["job"].get("claims_dir"):
        command += ["--add-dir", task["job"]["claims_dir"]]
    if wrapup:
        return command, worker_prompt
    # The CLI has no option for instructions of its own, so they lead its one message.
    budget_note = (
        "Write down each finding precisely (file:line) as you go. "
        f"Antigravity file tools (read_file/view_file/edit_file) require absolute paths rooted at "
        f"{task['workspace']['cwd']}" + "".join(f" or {directory}" for directory in task["workspace"].get("read_dirs", []))
        + " with StartLine <= EndLine."
    )
    if review_copy:
        commands = ", ".join(f"`{item}`" for item in task["permissions"].get("host_commands", []))
        budget_note += "\n" + HOST_COMMANDS_NOTE.format(cwd=task["workspace"]["cwd"])
        budget_note += GITHUB_COMMANDS_NOTE.format(commands=commands) if commands else ""
    if resume_session:
        # The session has its instructions, but a job that compacts has a new folder for its files.
        prompt = f"{compaction.note(task)}{budget_note}\n\n{worker_prompt}"
    else:
        prompt = f"{instructions}\n{budget_note}\n\n{worker_prompt}"
    return command, prompt


def run_environment(hard_limit: int, *, job_model: str | None = None, window: int | None = None) -> dict[str, str]:
    """What a run under the runner's context budget gets in its environment: only, for a job whose history is
    compacted as it goes, the context at which the CLI compacts it."""
    return {"AGY_CLI_AUTO_COMPACT_OVERRIDE": str(window)} if window else {}


def job_result(run: Any, model: str) -> dict[str, Any]:
    """What a finished run says: its session, its tokens, its structured output, and why it failed, if it did."""
    report: dict[str, Any] = {
        "session": None, "usage": None, "context_window": None, "structured_output": None, "failure": None,
    }
    response = result(run.stdout)
    if response is not None:
        report.update(
            session=response.get("conversation_id"),
            usage=usage(response.get("usage")),
            structured_output=response.get("structured_output"),
        )
    if run.stopped is None:
        if response is None:
            detail = (run.stderr or run.stdout).strip()[-2000:] or f"exit code {run.returncode}"
            report["failure"] = ("antigravity_cli", f"Antigravity did not return a result: {detail}")
        elif response.get("status") != "SUCCESS":
            # The CLI's own words, such as "authentication failed or timed out" or a quota error.
            report["failure"] = (
                "worker_turn", str(response.get("error") or response.get("status") or "Antigravity run failed"),
            )
    return report


# Chats: a session that takes a message a turn and keeps its history, as `run_chat` starts it.

# The access levels a chat can run at. A `no_writes` chat is denied only the tracker's tools
# that write; git push and GitHub writes stay open to it.
CHAT_ACCESS = ("full", "no_writes")
# The CLI works in the folder it starts in, so the runner makes a chat's worktree.
MAKES_WORKTREE = False


def chat_command(binary: str, record: dict[str, Any], first: bool, access: str) -> list[str]:
    """The command of one session of a chat."""
    model, effort, session = record["model"], record["effort"], record["session"]
    # Antigravity works in the folder it starts in and has no name for a chat. Without
    # the last flag a run that nobody approves is denied its tools and still exits 0.
    command = [binary, "--input-format", "stream-json", "--output-format", "stream-json",
               "--model", agent_models.slug(model, effort)]
    if not first:
        command += ["--conversation", session]
    if access == "no_writes":
        deny = [rule for name in dict.fromkeys((*_tracker_names(), *LINEAR_NAMES)) for rule in _tracker_writes(name)]
        command += ["--settings", json.dumps({"permissions": {"deny": deny}})]
    return [*command, "--dangerously-skip-permissions"]


def parse_chat(text: str) -> dict[str, Any]:
    """What a turn of a chat printed when it ended: its session, its reply, its tokens, and its error."""
    last = result(text)
    if last is None:
        return {"error": "the Antigravity run printed no result"}
    tokens = usage(last.get("usage"))
    error = None
    if last.get("status") != "SUCCESS":
        # The application's own words, such as "authentication failed or timed out".
        error = str(last.get("error") or last.get("status") or "error")[:500]
    return {
        "session": last.get("conversation_id"),
        "result": last.get("response") or "",
        "error": error,
        "usage": {key: tokens[key] for key in (
            "input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")},
        "cost_usd": None,
    }


def chat_answer(session: str, started: str, last: str) -> str:
    """Extract the final report of an Antigravity turn without glued reactive-wakeup blurbs.
    `agy --output-format stream-json` concatenates every assistant reply of a multi-wakeup turn
    into `result.response` (e.g. 'Waiting for diff-review passes...\\n### Verdict...')."""
    path = transcript(session)
    if path is None:
        return last
    replies: list[str] = []
    with contextlib.suppress(RunnerError, OSError):
        for entry in entries(path):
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


# Headless Antigravity (`agy`) receives no mid-turn checkpoint request: it is stopped at
# the soft limit, so a reader needs room to finish in one session. Its measured base prompt
# is 20k-31k tokens (Claude's is 38k-44k), and it runs on 1M-window models.
BUDGETS = {
    "fast": (225000, 260000, 20, 2),
    "standard": (340000, 400000, 30, 3),
    "deep": (420000, 480000, 45, 4),
    "critical": (480000, 550000, 60, 5),
    "exceptional": (480000, 550000, 60, 5),
}
# The history of a reviewer or a worker is compacted as it goes, at 650k for every size, and after the last compaction it is stopped
# near 600k and answers in one more turn. Its soft and hard limits only stop a CLI that does not compact.
REVIEWER_COMPACTION = {"window_tokens": 650000, "finish_tokens": 600000}
REVIEWER_BUDGETS = {
    profile: (760000, 860000, grace, attempts) for profile, (_, _, grace, attempts) in BUDGETS.items()
}
# Full orchestrator chats on Gemini (`agent-run-manifest chat`, e.g. a `review-task` chat)
# coordinate Linear + PR diffs + several job reports in one 1M-window session; 450k caused
# premature rotation (`os.killpg` killing child `dispatch` jobs and doubling review cost).
CHAT_BUDGETS = {
    "fast": (350000, 400000, 20, 2),
    "standard": (350000, 400000, 30, 3),
    "deep": (480000, 550000, 45, 4),
    "critical": (560000, 650000, 60, 5),
    "exceptional": (560000, 650000, 60, 5),
}

UPGRADES: dict[tuple[str, str], tuple[str, str]] = {}


def job_rerun(model: str, error: dict[str, Any]) -> None:
    """No Antigravity job reruns on another route."""
    return None


def limit_fallback(model: str, effort: str, error: str) -> tuple[str, str] | None:
    """The model and effort a chat goes on with when `error` is the usage limit of its own model: none here."""
    return None


# Messages: a line for a chat that runs, from a script outside it.


def running_chats() -> dict[str, str] | None:
    """Antigravity has no list of the chats that run, so nothing is known."""
    return None


def message_command(binary: str, chat: dict[str, Any], text: str) -> list[str]:
    """The command that passes `text` to a chat. `agy agentapi send-message` answers only
    inside a chat, so a one-shot chat on the cheapest model runs it."""
    send = shlex.join([PROGRAM, "agentapi", "send-message", str(chat["id"]), text])
    prompt = f"Run exactly this shell command once, then answer with what it printed and nothing else:\n\n{send}\n"
    return [binary, "-p", prompt, "--model", agent_models.slug(agent_models.cheapest(NAME), "low"),
            "--dangerously-skip-permissions"]
