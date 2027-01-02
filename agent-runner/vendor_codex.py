"""OpenAI Codex as a vendor: its session, its transcript, its usage limits, and its CLI."""

from __future__ import annotations

import contextlib
import glob
import json
import os
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import agent_models
import closed_folders
import safe_files
from agent_models import LimitsError, RunnerError

NAME = "codex"
LABEL = "Codex"
PROGRAM = "codex"
BINARY_ENV = "AGENT_RUNNER_CODEX_BIN"
# What marks a process as started from this vendor's chat; a child run must not inherit it.
SESSION_VARS = ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED")


def in_session(env: dict[str, str]) -> bool:
    return bool(env.get("CODEX_THREAD_ID"))


def session_id(env: dict[str, str]) -> str | None:
    return env.get("CODEX_THREAD_ID") or None


def binary() -> str | None:
    return os.environ.get(BINARY_ENV) or shutil.which(PROGRAM)


def _home() -> Path:
    configured = os.environ.get("CODEX_HOME")
    return Path(configured).expanduser() if configured else Path.home() / ".codex"


def transcript(session: str) -> Path | None:
    """The rollout file of a chat; the newest when the chat has several."""
    if not session:
        return None
    pattern = f"rollout-*-{glob.escape(session)}.jsonl"
    found = [path for folder in ("sessions", "archived_sessions") for path in (_home() / folder).rglob(pattern)]
    return max(found, key=lambda path: path.name, default=None)


