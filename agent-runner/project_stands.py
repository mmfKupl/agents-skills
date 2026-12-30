"""Dev stands shared by every agent chat on one machine.

A stand is the Docker Compose project that a repository's own script starts for one
worktree, such as UI Bakery's `run-bakery-dev-in-docker`. Several chats start stands on
one machine, and each Angular dev server alone takes gigabytes, so a stand starts only
when the memory is free: `stand take` waits for it in a queue, in the order the chats
asked, records who started the stand, why, and until when, and starts it. `stand done` removes it after the work, or only stops it
with `--keep`. The watching service stops and removes the stands that their chats left.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import agent_projects as projects
from agent_projects import ProjectsError

STANDS_FILE = "stands.yaml"
# The chats that wait for memory, first come first: only the first in line may start a
# stand, so a large stand is not passed again and again by smaller ones that came later.
QUEUE_FILE = "stand-queue.yaml"
# A place in line is kept this long after its last check, so that a chat whose
# `stand take` gave up can run it again and keep its place.
QUEUE_KEPT = timedelta(minutes=5)
# The most each service of a stand was seen to take lately, measured by the watching
# service; it replaces the estimate below once a stand has run that service.
SIZES_FILE = "stand-sizes.yaml"
SIZES_KEPT = timedelta(days=7)
# The script that starts a stand, relative to the root of its worktree.
SCRIPT = Path(".codex/skills/run-bakery-dev-in-docker/scripts/bakery-dev-docker.sh")
# What each service takes, in gigabytes, once it has run for a while: measured on the
# UI Bakery VM on 2026-11-27, with the heap of an Angular dev server capped at `HEAP_MB`.
# `automation` runs with a 16 GB heap of its own and took 6.4 GB; `chat` was not measured.
SERVICE_GB = {
    "bakery": 4.5, "workbench": 4.5, "back": 1.5, "datasource": 0.5,
    "chat": 1.0, "automation": 7.0, "jvm-tests": 2.5, "storybook": 4.0,
    "bakery-host": 4.0,
}
MEMORY_ONLY_SERVICES = {"jvm-tests", "storybook", "bakery-host"}
DATABASES_GB = 0.5
# Memory left free after a stand starts, for the chats, tests, and the system.
RESERVE_GB = 2.0
# A stand alone on the machine may be larger than the memory ever free there; it starts
# once this share of all the memory is free, and swap takes the rest. The share keeps it
# from starting while something else, such as a full Maven run, holds gigabytes.
ALONE_SHARE = 0.6
# How much memory an Angular dev server of a stand may use, passed to the stand's script:
# half of the repository's 8096. The script reads it once uibakery/uibakery#7711 is in.
HEAP_MB = 4096
HEAP_VARIABLE = "UI_BAKERY_DEV_NODE_HEAP_MB"
# Since uibakery UIB-7115 the frontends of a stand are built once and served as files: they
# take the memory of a build for about a minute at each start or `restart`, and next to
# nothing after it. The stand's own script lets one build run at a time on the machine. A
# worktree of an older branch, or one that asks for watch mode, still runs `ng serve`.
WATCH_VARIABLE = "UI_BAKERY_DEV_WATCH"
FRONTENDS = {"bakery", "workbench"}
# Measured on 2026-12-30: 28 MB for the server of the built files; 5.4 GB at the peak of a
# `bakery` build with type checking, source maps and this heap.
FRONTEND_GB = 0.1
BUILD_GB = 6.0
BUILD_HEAP_MB = 2560
# A stand that started this recently has not grown to its size yet, so the memory it
# will take is not counted as taken.
GROWING = timedelta(minutes=10)
# How long `stand take` waits for memory by default: below the ten minutes after which
# a chat's command is stopped.
WAIT_MINUTES = 8
POLL_SECONDS = 30.0
# How many times a chat may move its stand's end later while other chats wait in line;
# after that it finishes within the time it has, and takes the stand again from the end
# of the line. With nobody in line a stand is extended freely: it holds up no one.
EXTENDS = 2
# A stand this long past its end is stopped when another chat waits in line. Its chat
# may be waiting for a script that hung: one held a stand for seven hours that way.
OVERDUE_GRACE = timedelta(minutes=5)
# A stand that needs more memory than the machine has starts one large service at a time,
# each built before the next begins. Started all at once, the builds of `automation`,
# `bakery`, and `workbench` peaked together, and on 2026-12-08 `earlyoom` stopped the
# processes of one full stand 30 times in a row while the machine had 12 GB free.
LARGE_GB = 3.0
# After this many failed starts in a row a stand is not started again, unless the chat
# asks with `--again`: a chat's loop took a stand that could not start 40 times in a night.
FAILED_STARTS = 2
FAILED_KEPT = timedelta(minutes=30)
# A container that ended with one of these was stopped from outside, not by its own error:
# SIGTERM and SIGKILL, which is how `earlyoom` and the kernel free memory.
KILLED = re.compile(r"Exited \((143|137)\)")
# A stand whose chat is gone is stopped at once and removed after this.
STOPPED_KEPT = timedelta(days=1)

# The program of a chat's process: the `claude`, `codex`, or `agy` binary, or Claude Code started
# by its version file, as Remote Control starts it: `.../claude/versions/2.1.330`.
CHAT_PROGRAM = re.compile(r"(?:^|/)(?:claude|codex|agy)$|/claude/versions/[^/]+$")


# Names the run folder to the chat of a scheme run (`scheme_chat.RUN_ENV`).
SCHEME_RUN_VARIABLE = "AGENT_SCHEME_RUN"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _path() -> Path:
    return projects._require_home() / STANDS_FILE


def _load(path: Path) -> list[dict[str, Any]]:
    return list((projects._load_mapping(path).get("stands") or []) if path.is_file() else [])


def _save(path: Path, stands: list[dict[str, Any]]) -> None:
    projects._atomic_write(path, projects._dump({"stands": stands}))


def stands_of(folders: list[str], run: str) -> list[dict[str, Any]]:
    """The recorded stands that one of these folders holds or a chat of the scheme run `run` took, each with the
    worktree it is held by: the stand of a pair stands in the folder of the other one."""
    roots = {str(Path(folder).resolve()) for folder in folders}
    found = []
    for stand in _load(_path()):
        own = next((holder for holder in stand.get("holders") or [stand]
                    if holder.get("worktree") in roots or holder.get("run") == run), None)
        if own:
            found.append({**stand, "worktree": own["worktree"]})
    return found


def taken_by(run: str) -> list[str]:
    """The worktrees whose stand only the chats of the scheme run `run` hold: `stand done` lets go of every holder there."""
    return [stand["worktree"] for stand in stands_of([], run)
            if all(holder.get("run") == run for holder in stand["holders"]
                   if holder.get("worktree") == stand["worktree"] and _holder_alive(holder))]


def _queue_path() -> Path:
    return projects._require_home() / QUEUE_FILE


def _load_queue(path: Path, now: datetime) -> list[dict[str, Any]]:
    """The chats in line, without those that stopped waiting: no check for a while, or
    their chat has ended."""
    waiting = list((projects._load_mapping(path).get("queue") or []) if path.is_file() else [])
    return [entry for entry in waiting if now - _time(entry["seen"]) <= QUEUE_KEPT and _alive(entry)]


def _save_queue(path: Path, waiting: list[dict[str, Any]]) -> None:
    projects._atomic_write(path, projects._dump({"queue": waiting}))


def _total_gb() -> float | None:
    """All the memory of the machine; None where the machine does not say."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) / 1024 / 1024
    except OSError:
        return None
    return None