def entries(path: Path) -> Iterator[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise RunnerError(f"cannot read transcript {path}: {exc}") from exc
    for line in lines:
        with contextlib.suppress(ValueError):
            entry = json.loads(line)
            if isinstance(entry, dict) and isinstance(entry.get("payload"), dict):
                yield entry


# Codex records what it adds to a chat itself as messages of the user too.
INJECTED = ("# AGENTS.md instructions", "<environment_context>", "<skill>", "<recommended_plugins>",
            "<user_instructions>", "<turn_aborted>")


def user_text(entry: dict[str, Any]) -> str:
    """The text of a message the person wrote, or "" for any other entry."""
    payload = entry.get("payload") or {}
    if entry.get("type") != "response_item" or payload.get("type") != "message" or payload.get("role") != "user":
        return ""
    text = "\n".join(part["text"] for part in payload.get("content") or []
                     if isinstance(part, dict) and part.get("type") == "input_text" and isinstance(part.get("text"), str))
    return "" if text.lstrip().startswith(INJECTED) else text


def main_model(session: str) -> dict[str, Any] | None:
    """The model the chat answered with last, or None when the chat has no transcript here."""
    path = transcript(session)
    if path is None:
        return None
    turns = [entry["payload"] for entry in entries(path)
             if entry.get("type") == "turn_context" and isinstance(entry["payload"].get("model"), str)]
    if not turns:
        raise RunnerError("the Codex transcript does not record the current model")
    raw = turns[-1]["model"]
    return {"vendor": NAME, "model": agent_models.model_id(raw) or raw, "raw_model": raw,
            "effort": turns[-1].get("effort") or None}


def human_messages(session: str) -> list[tuple[str, str]]:
    """What the person wrote in the chat, oldest first: `(turn id, text)`."""
    path = transcript(session)
    if path is None:
        return []
    found = ((str(entry["payload"].get("id") or index), user_text(entry).strip())
             for index, entry in enumerate(entries(path)))
    return [(turn, text) for turn, text in found if text]


def main_usage(session: str) -> dict[str, int] | None:
    """What the chat has spent so far, for its row in a run's usage table."""
    path = transcript(session)
    if path is None:
        return None
    counts = [entry["payload"]["info"]["total_token_usage"] for entry in entries(path)
              if entry["payload"].get("type") == "token_count" and isinstance(entry["payload"].get("info"), dict)
              and isinstance(entry["payload"]["info"].get("total_token_usage"), dict)]
    if not counts:
        return None
    total = usage(counts[-1])
    return {
        "uncached": total["input_tokens"] - total["cached_input_tokens"] - total["cache_write_input_tokens"],
        "cached": total["cached_input_tokens"], "write": total["cache_write_input_tokens"],
        "output": total["output_tokens"], "reasoning": total["reasoning_output_tokens"],
        "missing": 0, "requests": len(counts),
    }


LIMITS_SECONDS = 25
# `codex app-server` speaks JSON-RPC over its standard streams, one object per line, and
# answers this request with no model call.
LIMITS_REQUESTS = (
    {"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "agent-runner", "version": "2.0.0"}}},
    {"id": 2, "method": "account/rateLimits/read"},
)
# Codex names a window by its length in minutes.
LIMITS_WINDOWS = {300: "five_hour", 10080: "seven_day"}
# With an API key the CLI would answer, and bill, for the key instead of the subscription.
API_KEYS = ("OPENAI_API_KEY", "CODEX_API_KEY")


def parse_limits(message: dict[str, Any]) -> list[dict[str, Any]]:
    """The windows in Codex's answer to `account/rateLimits/read`."""
    answer = message.get("result")
    if not isinstance(answer, dict):
        # The error quotes the whole answer of Codex's server; its first words say what it is.
        reason = str((message.get("error") or {}).get("message") or "no answer").split(";")[0]
        raise LimitsError(f"Codex did not give its limits: {reason[:160]}")
    snapshot = (answer.get("rateLimitsByLimitId") or {}).get(NAME) or answer.get("rateLimits") or {}
    windows = []
    for window in (snapshot.get("primary"), snapshot.get("secondary")):
        if not isinstance(window, dict) or window.get("windowDurationMins") not in LIMITS_WINDOWS:
            continue
        resets = window.get("resetsAt")
        windows.append({
            "name": LIMITS_WINDOWS[window["windowDurationMins"]], "left": 100 - float(window["usedPercent"]),
            "resets": datetime.fromtimestamp(resets, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if resets else None,
        })
    if not windows:
        raise LimitsError("Codex named neither its five-hour nor its weekly limit")
    return windows


def limits(program: str) -> list[dict[str, Any]]:
    """The windows of the subscription's limit now, asked of Codex with no model call."""
    environment = {key: value for key, value in os.environ.items() if key not in API_KEYS}
    try:
        process = subprocess.Popen([program, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, cwd=Path.home(), env=environment)
    except OSError as error:
        raise LimitsError(f"`{PROGRAM}` did not start: {error}") from error
    # Codex answers and then waits for more, so it is stopped here, after `LIMITS_SECONDS` in any case.
    timer = threading.Timer(LIMITS_SECONDS, process.kill)
    timer.start()
    answer: dict[str, Any] = {}
    try:
        for request in LIMITS_REQUESTS:
            process.stdin.write(json.dumps(request) + "\n")  # type: ignore[union-attr]
            process.stdin.flush()  # type: ignore[union-attr]
            answer = {}
            for line in process.stdout:  # type: ignore[union-attr]
                with contextlib.suppress(ValueError):
                    message = json.loads(line)
                    if isinstance(message, dict) and message.get("id") == request["id"]:
                        answer = message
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
    return parse_limits(answer)


# `codex exec --json`, as `cli_supervisor` drives it. It takes one message and says what it
# spent only when the turn ends, so the runner cannot see the context grow: Codex compacts
# its own history at the soft limit of the job instead, and no job is stopped for context.
TEXT_JOIN = "\n"
STEERS = False
# A resumed session reports the tokens of all its turns, not only of the last one.
CUMULATIVE_USAGE = True


def stream_message(text: str) -> str:
    """The message of a turn: Codex reads its standard input as it is, up to the end."""
    return text


def usage(value: Any) -> dict[str, int]:
    """Codex's token counts in the shape of a job's usage: input_tokens already includes the
    cached input, and output_tokens the reasoning."""
    given = value if isinstance(value, dict) else {}

    def count(key: str) -> int:
        raw = given.get(key)
        return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0

    counted = {key: count(key) for key in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                                           "output_tokens", "reasoning_output_tokens")}
    return {**counted, "total_tokens": counted["input_tokens"] + counted["output_tokens"]}


def _item(event: dict[str, Any], kind: str) -> dict[str, Any] | None:
    """The finished item of this kind that an event reports."""
    item = event.get("item")
    done = event.get("type") == "item.completed" and isinstance(item, dict) and item.get("type") == kind
    return item if done else None


def stream_step(event: dict[str, Any]) -> tuple[int | None, str, str | None, bool, str | None]:
    """Read one event: the context of a model step, which Codex does not report, the text it
    wrote, the session it belongs to, whether it ends the turn, and the id of its message."""
    message = _item(event, "agent_message") or {}
    text = message.get("text")
    return (None, text if isinstance(text, str) else "", event.get("thread_id"),
            event.get("type") in ("turn.completed", "turn.failed"), message.get("id"))


def step_usage(event: dict[str, Any], steps: dict[str, dict[str, int]]) -> None:
    """Record a turn's tokens; a turn that was stopped reports none."""
    if event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
        steps[str(len(steps))] = usage(event["usage"])


# `codex exec --json` reports no compaction.
SHOWS_COMPACTIONS = False


def compacted(event: dict[str, Any]) -> str | None:
    """No event of Codex names a compaction."""
    return None


def stream_actions(event: dict[str, Any]) -> list[tuple[str, str, str]]:
    """The commands a finished step ran and the files it changed: kind, target, and line range."""
    command = _item(event, "command_execution")
    if command and command.get("command"):
        return [("command", str(command["command"]), "")]
    changes = (_item(event, "file_change") or {}).get("changes") or []
    return [("edit", str(change["path"]), "") for change in changes if isinstance(change, dict) and change.get("path")]


def _events(stdout: str) -> list[dict[str, Any]]:
    found = []
    for line in stdout.splitlines():
        with contextlib.suppress(ValueError):
            event = json.loads(line)
            if isinstance(event, dict):
                found.append(event)
    return found


def _messages(stdout: str) -> list[str]:
    return [item["text"] for item in (_item(event, "agent_message") for event in _events(stdout))
            if item and isinstance(item.get("text"), str)]


def stream_outputs(stdout: str) -> list[Any]:
    """The outputs a session returned, oldest first: its messages that are one JSON object."""
    outputs = []
    for text in _messages(stdout):
        with contextlib.suppress(ValueError):
            value = json.loads(text)
            if isinstance(value, dict):
                outputs.append(_without_absent(value))
    return outputs


# Jobs: one task run to its structured output, as `agent_runner` starts it.

MISSING_BINARY = "Codex CLI not found on PATH; install it, add `codex` to PATH, or set AGENT_RUNNER_CODEX_BIN."
RUNNER_KEY = "codex_bin"

# Codex takes a schema only when every property is required, so a property a job may leave
# out is required with this word as its other value, and the word is dropped from the output.
ABSENT = "not_applicable"
TRACKER_NOTE = """\
The ticket tracker is not connected to this session. When the task tells you to read a
ticket there, work from what the packet holds, say in `warnings` that the tracker could
not be read and what you missed for it, and go on; never log in anywhere.
"""
HOSTS_NOTE = """\
The network lets you read, and only read, these hosts: {hosts}. A request that is not a GET
is refused, so `gh api <path>` works and `gh api graphql`, `gh pr view` and `git fetch` do
not. Report anything else you could not reach in `warnings`.
"""
OFFLINE_NOTE = "Commands have no network but this machine's loopback; report a check that needs more as not run.\n"
FINAL_NOTE = """\
Only the last message is the structured output. Do the whole task with your tools first and
write no message before it.
"""
# These read with GraphQL, a POST, whatever the subcommand.
GRAPHQL_COMMANDS = ("gh pr ", "gh issue ", "gh search ")
GITHUB_NOTE = """\
Commands that read GitHub and work here: {works}. These need GraphQL and
are refused, whatever the task says: {refused} and `gh-read review-threads`. Read the
same with `gh api repos/<owner>/<repo>/pulls/<number>`, its `/files`, `/comments` and
`/reviews`, `issues/<number>/comments` and `commits/<sha>/check-runs`. Whether a review
thread is resolved cannot be read here: say so in `warnings` when it matters.
"""
WRITES_NOTE = "You can write only in {cwd}, the temporary folder and the folders named here.\n"
COPY_NOTE = """\
Put temporary files in {temporary}; it is deleted when the job ends. In the working folder put
them only when your role calls it a disposable copy: there you may also change the code and
its tests to run a check.
"""
OWN_TEMPORARY_NOTE = """\
{temporary} is this job's alone, and the repository's own tests run here: they may listen on the
loopback, a JVM may attach an agent to itself, as inline Mockito does, and `CHROME_BIN`, when
it is set, is the browser for a headless run. The package caches in the home folder are
read-only, so a build uses what they already hold. There is no Docker: when a test needs it,
run the part that does not, and name the test and its error.
"""
SHARED_TEMPORARY_NOTE = """\
The rest of the machine's temporary folder may be closed, and then a Java test that attaches an
agent to its own JVM, as inline Mockito does, cannot run.
"""
# The user's instructions for every project load in a job too; they ask for English in what only agents read.
LANGUAGE_NOTE = """\
Other agents and a program read all you return, not the user: your claims, evidence, verdicts,
warnings and summary are text for agents, so write them in English, as the user's rules ask
for such text. Quote a ticket, a comment or a message in its own words.
"""
CLAIMS_NOTE = """\
The claim files in {claims_dir} are part of your answer, not an edit: a rule against writing
does not cover them, and that folder is open to you.
"""
# What a job that may look things up reads over the network, besides the hosts its task names.
GITHUB_HOSTS = ("api.github.com", "github.com", "*.githubusercontent.com")
PROFILE = "agent_job"
# Tools that act outside the job's sandbox, or start other agents.
FEATURES_OFF = ("apps", "plugins", "multi_agent", "browser_use", "computer_use", "image_generation")


def _toml(value: Any) -> str:
    """A value of the CLI's `-c key=value`, which it reads as TOML."""
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(key, ensure_ascii=False)}={_toml(item)}" for key, item in value.items()) + "}"
    return json.dumps(value, ensure_ascii=False)


def _overrides(values: dict[str, Any]) -> list[str]:
    return [part for key, value in values.items() for part in ("-c", f"{key}={_toml(value)}")]


def _escape_sockets() -> list[str]:
    """Sockets whose service runs commands outside the sandbox: Docker, the user's own
    session services, and Codex's application server."""
    candidates = [Path("/var/run/docker.sock"), Path("/run/docker.sock"), Path.home() / ".docker" / "run" / "docker.sock",
                  Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"), Path("/run/dbus"),
                  _home() / "app-server-control"]
    if os.environ.get("SSH_AUTH_SOCK"):
        candidates.append(Path(os.environ["SSH_AUTH_SOCK"]))
    return sorted({str(path.resolve()) for path in candidates if path.exists()})


def _repository(cwd: str) -> list[Path]:
    """The top of the worktree and the folder with its history, which may lie outside it."""
    found = subprocess.run(["git", "-C", cwd, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"],
                           capture_output=True, text=True, check=False)
    return [Path(line).resolve() for line in found.stdout.splitlines()] if found.returncode == 0 else []


def _run_root(task_path: Path) -> str:
    """The folder with the run's own files, which a job must not edit."""
    if len(task_path.parents) > 2 and (task_path.parents[2] / "run.yaml").exists():
        return str(task_path.parents[2].resolve())
    return str(task_path.parent.resolve())


def job_configuration(task: dict[str, Any], task_path: Path, worktree_root: Path) -> dict[str, Any]:
    """How a job of this task runs: the permission profile its commands are held to, and
    the hosts they may read. Codex's network proxy lets only GET, HEAD and OPTIONS through
    and keeps a job off every host that is not named."""
    configuration: dict[str, Any] = {
        "model": task["agent"]["model"],
        "effort": task["agent"]["reasoning_effort"],
        "tracker": None,
        "session_persistence": bool(task["job"].get("persist_session")),
        "auto_compact_tokens": task["supervision"]["context"]["soft_limit_tokens"],
        "hosts": [],
        "permissions": None,
    }
    mode = task["permissions"]["sandbox_mode"]
    if mode == "danger_full_access":
        return configuration
    writes = mode in ("workspace_write", "review_copy")
    # A job that checks findings reads the tracker in `review_copy` and gets no GitHub with it.
    github = task["permissions"].get("host_commands") or (task["permissions"].get("tracker_access") == "read_only"
                                                         and mode == "read_only")
    configuration["hosts"] = list(dict.fromkeys(
        (*(GITHUB_HOSTS if github else ()), *task["permissions"].get("read_hosts", []))))
    filesystem = {path: "deny" for path in _escape_sockets()}
    if writes:
        filesystem[_run_root(task_path)] = "read"
    if mode == "review_copy":
        filesystem[str(worktree_root)] = "write"
    if task["job"].get("claims_dir"):
        filesystem[task["job"]["claims_dir"]] = "write"
    configuration["permissions"] = {
        # `:workspace` opens all of /tmp, where the copies and files of other runs lie.
        "extends": ":workspace" if mode == "workspace_write" else ":read-only",
        "filesystem": filesystem,
        "network": {
            "enabled": True, "mode": "limited", "domains": {host: "allow" for host in configuration["hosts"]},
            # Browser and JVM tests need the loopback and Unix sockets.
            "allow_local_binding": writes, "dangerously_allow_all_unix_sockets": writes,
        },
    }
    return configuration


def _strict(schema: dict[str, Any]) -> dict[str, Any]:
    """`schema` in the form Codex takes: every object closed and every property required."""
    strict = dict(schema)
    if isinstance(schema.get("properties"), dict):
        required = schema.get("required") or []
        strict["properties"] = {
            name: _strict(value) if name in required
            else {"anyOf": [_strict(value), {"type": "string", "enum": [ABSENT]}]}
            for name, value in schema["properties"].items()
        }
        strict["required"] = list(schema["properties"])
        strict["additionalProperties"] = False
    if isinstance(schema.get("items"), dict):
        strict["items"] = _strict(schema["items"])
    if isinstance(schema.get("anyOf"), list):
        strict["anyOf"] = [_strict(option) for option in schema["anyOf"]]
    return strict


def _without_absent(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _without_absent(item) for key, item in value.items() if item != ABSENT}
    return [_without_absent(item) for item in value] if isinstance(value, list) else value


def _with_own_temporary(filesystem: dict[str, str], task: dict[str, Any], repository: list[Path],
                        also: list[Path]) -> dict[str, str]:
    """The job's file rules once the machine's temporary folder is replaced by its own: that one is open, the rules
    for what is no longer there go, and what was put back keeps its rule, or is read-only."""
    roots = closed_folders.temporary_roots()
    writable = {str(path) for path in (Path(task["workspace"]["cwd"]).resolve(), *repository[:1])}
    kept = closed_folders.kept_in_temporary(task, also)

    def there(path: Path) -> bool:
        return not any(root in path.parents for root in roots) or any(str(folder) in kept for folder in (path, *path.parents))

    rules = {path: access for path, access in filesystem.items() if there(Path(path))}
    for path in kept:
        rules.setdefault(path, "write" if path in writable else "read")
    return {**rules, **{str(root): "write" for root in roots}}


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
    """The command of one attempt of a job and the message that starts it. `codex exec
    resume` takes no sandbox flags, so everything a job is held to goes as configuration.
    A wrap-up turn, which no Codex job reaches while Codex reports no context, gets no shell."""
    schema_file = Path(private) / "schema.json"
    if not schema_file.exists():
        safe_files.atomic_write(schema_file, json.dumps(_strict(schema)))
    hosts, permissions = configuration["hosts"], configuration["permissions"]
    notes = FINAL_NOTE + TRACKER_NOTE
    if permissions:
        notes += HOSTS_NOTE.format(hosts=", ".join(hosts)) if hosts else OFFLINE_NOTE
    commands = task["permissions"].get("host_commands", [])
    # What Codex itself and the repository need of the machine's temporary folder, where the job gets one of its own.
    own_temporary = permissions is not None and scratch is not None and closed_folders.available()
    repository = _repository(task["workspace"]["cwd"]) if own_temporary else []
    also = [*repository, Path(private).resolve(), _home().resolve(), Path(binary)] if own_temporary else []
    if commands:
        refused = [command for command in commands if f"{command} ".startswith(GRAPHQL_COMMANDS)]
        notes += WRITES_NOTE.format(cwd=task["workspace"]["cwd"]) + GITHUB_NOTE.format(
            refused=", ".join(f"`{command}`" for command in refused),
            works=", ".join(f"`{command}`" for command in commands if command not in refused))
    if task["job"].get("claims_dir"):
        notes += CLAIMS_NOTE.format(claims_dir=task["job"]["claims_dir"])
    temporary = str(closed_folders.temporary_roots()[0]) if own_temporary else scratch
    if temporary:
        notes += (COPY_NOTE + (OWN_TEMPORARY_NOTE if own_temporary else SHARED_TEMPORARY_NOTE)).format(temporary=temporary)
    notes += LANGUAGE_NOTE
    if own_temporary:
        # The scratch stands in the temporary folder's place, so a worker's note must name that folder.
        instructions = instructions.replace(scratch, temporary)
    settings: dict[str, Any] = {
        "model_reasoning_effort": configuration["effort"],
        "model_auto_compact_token_limit": configuration["auto_compact_tokens"],
        "approval_policy": "never",
        "web_search": "disabled",
        # The skills on this machine are for chats; a job's packet says all it has to do.
        "skills.include_instructions": False,
        "developer_instructions": f"{instructions}\n{notes}",
    }
    if permissions:
        filesystem = dict(permissions["filesystem"])
        if own_temporary:
            filesystem = _with_own_temporary(filesystem, task, repository, also)
        # A shell needs a temporary folder even to read; a read-only job gets one of its own.
        if temporary is None:
            temporary = str(Path(private).resolve() / "tmp")
            Path(temporary).mkdir(exist_ok=True)
        filesystem[temporary] = "write"
        settings.update({
            "features.network_proxy": True,
            "default_permissions": PROFILE,
            f"permissions.{PROFILE}": {**permissions, "filesystem": filesystem},
            "shell_environment_policy.set": {"TMPDIR": temporary},
        })
    # On Linux Codex does not give back a folder to read inside one that its profile denies (checked on 0.179.0).
    jail = closed_folders.curtain(task, scratch=scratch if own_temporary else None, also=also)
    command = [*jail, binary, "exec", *(["resume"] if resume_session else []), "--json", "--ignore-user-config",
               "--ignore-rules", "--skip-git-repo-check", "--model", configuration["model"],
               "--output-schema", str(schema_file)]
    for feature in (*FEATURES_OFF, *(("shell_tool",) if wrapup else ())):
        command += ["--disable", feature]
    if not configuration["session_persistence"]:
        command.append("--ephemeral")
    if not permissions:
        command.append("--dangerously-bypass-approvals-and-sandbox")
    return [*command, *_overrides(settings), *([resume_session] if resume_session else []), "-"], worker_prompt


def run_environment(hard_limit: int, *, job_model: str | None = None, window: int | None = None) -> dict[str, str]:
    """What a run under the runner's context budget gets in its environment: nothing of the CLI's own."""
    return {}


def result(stdout: str) -> dict[str, Any] | None:
    """What a turn ended with: its last `turn.completed` or `turn.failed` event."""
    return next((event for event in reversed(_events(stdout))
                 if event.get("type") in ("turn.completed", "turn.failed")), None)


def _session(stdout: str) -> str | None:
    return next((event.get("thread_id") for event in _events(stdout) if event.get("type") == "thread.started"), None)


def _failure(stdout: str, last: dict[str, Any] | None) -> str | None:
    """Codex's own words for a turn that failed, such as a usage limit or a lost login."""
    if last is not None and last["type"] == "turn.completed":
        return None
    error = (last or {}).get("error")
    words = error.get("message") if isinstance(error, dict) else error
    reported = [event.get("message") for event in _events(stdout) if event.get("type") == "error"]
    found = words or next((message for message in reversed(reported) if message), None)
    return str(found) if found else ("the turn failed" if last else None)


def job_result(run: Any, model: str) -> dict[str, Any]:
    """What a finished run says: its session, its tokens, its structured output, and why it failed, if it did."""
    last = result(run.stdout)
    completed = last is not None and last["type"] == "turn.completed"
    report: dict[str, Any] = {
        "session": _session(run.stdout), "usage": usage(last.get("usage")) if completed else None,
        "context_window": None, "structured_output": None, "failure": None,
    }
    if completed:
        with contextlib.suppress(ValueError, IndexError):
            report["structured_output"] = _without_absent(json.loads(_messages(run.stdout)[-1]))
    elif run.stopped is None:
        words = _failure(run.stdout, last)
        if words:
            report["failure"] = ("worker_turn", words)
        else:
            detail = (run.stderr or run.stdout).strip()[-2000:] or f"exit code {run.returncode}"
            report["failure"] = ("codex_cli", f"Codex did not finish its turn: {detail}")
    return report


# Codex compacts its history at the soft limit; its models take 272k tokens or more. The hard
# limit and the attempts stop no Codex job, but a task needs them.
BUDGETS = {
    "fast": (155000, 180000, 20, 2),
    "standard": (210000, 240000, 30, 3),
    "deep": (210000, 240000, 45, 4),
    "critical": (210000, 240000, 60, 5),
    "exceptional": (210000, 240000, 60, 5),
}
CHAT_BUDGETS = BUDGETS
# A reviewer or a worker compacts at one point for every size; no context is reported, so nothing asks it to finish.
REVIEWER_COMPACTION = {"window_tokens": 210000, "finish_tokens": 210000}
REVIEWER_BUDGETS = {profile: (210000, 240000, grace, attempts) for profile, (_, _, grace, attempts) in BUDGETS.items()}
UPGRADES: dict[tuple[str, str], tuple[str, str]] = {}


def job_rerun(model: str, error: dict[str, Any]) -> None:
    """No Codex job reruns on another route."""
    return None


# Chats: a session that takes a message a turn and keeps its history, as `run_chat` starts it.

# Codex could hold a chat off every write only with its sandbox around the whole chat, and
# then the jobs of other vendors that a skill starts from it could not reach their servers.
CHAT_ACCESS = ("full",)
# The CLI works in the folder it starts in, so the runner makes a chat's worktree.
MAKES_WORKTREE = False


def chat_command(binary: str, record: dict[str, Any], first: bool, access: str) -> list[str]:
    """The command of one session of a chat. The user's own configuration stays out: it has
    held a setting that `gpt-6.3-astra` refuses, so a chat has no MCP servers of the user's."""
    command = [binary, "exec", *([] if first else ["resume"]), "--json", "--ignore-user-config", "--skip-git-repo-check",
               "--model", record["model"]]
    settings: dict[str, Any] = {"model_reasoning_effort": record["effort"], "approval_policy": "never"}
    if access == "full":
        command.append("--dangerously-bypass-approvals-and-sandbox")
    else:
        settings["sandbox_mode"] = "workspace-write"
    return [*command, *_overrides(settings), *([] if first else [record["session"]]), "-"]


def parse_chat(text: str) -> dict[str, Any]:
    """What a turn of a chat printed when it ended: its session, its last reply, its tokens, and its error."""
    last = result(text)
    error = _failure(text, last)
    if last is None:
        return {"session": _session(text), "error": error or "the Codex run printed no result"}
    tokens = usage(last.get("usage"))
    return {
        "session": _session(text),
        "result": next(reversed(_messages(text)), ""),
        "error": error[:500] if error else None,
        "usage": {key: tokens[key] for key in (
            "input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")},
        "cost_usd": None,
    }


def chat_answer(session: str, started: str, last: str) -> str:
    """The answer of a turn: Codex prints every message apart, so the last one is it."""
    return last


def limit_fallback(model: str, effort: str, error: str) -> tuple[str, str] | None:
    """The model and effort a chat goes on with when `error` is the usage limit of its own model: none here."""
    return None


# Messages: a line for a chat that runs, from a script outside it.


def running_chats() -> dict[str, str] | None:
    """Codex has no list of the chats that run, so nothing is known."""
    return None


def message_command(binary: str, chat: dict[str, Any], text: str) -> list[str]:
    """The command that passes `text` to a chat: a turn of the same session, run headless."""
    return [binary, "exec", "resume", "--skip-git-repo-check", str(chat["id"]), text]