def _available_gb() -> float | None:
    """Memory free for new work, from the kernel; None where the machine does not say."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024 / 1024
    except OSError:
        return None
    return None


def _sizes() -> dict[str, dict[str, Any]]:
    path = projects.home() / SIZES_FILE
    try:
        return dict(projects._load_mapping(path).get("services") or {}) if path.is_file() else {}
    except ProjectsError:
        return {}


def _service_gb(name: str, sizes: dict[str, dict[str, Any]] | None = None) -> float:
    """What a service takes: the most it was seen to take lately, a tenth more for what
    the sampling missed, else the estimate."""
    seen = (sizes if sizes is not None else _sizes()).get(name) or {}
    if seen.get("gb"):
        return round(float(seen["gb"]) * 1.1, 1)
    return SERVICE_GB.get(name, 1.0)


def _builds_once(root: Path) -> bool:
    """Whether the stand of this worktree builds its frontends once instead of running `ng serve`."""
    compose = root / SCRIPT.parent.parent / "assets/compose.yaml"
    return (os.environ.get(WATCH_VARIABLE, "") in ("", "0", "false") and compose.is_file()
            and WATCH_VARIABLE in compose.read_text(encoding="utf-8"))


def _held_sizes(built: bool) -> dict[str, dict[str, Any]]:
    """The measured sizes; the frontends of a stand that builds them once have their own."""
    return {**_sizes(), **({name: {"gb": FRONTEND_GB / 1.1} for name in FRONTENDS} if built else {})}


def _need_gb(services: list[str], built: bool = False) -> float:
    """What the services hold once they are up, without the memory a build takes meanwhile."""
    sizes = _held_sizes(built)
    docker_services = [name for name in services if name not in MEMORY_ONLY_SERVICES]
    db_gb = DATABASES_GB if docker_services else 0.0
    return sum(_service_gb(name, sizes) for name in services) + db_gb


def _steps(services: list[str], built: bool = False) -> list[list[str]]:
    """The services in the order they start: all at once when the machine has the memory
    for the stand, else the small ones with the largest, then one large service more at
    each step, so that no two large builds run together."""
    total, sizes = _total_gb(), _held_sizes(built)
    large = sorted((name for name in services if _service_gb(name, sizes) >= LARGE_GB),
                   key=lambda name: (-_service_gb(name, sizes), name))
    if total is None or _need_gb(services, built) + RESERVE_GB <= total or len(large) < 2:
        return [services]
    small = [name for name in services if name not in large]
    return [sorted([*small, *large[:count]]) for count in range(1, len(large) + 1)]


def _is_chat(command: bytes) -> bool:
    """Whether a command line, as /proc gives it, is a Claude or Codex chat. Only the
    program counts, its first word. The home folder on the shared machine is
    `/home/codex-ivan`, so any command with a path under it has "codex" in its text, and
    the shell that ran `stand take` was taken for the chat: the stand was stopped a
    minute after that shell ended, while the chat still worked."""
    program = command.split(b"\0", 1)[0].decode(errors="replace")
    return bool(CHAT_PROGRAM.search(program))


def _run_process() -> dict[str, Any] | None:
    """The process of the scheme run whose chat runs this command. The chat's own ends with each turn, while the
    stand serves the run's jobs after it; the run releases it at its end."""
    folder = os.environ.get(SCHEME_RUN_VARIABLE)
    try:
        run = projects._load_mapping(Path(folder) / "run.yaml") if folder else {}
        pid = run.get("pid")
        return {"pid": pid, "pid_start": Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]} if pid else None
    except (OSError, ProjectsError):
        return None


def _owner() -> dict[str, Any]:
    """The run whose chat runs this command, or that chat: the nearest Claude or Codex process above it, so
    that the stand can be told apart from one whose chat has ended."""
    chat = projects._chat()
    process = _run_process()
    if process:
        return {**chat, **process}
    pid = os.getppid()
    for _ in range(12):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            command = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            break
        fields = stat.rsplit(")", 1)[1].split()
        if _is_chat(command):
            return {**chat, "pid": pid, "pid_start": fields[19]}
        pid = int(fields[1])
        if pid <= 1:
            break
    return dict(chat)


def _alive(stand: dict[str, Any]) -> bool:
    """Whether any chat that holds the stand still runs. Without a process on record the
    answer is yes: nothing says otherwise."""
    holders = stand.get("holders")
    if isinstance(holders, list) and (
        len(holders) > 1
        or (len(holders) == 1 and holders[0].get("worktree") != stand.get("worktree"))
    ):
        return any(_holder_alive(holder) for holder in holders)
    return _holder_alive(stand)


def _holder_alive(holder: dict[str, Any]) -> bool:
    worktree = holder.get("worktree")
    if worktree and "/.claude/worktrees/" in f"{worktree}/" and not Path(worktree).is_dir():
        return False
    pid = holder.get("pid")
    if not pid:
        return True
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except OSError:
        return False
    return fields[19] == str(holder.get("pid_start"))


def _clean_head(root: Path) -> str | None:
    """Return the exact 40-char HEAD SHA when `root` has a clean working tree, else None."""
    status = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True)
    if status.returncode != 0 or status.stdout.strip():
        return None
    head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True)
    return head.stdout.strip() if head.returncode == 0 and head.stdout.strip() else None


def _worktree(cwd: str | None, *, require_script: bool = True) -> Path:
    found = subprocess.run(["git", "-C", cwd or os.getcwd(), "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True)
    if found.returncode != 0:
        raise ProjectsError(f"{cwd or os.getcwd()} is not inside a git worktree")
    root = Path(found.stdout.strip())
    if require_script and not (root / SCRIPT).is_file():
        raise ProjectsError(f"{root} has no {SCRIPT}; this command starts only the stands that script makes")
    return root


def _script(root: Path, *words: str, capture: bool = False) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, HEAP_VARIABLE: os.environ.get(HEAP_VARIABLE, str(BUILD_HEAP_MB if _builds_once(root) else HEAP_MB))}
    return subprocess.run([str(root / SCRIPT), *words], cwd=root, env=env, text=True,
                          capture_output=capture, stdout=None if capture else sys.stderr)


def _name(root: Path) -> str:
    done = _script(root, "project", capture=True)
    line = next((line for line in done.stdout.splitlines() if line.startswith("Compose project:")), "")
    if done.returncode != 0 or not line:
        raise ProjectsError(f"the stand's script did not name its project: {done.stderr.strip() or done.stdout.strip()}")
    return line.split(":", 1)[1].strip()


def _docker(*words: str) -> list[str]:
    done = subprocess.run(["docker", *words], capture_output=True, text=True)
    return done.stdout.split() if done.returncode == 0 else []


def _docker_lines(*words: str) -> list[str]:
    done = subprocess.run(["docker", *words], capture_output=True, text=True)
    return done.stdout.splitlines() if done.returncode == 0 else []


def _running() -> dict[str, str]:
    """The stands that run now, by project name, with the worktree each serves; also
    those that no chat recorded."""
    found: dict[str, str] = {}
    for line in subprocess.run(["docker", "ps", "--format",
                                '{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.project.working_dir"}}'],
                               capture_output=True, text=True).stdout.splitlines():
        name, _, folder = line.partition("\t")
        if name and str(SCRIPT.parent.parent / "assets") in folder:
            found[name] = folder.split("/" + str(SCRIPT.parent.parent), 1)[0]
    return found


def _remove(name: str, keep: bool) -> None:
    """Stop a stand's containers, or remove them with its network and volumes. Works by
    the project's label, so it needs neither the worktree nor its script."""
    label = f"label=com.docker.compose.project={name}"
    containers = _docker("ps", "-aq", "--filter", label)
    if keep:
        if containers:
            _docker("stop", *containers)
        return
    if containers:
        _docker("rm", "-f", *containers)
    networks = _docker("network", "ls", "-q", "--filter", label)
    if networks:
        _docker("network", "rm", *networks)
    volumes = _docker("volume", "ls", "-q", "--filter", label)
    if volumes:
        _docker("volume", "rm", *volumes)


def _free(stands: list[dict[str, Any]], now: datetime) -> float | None:
    """Memory free for a new stand: what the kernel says, less what the stands that are
    still growing will take."""
    available = _available_gb()
    if available is None:
        return None
    growing = [stand for stand in stands if stand.get("state") == "running"
               and (stand.get("starting") or now - _time(stand["started"]) < GROWING)]
    # What such a stand already took is gone from `available`: only the rest is still to come.
    taken = _taken_gb({stand["name"] for stand in growing})
    return available - sum(max(0.0, _will_take_gb(stand) - taken.get(stand["name"], 0.0)) for stand in growing)


def _will_take_gb(stand: dict[str, Any]) -> float:
    built = bool(stand.get("built"))
    building = built and stand.get("starting") and FRONTENDS & set(stand["services"])
    return _need_gb(stand["services"], built) + (BUILD_GB if building else 0.0)


def _containers(names: set[str]) -> dict[str, tuple[str, str]]:
    """The running containers of these stands: the stand and the service of each."""
    found = {}
    for line in _docker_lines("ps", "--format", '{{.Names}}\t{{.Label "com.docker.compose.project"}}\t'
                              '{{.Label "com.docker.compose.service"}}') if names else []:
        container, project, service = (line.split("\t") + ["", ""])[:3]
        if project in names and service:
            found[container] = (project, service)
    return found


def _usage(containers: dict[str, tuple[str, str]]) -> dict[str, float]:
    """What each of these containers takes now, in gigabytes."""
    lines = _docker_lines("stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}", *containers) if containers else []
    rows = (line.partition("\t") for line in lines)
    return {name: _gigabytes(usage.split("/")[0]) for name, _, usage in rows if name in containers}


def _taken_gb(names: set[str]) -> dict[str, float]:
    containers, taken = _containers(names), {}
    for container, gb in _usage(containers).items():
        stand = containers[container][0]
        taken[stand] = taken.get(stand, 0.0) + gb
    return taken


def _view(stand: dict[str, Any], now: datetime) -> dict[str, Any]:
    until = _time(stand["until"])
    return {key: stand[key] for key in ("name", "worktree", "services", "why", "ticket", "state", "started", "until")
            if stand.get(key)} | {"owner": stand.get("id") or "unknown", "chat_running": _alive(stand),
                                   **({"overdue_minutes": int((now - until).total_seconds() // 60)} if now > until else {})}


def stand_list() -> dict[str, Any]:
    path = _path()
    now = _now()
    stands = _load(path)
    known = {stand["name"] for stand in stands}
    free = _available_gb()
    sizes = _sizes()
    waiting = _load_queue(_queue_path(), now)
    return {"memory_free_gb": round(free, 1) if free is not None else "unknown",
            "built_frontend_gb": {"each": FRONTEND_GB, "while_one_builds": BUILD_GB},
            "service_gb": {name: _service_gb(name, sizes) for name in sorted(set(SERVICE_GB) | set(sizes))},
            "stands": [_view(stand, now) for stand in stands],
            "queue": [{key: entry[key] for key in ("name", "why", "services", "need_gb", "since") if entry.get(key)}
                      | {"waiting_minutes": int((now - _time(entry["since"])).total_seconds() // 60)} for entry in waiting],
            "not_recorded": [{"name": name, "worktree": folder} for name, folder in _running().items() if name not in known]}


def _waiting_text(stands: list[dict[str, Any]], need: float, free: float, now: datetime,
                  services: list[str] | None = None, ahead: list[dict[str, Any]] | None = None, built: bool = False) -> str:
    lines = [f"waiting for memory: the stand starts once {need:.1f} GB is free, {free:.1f} GB is free now"]
    if ahead:
        lines.append(f"place in line: {len(ahead) + 1}; first come the stands of " + "; ".join(
            f"{entry['name']} ({entry.get('why') or 'no reason given'}, {entry.get('need_gb')} GB)" for entry in ahead))
    if services and len(services) > 1:
        sizes = _held_sizes(built)
        parts = ", ".join(f"{service} {_service_gb(service, sizes):.1f} GB" for service in services)
        lines.append(f"or run the checks in parts: start the services one check needs now ({parts}), then "
                     "`agent-projects stand drop <service>` and `stand take <next service>` for the next check")
    for stand in stands:
        lines.append(f"- {stand['name']}: {stand.get('why') or 'no reason given'}, {', '.join(stand['services'])}, "
                     f"{stand.get('state')}, until {stand['until']}")
    return "\n".join(lines)


def _cleanup_deferred_worktree(stand: dict[str, Any]) -> None:
    """Remove an ephemeral chat worktree whose deletion was deferred while a shared stand used it."""
    deferred = stand.get("deferred_ephemeral_worktree")
    if not isinstance(deferred, dict):
        return
    workspace = str(deferred.get("workspace") or "")
    copy = str(deferred.get("copy") or "")
    branch_name = str(deferred.get("name") or "")
    if not workspace or not copy:
        return
    subprocess.run(["git", "-C", workspace, "worktree", "unlock", copy],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["git", "-C", workspace, "worktree", "remove", "--force", copy],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.rmtree(copy, ignore_errors=True)
    subprocess.run(["git", "-C", workspace, "worktree", "prune"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if branch_name:
        subprocess.run(["git", "-C", workspace, "branch", "-D", f"worktree-{branch_name}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def defer_ephemeral_worktree_removal(workspace: str, copy: str, name: str) -> bool:
    """If `copy` backs a recorded stand in `stands.yaml`, defer deleting it until the stand is removed."""
    path = projects.home() / STANDS_FILE
    if not path.is_file():
        return False
    target = str(Path(copy).resolve())
    with projects._locked(path):
        stands = _load(path)
        matched = False
        for stand in stands:
            stand_wt = str(Path(str(stand.get("worktree") or "")).resolve()) if stand.get("worktree") else ""
            if stand_wt == target:
                stand["deferred_ephemeral_worktree"] = {"workspace": workspace, "copy": target, "name": name}
                matched = True
        if matched:
            _save(path, stands)
        return matched


def stand_take(services: list[str], why: str, minutes: int, ticket: str | None, wait: int, cwd: str | None,
               again: bool = False) -> dict[str, Any]:
    """Wait until the machine has the memory for the stand, record it, and start it.
    Two clean worktrees on the exact same HEAD commit share one running Docker stand."""
    if not services:
        raise ProjectsError("name the services the check needs, such as: bakery workbench back datasource")
    memory_only = set(services) <= MEMORY_ONLY_SERVICES
    caller_root = _worktree(cwd, require_script=not memory_only)
    caller_name = _mem_name(caller_root) if memory_only else _name(caller_root)
    head_sha = None if memory_only else _clean_head(caller_root)
    owner = _owner()
    run = os.environ.get(SCHEME_RUN_VARIABLE)
    holder_record = {**owner, "worktree": str(caller_root), **({"run": run} if run else {})}
    path = _path()
    queue_path = _queue_path()
    deadline = time.monotonic() + wait * 60
    told = 0.0
    shared_attach = False
    wait_for_starting = False
    while True:
        with projects._locked(path):
            now = _now()
            stands = _load(path)
            waiting = _load_queue(queue_path, now)
            shared_attach = False
            mine = next(
                (
                    stand for stand in stands
                    if any(h.get("worktree") == str(caller_root) for h in (stand.get("holders") or []))
                ),
                None,
            )
            if mine is not None and mine["name"] != caller_name:
                shared_attach = True
            if mine is None:
                mine = next((stand for stand in stands if stand["name"] == caller_name), None)
            if mine is None and head_sha:
                mine = next(
                    (
                        stand for stand in stands
                        if stand.get("state") == "running"
                        and stand.get("head_sha") == head_sha
                        and Path(str(stand.get("worktree", ""))).is_dir()
                    ),
                    None,
                )
                if mine is not None:
                    shared_attach = True
            name = mine["name"] if mine is not None else caller_name
            root = Path(mine["worktree"]) if mine is not None and shared_attach else caller_root
            others = [stand for stand in stands if stand["name"] != name]
            failed = int((mine or {}).get("failed_starts") or 0)
            if failed >= FAILED_STARTS and not again and now - _time(mine["stopped"]) < FAILED_KEPT:
                raise ProjectsError(
                    f"this stand failed to start {failed} times in a row, last at {mine['stopped']}, and is not started "
                    f"again: {mine.get('failure') or 'read the output of that start'}. Fix the cause or name fewer "
                    "services, then `agent-projects stand take --again ...` starts it once more. Do not wait in a "
                    "loop for this: tell the developer what stops the stand")
            free = _free(others, now)
            # A stand already up for this worktree (or shared clean HEAD) takes the memory of
            # its services already; only the services it adds need room.
            running_here = mine is not None and mine.get("state") == "running"
            adding = [service for service in services if not running_here or service not in mine["services"]]
            had_docker = running_here and any(s not in MEMORY_ONLY_SERVICES for s in (mine or {}).get("services") or [])
            adding_docker = any(s not in MEMORY_ONLY_SERVICES for s in adding)
            built = not memory_only and _builds_once(root)
            need = _need_gb(adding, built) - (DATABASES_GB if had_docker and adding_docker else 0)
            # A build ends within a minute, so its memory also is what is left over after it.
            spare = BUILD_GB if built and FRONTENDS & set(adding) else RESERVE_GB
            # A stand larger than the memory ever free on the machine ran before, with
            # swap, while it was the only one. So alone it waits only until most of the
            # memory is free, not for all it will take.
            alone = not any(stand.get("state") == "running" for stand in others)
            total = _total_gb()
            enough = need + spare if not alone or total is None else min(need + spare, total * ALONE_SHARE)
            place = next((entry for entry in waiting if entry["name"] == caller_name), None)
            place = {**(place or {"since": _stamp(now), **owner}), "name": caller_name, "why": why, "services": adding,
                     "need_gb": round(enough, 1), "seen": _stamp(now)}
            others_waiting = [entry for entry in waiting if entry["name"] != caller_name]
            # The line keeps its order; this chat keeps the place it had.
            waiting = [*others_waiting, place] if len(others_waiting) == len(waiting) else \
                [place if entry["name"] == caller_name else entry for entry in waiting]
            ahead = waiting[:waiting.index(place)]
            if not adding or free is None or ((not ahead or running_here) and free >= enough):
                _save_queue(queue_path, others_waiting)
                # Taking a running stand again moves its end, so it counts as an extension.
                extended = int(mine.get("extended") or 0) if running_here and not shared_attach else 0
                refused = running_here and not shared_attach and bool(others_waiting) and extended >= EXTENDS
                existing_holders = [
                    h for h in ((mine or {}).get("holders") or ([{key: mine[key] for key in ("id", "host", "pid", "pid_start", "worktree") if key in mine}] if running_here and mine else []))
                    if _holder_alive(h) and not (h.get("worktree") == str(caller_root) and h.get("id") == owner.get("id"))
                ]
                holders = [*existing_holders, holder_record]
                wait_for_starting = bool(shared_attach and (mine or {}).get("starting"))
                new_until = _stamp(now + timedelta(minutes=minutes))
                if running_here and mine and mine.get("until", "") > new_until:
                    new_until = mine["until"]
                primary_owner = {k: v for k, v in (holders[0] if holders else owner).items() if k not in ("worktree", "run")}
                deferred_meta = (mine or {}).get("deferred_ephemeral_worktree")
                entry = {
                    "name": name, "worktree": str(root),
                    "services": sorted(set(services) | set((mine or {}).get("services") or ([] if not running_here else []))),
                    "why": why, **({"ticket": ticket} if ticket else {}), "state": "running",
                    **({"head_sha": head_sha} if head_sha and (not running_here or (mine or {}).get("head_sha") == head_sha) else {}),
                    **({"built": True} if built else {}),
                    **({"starting": True} if (adding and not memory_only and not wait_for_starting) or wait_for_starting else {}),
                    **({"deferred_ephemeral_worktree": deferred_meta} if deferred_meta else {}),
                    "holders": holders,
                    "started": (mine or {}).get("started") if running_here else _stamp(now),
                    "until": mine["until"] if refused else new_until,
                    "extended": extended + (1 if running_here and not shared_attach and others_waiting and not refused else 0),
                    **primary_owner,
                }
                _save(path, [*others, entry])
                break
            _save_queue(queue_path, waiting)
        if time.monotonic() >= deadline:
            parts = "run the checks in parts as above, " if len(adding) > 1 else ""
            raise ProjectsError(_waiting_text(others, enough, free, now, adding, ahead, built) + f"\nstill not enough after {wait} minutes: "
                                f"run the same command again within {int(QUEUE_KEPT.total_seconds() // 60)} minutes to keep "
                                f"the place in line, {parts}"
                                "or `agent-projects stand list` to see who holds the memory")
        if time.monotonic() - told >= 300 or not told:
            print(_waiting_text(others, enough, free, now, adding, ahead, built), file=sys.stderr, flush=True)
            told = time.monotonic()
        time.sleep(POLL_SECONDS)

    if wait_for_starting:
        while True:
            current = next((s for s in _load(path) if s["name"] == name), None)
            if current is None or current.get("state") != "running":
                raise ProjectsError(f"shared stand {name} failed while starting: {(current or {}).get('failure') or 'stopped'}")
            if not current.get("starting"):
                break
            if time.monotonic() >= deadline:
                raise ProjectsError(f"shared stand {name} is still starting after {wait} minutes")
            time.sleep(min(2.0, max(0.05, deadline - time.monotonic())))
        if adding and not memory_only:
            with projects._locked(path):
                _save(path, [{**stand, "starting": True} if stand["name"] == name else stand for stand in _load(path)])

    docker_to_start = [s for s in entry["services"] if s not in MEMORY_ONLY_SERVICES]
    if adding and docker_to_start:
        steps = _steps(docker_to_start, built)
        if len(steps) > 1:
            print(f"the stand needs about {_need_gb(docker_to_start, built):.1f} GB and the machine has {_total_gb():.1f} GB, so it "
                  f"starts in {len(steps)} steps, one large service at a time", file=sys.stderr, flush=True)
        done = None
        for step in steps:
            done = _script(root, "up", *step)
            if done.returncode != 0:
                break
        if done is not None and done.returncode != 0:
            # Before the containers are stopped here, which ends every one of them with 143.
            killed = sorted(line.split()[0] for line in _docker_lines(
                "ps", "-a", "--filter", f"label=com.docker.compose.project={name}", "--format", "{{.Names}} {{.Status}}")
                if KILLED.search(line))
            failure = (f"{', '.join(killed)} ended with 143 or 137, which is a process stopped from outside: on this machine "
                       "`earlyoom` does that when memory runs out (`sudo journalctl -u earlyoom --since -10min` shows it), "
                       "so the stand does not fit in the memory that is free" if killed else
                       "the cause is in the output above and in `docker logs` of the container that ended")
            _remove(name, keep=True)
            with projects._locked(path):
                _save(path, [{k: v for k, v in {**stand, "state": "stopped", "stopped": _stamp(_now()),
                              "failed_starts": failed + 1, "failure": failure}.items() if k != "starting"}
                             if stand["name"] == name else stand for stand in _load(path)])
            raise ProjectsError(f"the stand's script failed to start {', '.join(step)} (exit {done.returncode}): {failure}. "
                                "This is not a wait for memory: do not run the same command again before the cause "
                                "is fixed. The stand's containers are stopped with their logs kept, and its memory "
                                f"is free for other chats; `agent-projects stand done` removes it. After {FAILED_STARTS} "
                                "failed starts in a row the stand is not started again without `--again`")
        with projects._locked(path):
            _save(path, [{k: v for k, v in stand.items() if k != "starting"} if stand["name"] == name else stand
                         for stand in _load(path)])
    url = _script(root, "url", capture=True).stdout.strip() if "bakery" in entry["services"] and not memory_only else ""
    return {
        "stand": name,
        "services": entry["services"],
        "until": entry["until"],
        **({"shared": True, "stand_worktree": str(root)} if shared_attach else {}),
        **({"url": url} if url else {}),
        **({"not_extended": _refusal(len(others_waiting))} if refused else {}),
        "next": "run `agent-projects stand done` right after the last check that needs the stand",
    }


def stand_done(keep: bool, cwd: str | None, name: str | None = None) -> dict[str, Any]:
    """Remove the stand after the work, or detach this holder when another paired chat shares it."""
    path = _path()
    caller_root: Path | None = None
    removed_records: list[dict[str, Any]] = []
    if name is None:
        caller_root = _worktree(cwd, require_script=False)
        with projects._locked(path):
            stands = _load(path)
            shared = next(
                (
                    s for s in stands
                    if any(h.get("worktree") == str(caller_root) for h in (s.get("holders") or []))
                ),
                None,
            )
            if shared is not None:
                remaining = [
                    h for h in (shared.get("holders") or [])
                    if _holder_alive(h) and h.get("worktree") != str(caller_root)
                ]
                if remaining and shared.get("state") == "running":
                    shared["holders"] = remaining
                    for key in ("id", "host", "pid", "pid_start"):
                        shared.pop(key, None)
                        if key in remaining[0]:
                            shared[key] = remaining[0][key]
                    _save(path, stands)
                    return {
                        "stand": shared["name"],
                        "state": f"shared: detached this worktree; kept running for {len(remaining)} other holder(s)",
                    }
                name = shared["name"]
                stand_root = Path(shared["worktree"])
                memory_only = set(shared.get("services") or []) <= MEMORY_ONLY_SERVICES
            else:
                memory_only = not (caller_root / SCRIPT).is_file()
                name = _mem_name(caller_root) if memory_only else _name(caller_root)
                stand_root = caller_root
        if not memory_only and (stand_root / SCRIPT).is_file():
            # The repository's own clean-up first: it knows its stand best.
            _script(stand_root, "down" if keep else "cleanup")
    _remove(name, keep)
    with projects._locked(path):
        queue_path = _queue_path()
        waiting = _load_queue(queue_path, _now())
        drop_names = {name, *({_mem_name(caller_root), _name(caller_root)} if caller_root and (caller_root / SCRIPT).is_file() else set())}
        if any(entry["name"] in drop_names for entry in waiting):
            _save_queue(queue_path, [entry for entry in waiting if entry["name"] not in drop_names])
        stands = _load(path)
        removed_records = [stand for stand in stands if stand["name"] == name]
        kept = [stand for stand in stands if stand["name"] != name]
        if keep:
            kept += [{**stand, "state": "stopped", "stopped": _stamp(_now()), "holders": []} for stand in removed_records]
        _save(path, kept)
    if not keep:
        for removed in removed_records:
            _cleanup_deferred_worktree(removed)
    return {"stand": name, "state": "stopped, its databases kept" if keep else "removed"}


def _mem_name(root: Path) -> str:
    """The name of a stand of memory-only services; folders of one name, such as each review run's checkout/,
    get different names."""
    return f"mem-{root.parent.name}-{root.name}"


def _is_memory_only(services: list[str] | None) -> bool:
    return bool(services) and set(services) <= MEMORY_ONLY_SERVICES


def _find_recorded_stand(stands: list[dict[str, Any]], root: Path) -> tuple[dict[str, Any] | None, str]:
    by_holder = next(
        (
            stand for stand in stands
            if any(h.get("worktree") == str(root) for h in (stand.get("holders") or []))
        ),
        None,
    )
    if by_holder is not None:
        return by_holder, by_holder["name"]
    mem_name = _mem_name(root)
    by_mem = next((stand for stand in stands if stand["name"] == mem_name), None)
    if by_mem is not None:
        return by_mem, mem_name
    if (root / SCRIPT).is_file():
        own_name = _name(root)
        return next((stand for stand in stands if stand["name"] == own_name), None), own_name
    return None, mem_name


def stand_drop(services: list[str], cwd: str | None) -> dict[str, Any]:
    """Stop some services of this worktree's stand, so that the next part of the checks
    has their memory; the databases and the other services keep running."""
    root = _worktree(cwd)
    path = _path()
    with projects._locked(path):
        stands = _load(path)
        found, name = _find_recorded_stand(stands, root)
        if found is None:
            raise ProjectsError(f"{name} is not recorded; start it with `agent-projects stand take`")
        live_holders = [h for h in (found.get("holders") or []) if _holder_alive(h)]
        if len(live_holders) > 1:
            raise ProjectsError(
                f"{name} is shared by {len(live_holders)} holders; do not drop services while another holder uses the stand"
            )
    for service in services:
        containers = _docker("ps", "-q", "--filter", f"label=com.docker.compose.project={name}",
                             "--filter", f"label=com.docker.compose.service={service}")
        if containers:
            _docker("stop", *containers)
    with projects._locked(path):
        stands = _load(path)
        found = next((stand for stand in stands if stand["name"] == name), None)
        if found is None:
            raise ProjectsError(f"{name} is not recorded; start it with `agent-projects stand take`")
        found["services"] = [service for service in found["services"] if service not in services]
        _save(path, stands)
    return {"stand": name, "services": found["services"],
            "next": "`agent-projects stand take <services>` starts the next part"}


def _refusal(waiting: int) -> str:
    return (f"the stand's end was moved {EXTENDS} times already while other chats waited, and {waiting} wait now: finish the "
            "check within the time it has, then `agent-projects stand done` and `stand take` again from the end of the line")


def stand_extend(minutes: int, cwd: str | None) -> dict[str, Any]:
    root = _worktree(cwd, require_script=False)
    path = _path()
    with projects._locked(path):
        now = _now()
        stands = _load(path)
        found, name = _find_recorded_stand(stands, root)
        if found is None:
            raise ProjectsError(f"{name} is not recorded; start it with `agent-projects stand take`")
        waiting = [entry for entry in _load_queue(_queue_path(), now) if entry["name"] != name]
        extended = int(found.get("extended") or 0)
        if waiting and extended >= EXTENDS:
            raise ProjectsError(f"not extended, the stand ends at {found['until']}: " + _refusal(len(waiting)))
        candidate_until = _stamp(now + timedelta(minutes=minutes))
        found["until"] = max(str(found.get("until") or ""), candidate_until)
        found["extended"] = extended + (1 if waiting else 0)
        _save(path, stands)
    return {"stand": name, "until": found["until"]}


def sweep(now: datetime | None = None) -> list[str]:
    """Stop the stands that their chats left, and remove them a day later or once their
    worktree is gone. The watching service runs this on every cycle; it returns what it did."""
    path = projects.home() / STANDS_FILE
    if not path.is_file():
        return []
    now = now or _now()
    done: list[str] = []
    deferred_to_clean: list[dict[str, Any]] = []
    # A stand on record with no container running takes no memory, so nobody waits for it.
    up = _running()
    with projects._locked(path):
        stands = _load(path)
        waiting = _load_queue(_queue_path(), now)
        kept = []
        for stand in stands:
            gone = not Path(stand["worktree"]).is_dir()
            stopped = stand.get("state") == "stopped"
            if gone or (stopped and now - _time(stand.get("stopped") or stand["until"]) > STOPPED_KEPT):
                _remove(stand["name"], keep=False)
                deferred_to_clean.append(stand)
                done.append(f"removed the stand {stand['name']}: " + ("its worktree is gone" if gone else "stopped for a day"))
                continue
            memory_only = _is_memory_only(stand.get("services"))
            if not stopped and not _alive(stand):
                _remove(stand["name"], keep=True)
                stand = {**stand, "state": "stopped", "stopped": _stamp(now)}
                done.append(f"stopped the stand {stand['name']}: the chat that took it has ended")
            elif (not stopped and now - _time(stand["until"]) > OVERDUE_GRACE
                  and (memory_only or any(entry["name"] != stand["name"] for entry in waiting))):
                _remove(stand["name"], keep=True)
                stand = {**stand, "state": "stopped", "stopped": _stamp(now)}
                reason = (
                    f"its memory reservation ended at {stand['until']}"
                    if memory_only and not any(entry["name"] != stand["name"] for entry in waiting)
                    else f"its time ended at {stand['until']} and another chat waits"
                )
                done.append(f"stopped the stand {stand['name']}: {reason}")
            elif not stopped and not memory_only and now - _time(stand["started"]) >= GROWING and stand["name"] not in up:
                stand = {**stand, "state": "stopped", "stopped": _stamp(now)}
                done.append(f"marked the stand {stand['name']} stopped: it has no running containers")
            kept.append(stand)
        if kept != stands:
            _save(path, kept)
    for removed in deferred_to_clean:
        _cleanup_deferred_worktree(removed)
    _measure([stand for stand in kept if stand.get("state") == "running"
              and now - _time(stand["started"]) >= GROWING], now)
    # A stand that no chat recorded is left alone while its worktree exists.
    recorded = {stand["name"] for stand in stands}
    for name, folder in _running().items():
        if name not in recorded and folder and not Path(folder).is_dir():
            _remove(name, keep=False)
            done.append(f"removed the stand {name}, which no chat recorded: its worktree is gone")
    return done


def _gigabytes(text: str) -> float:
    """A size as `docker stats` prints it, such as `1.5GiB` or `812MiB`, in gigabytes."""
    number = text.strip().rstrip("iBb")
    units = {"K": 1 / 1024 / 1024, "M": 1 / 1024, "G": 1.0, "T": 1024.0}
    try:
        return float(number[:-1]) * units[number[-1]] if number and number[-1] in units else float(number) / 1024 ** 3
    except ValueError:
        return 0.0


def _measure(stands: list[dict[str, Any]], now: datetime) -> None:
    """Note the most each service of the grown stands takes now, so that `stand take`
    counts what the services really take rather than the estimate."""
    names = {stand["name"] for stand in stands}
    if not names:
        return
    built = {stand["name"] for stand in stands if stand.get("built")}
    containers = _containers(names)
    taken: dict[str, float] = {}
    for container, gb in _usage(containers).items():
        stand, service = containers[container]
        # A build that runs at this moment would be kept as what `ng serve` takes.
        if not (stand in built and service in FRONTENDS):
            taken[service] = max(taken.get(service, 0.0), gb)
    if not taken:
        return
    path = projects.home() / SIZES_FILE
    with projects._locked(path):
        sizes = _sizes()
        for service, gb in taken.items():
            seen = sizes.get(service) or {}
            fresh = seen.get("at") and now - _time(seen["at"]) < SIZES_KEPT
            if gb > 0 and (not fresh or gb > float(seen.get("gb") or 0)):
                sizes[service] = {"gb": round(gb, 2), "at": _stamp(now)}
        projects._atomic_write(path, projects._dump({"services": sizes}))


def add_commands(commands: Any) -> None:
    stand = commands.add_parser("stand", help="start, list, and remove dev stands shared by the chats on this "
                                              "machine").add_subparsers(dest="action", required=True)
    take = stand.add_parser("take", help="wait for the memory, record the stand, and start it")
    take.add_argument("services", nargs="+", help="the services the check needs, as the stand's script names them")
    take.add_argument("--why", required=True, help="what the stand is for, such as: UIB-123: video of the editor")
    take.add_argument("--minutes", type=int, default=30, help="how long the stand is needed")
    take.add_argument("--ticket")
    take.add_argument("--wait", type=int, default=WAIT_MINUTES, help="how many minutes to wait for memory")
    take.add_argument("--cwd", help="the worktree, when it is not the current folder")
    take.add_argument("--again", action="store_true",
                      help="start a stand that failed to start twice in a row, once its cause is fixed")
    done = stand.add_parser("done", help="remove the stand after the work; --keep only stops it")
    done.add_argument("--keep", action="store_true", help="stop the containers and keep the databases")
    done.add_argument("--cwd")
    done.add_argument("--name", help="a stand by its name, such as one whose worktree is gone")
    drop = stand.add_parser("drop", help="stop some services of the stand, to run the next part of the checks")
    drop.add_argument("services", nargs="+")
    drop.add_argument("--cwd")
    extend = stand.add_parser("extend", help="say that the stand is needed for longer")
    extend.add_argument("--minutes", type=int, required=True)
    extend.add_argument("--cwd")
    stand.add_parser("list", help="print the stands, who took them, why, and until when")


def run(args: argparse.Namespace) -> dict[str, Any]:
    if args.action == "take":
        return stand_take(args.services, args.why, args.minutes, args.ticket, args.wait, args.cwd, args.again)
    if args.action == "done":
        return stand_done(args.keep, args.cwd, args.name)
    if args.action == "drop":
        return stand_drop(args.services, args.cwd)
    if args.action == "extend":
        return stand_extend(args.minutes, args.cwd)
    return stand_list()
