#!/usr/bin/env python3
"""Projects, ticket records, and reports shared by every agent chat on one machine."""

from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import yaml

import agent_vendors
import safe_files

HOME_VARIABLE = "AGENT_PROJECTS_HOME"
# The event whose run a chat is: the watching script sets it, and a report filed there names it.
EVENT_VARIABLE = "AGENT_PROJECTS_EVENT"
# The pair id shared by two parallel reviews of one ticket, so neither mistakes the other
# for an unintended duplicate or peeks at its partner's filed report.
PAIR_VARIABLE = "AGENT_PROJECTS_PAIR"
WORKFLOWS = ("review", "brainstorm", "develop", "draft", "other")
TRACKERS = ("linear", "files")
SKIPPED = "skipped: the agent-projects folder does not exist"
PROJECT_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
TICKET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
REPORT_KIND = re.compile(r"[a-z][a-z0-9-]*")
# News that no chat reads must not grow without end.
NEWS_KEPT = 200
# For `ticket wait` and `watch wait`: how often they look, how long a new chat may take
# to record its ticket, and how long a line may take to reach the project chat.
WAIT_SECONDS = 5.0
TAKE_SECONDS = 900.0
GRACE_SECONDS = 300.0
# Where `report copy` puts a report inside a chat's working directory.
COPIES = ".agent-reports"
MEDIA = re.compile(r"\.(?:png|jpe?g|gif|webp|webm|mp4)$", re.IGNORECASE)
IMAGE = re.compile(r"\.(?:png|jpe?g|gif|webp)$", re.IGNORECASE)
# The application draws a picture in a report only when the picture is inside the file, and it
# shows a file of much more than about 20 KB as plain text. So a copy carries small previews.
# Previews of one paragraph stand in a row under it, all of one height.
PREVIEW_HEIGHT = 160
PREVIEW_BUDGET = 16_000


def under(text: str, previews: list[str]) -> str:
    """Move the previews marked in a paragraph to a row of their own after it, in the same list
    item, so that a picture never stands inside a sentence. A table row keeps only its links."""
    lines: list[str] = []
    waiting: list[str] = []
    indent = ""

    def flush() -> None:
        if waiting:
            lines.extend(["", indent + " ".join(waiting)])
            waiting.clear()

    for line in text.split("\n"):
        item = re.match(r"\s*(?:[-*+]|\d+[.)])\s+", line)
        # A paragraph ends at a blank line, a new list item, a heading, or a table.
        if not line.strip() or item or line.lstrip().startswith(("#", "|", "```")):
            flush()
        marked = [previews[int(number)] for number in re.findall(r"\x00(\d+)\x00", line)]
        line = re.sub(r"\x00\d+\x00", "", line)
        lines.append(line)
        if marked and not line.lstrip().startswith("|"):
            if not waiting:
                indent = " " * len(item.group(0)) if item else re.match(r"\s*", line).group(0)
            waiting.extend(marked)
    flush()
    return "\n".join(lines)


def preview(image: Path) -> str | None:
    """A small JPEG of the picture as a data address, or None when it cannot be made."""
    try:
        from PIL import Image
        with Image.open(image) as picture:
            picture = picture.convert("RGB")
            picture.thumbnail((PREVIEW_HEIGHT * 3, PREVIEW_HEIGHT))
            buffer = io.BytesIO()
            picture.save(buffer, "JPEG", quality=50, optimize=True)
    except Exception:   # no Pillow, or a file it cannot read: the link alone is shown
        return None
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


class ProjectsError(ValueError):
    pass


def home() -> Path:
    configured = os.environ.get(HOME_VARIABLE)
    return Path(configured).expanduser() if configured else Path.home() / "agent-projects"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _chat(chat_id: str | None = None) -> dict[str, str]:
    """The calling chat: each vendor exports its own session variable."""
    host, session = agent_vendors.session_id() or ("unknown", "unknown")
    return {"id": chat_id or session, "host": host}


def _project_name(value: str) -> str:
    if not PROJECT_NAME.fullmatch(value):
        raise ProjectsError(f"project name must be lowercase letters, digits, and dashes: {value!r}")
    return value


def _ticket_id(value: str) -> str:
    if not TICKET_ID.fullmatch(value) or ".." in value:
        raise ProjectsError(f"ticket id must be letters, digits, dots, dashes, underscores: {value!r}")
    # Tracker ids such as uib-123 are written in upper case; other ids stay as given.
    return value.upper() if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*-[0-9]+", value) else value


def _require_home() -> Path:
    root = home()
    if not root.is_dir():
        raise ProjectsError(f"{root} does not exist; run `agent-projects init` first")
    return root


def _project_dir(root: Path, name: str) -> Path:
    return root / f"project-{_project_name(name)}"


_atomic_write = safe_files.atomic_write


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    # Several chats write the same ticket and project files at once.
    lock_path = path.with_name(f".{path.name}.lock")
    with lock_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def _dump(document: Any) -> str:
    return yaml.safe_dump(document, allow_unicode=True, sort_keys=False, width=1000)


def _load_mapping(path: Path) -> dict[str, Any]:
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ProjectsError(f"{path} is not valid YAML: {error}") from error
    if not isinstance(document, dict):
        raise ProjectsError(f"{path} must hold a YAML mapping")
    return document


def _load_project(root: Path, name: str) -> tuple[Path, dict[str, Any]]:
    path = _project_dir(root, name) / "project.yaml"
    if not path.is_file():
        raise ProjectsError(f"project {name!r} does not exist; create it with `agent-projects project create`")
    return path, _load_mapping(path)


def _ticket_path(root: Path, ticket: str) -> Path:
    return root / "tickets" / f"{ticket}.md"


def _load_ticket(path: Path, ticket: str) -> tuple[dict[str, Any], str]:
    """A ticket file is YAML front matter the command owns, then a history a person may edit."""
    if not path.is_file():
        return {"ticket": ticket, "projects": [], "taken": [], "reports": [], "links": {}}, f"# {ticket}\n\n## History\n\n"
    text = path.read_text(encoding="utf-8")
    parts = text.split("---\n", 2)
    if len(parts) != 3 or parts[0]:
        raise ProjectsError(f"{path} must start with YAML front matter between `---` lines")
    try:
        meta = yaml.safe_load(parts[1])
    except yaml.YAMLError as error:
        raise ProjectsError(f"{path} front matter is not valid YAML: {error}") from error
    if not isinstance(meta, dict):
        raise ProjectsError(f"{path} front matter must be a YAML mapping")
    for key, empty in (("projects", []), ("taken", []), ("reports", []), ("links", {})):
        meta.setdefault(key, empty)
    return meta, parts[2].lstrip("\n")


def _save_ticket(path: Path, meta: dict[str, Any], body: str) -> None:
    _atomic_write(path, f"---\n{_dump(meta)}---\n\n{body}")


def _event(body: str, text: str) -> str:
    line = f"- {_now()} {' '.join(text.split())}\n"
    head = body.rstrip()
    if not head:
        return line
    # Events form one list; anything else before them, such as a heading, gets a blank line.
    return f"{head}\n{line}" if head.splitlines()[-1].startswith("- ") else f"{head}\n\n{line}"


def _who(entry: dict[str, Any]) -> str:
    title = entry.get("title")
    return f'"{title}" ({entry["host"]})' if title else f'chat {entry["id"]} ({entry["host"]})'


def init() -> dict[str, Any]:
    root = home()
    created = not root.is_dir()
    for directory in (root, root / "tickets", root / "triggers"):
        directory.mkdir(parents=True, exist_ok=True)
    import project_watch

    return {"home": str(root), "created": created, "projects": _project_names(root), **project_watch.summary()}


def _project_names(root: Path) -> list[str]:
    return sorted(path.parent.name.removeprefix("project-") for path in root.glob("project-*/project.yaml"))


def _this_chat_project(root: Path) -> str | None:
    """The project whose chat is the calling chat, if any."""
    session = _chat()["id"]
    mine = [name for name in _project_names(root)
            if str((_load_project(root, name)[1].get("chat") or {}).get("id")) == session]
    return mine[0] if len(mine) == 1 else None


def project_create(name: str, repository: str, tracker: str, scope: list[str], tickets: list[str],
                   section: bool = True) -> dict[str, Any]:
    root = _require_home()
    folder = _project_dir(root, name)
    path = folder / "project.yaml"
    if path.exists():
        raise ProjectsError(f"project {name!r} already exists: {path}")
    scope_map: dict[str, Any] = {}
    for item in scope:
        key, _, value = item.partition("=")
        # A key the watching script does not read would cover nothing and say nothing.
        if not value or key not in ("linear_project", "assignee") or (key == "assignee" and value != "current_user"):
            raise ProjectsError(f"--scope takes linear_project=<name> or assignee=current_user, got {item!r}")
        scope_map[key] = value
    if tickets:
        scope_map["tickets"] = [_ticket_id(ticket) for ticket in tickets]
    (folder / "reports").mkdir(parents=True, exist_ok=True)
    document = {
        "name": name,
        "repository": str(Path(repository).expanduser()),
        "tracker": tracker,
        "scope": scope_map,
        "triggers": [],
        # Whether the project's chats file themselves into one sidebar section.
        "section": section,
        "created": _now(),
    }
    _atomic_write(path, _dump(document))
    return {**document, "folder": str(folder)}


def project_show(name: str) -> dict[str, Any]:
    root = _require_home()
    _, document = _load_project(root, name)
    # A project made before the field existed has the default, which is on.
    return {**document, "section": document.get("section", True), "folder": str(_project_dir(root, name))}


def project_section(name: str, on: bool) -> dict[str, Any]:
    """Turn on or off the filing of the project's chats into one sidebar section."""
    root = _require_home()
    path, _ = _load_project(root, name)
    with _locked(path):
        _, document = _load_project(root, name)
        document["section"] = on
        _atomic_write(path, _dump(document))
    return {"project": name, "section": on}


def project_chat(name: str, title: str | None, chat_id: str | None) -> dict[str, Any]:
    """Remember which chat manages the project, so that runs know where to report."""
    root = _require_home()
    path, _ = _load_project(root, name)
    with _locked(path):
        _, document = _load_project(root, name)
        earlier = (document.get("chat") or {}).get("id")
        document["chat"] = {**_chat(chat_id), **({"title": title} if title else {}), "since": _now()}
        _atomic_write(path, _dump(document))
    if earlier != document["chat"]["id"]:
        news_take(root, name)                # what an earlier chat did not read is old
    return {"project": name, "chat": document["chat"]}


STALE_HOLDER_SECONDS = 24 * 3600
STALE_TRANSCRIPT_IDLE_SECONDS = 6 * 3600


def _session_recently_active(session_id: str, now_ts: float) -> bool:
    if not session_id:
        return False
    for vendor in agent_vendors.VENDORS.values():
        path = vendor.transcript(session_id)
        with contextlib.suppress(OSError):
            if path and (now_ts - path.stat().st_mtime) < STALE_TRANSCRIPT_IDLE_SECONDS:
                return True
    return False


def _scheme_run_data(root: Path, entry_id: str) -> dict[str, Any] | None:
    if not entry_id.startswith("scheme-"):
        return None
    run_file = root / "scheme-runs" / entry_id.removeprefix("scheme-") / "run.yaml"
    with contextlib.suppress(OSError, yaml.YAMLError):
        loaded = yaml.safe_load(run_file.read_text(encoding="utf-8")) if run_file.is_file() else None
        return loaded if isinstance(loaded, dict) else None
    return None


def _reconcile_scheme_locks(root: Path, path: Path, ticket: str, stop_parent: str | None = None, reason: str = "") -> bool:
    if not path.is_file():
        return False
    with contextlib.suppress(ProjectsError, OSError):
        changed = False
        for entry in _load_ticket(path, ticket)[0].get("taken") or []:
            eid = str(entry.get("id") or "")
            data = _scheme_run_data(root, eid)
            if not data:
                continue
            folder = root / "scheme-runs" / eid.removeprefix("scheme-")
            with contextlib.suppress(Exception):
                import scheme
                if stop_parent and data.get("parent_chat") == stop_parent and data.get("status") not in ("completed", "stopped"):
                    scheme.stop_run(folder, reason or f"parent chat released {ticket}")
                    changed = True
                elif data.get("status") == "running" and scheme.open_run(folder).data.get("status") != "running":
                    changed = True
        return changed
    return False


def _prune_removed_worktrees(meta: dict[str, Any], body: str) -> str:
    """Release stale ticket holders whose `.claude/worktrees/` folder was deleted, whose
    scheme run ended, or whose session is older than 24h with no transcript activity in the last 6h."""
    now_dt = datetime.now(timezone.utc)
    now_ts = now_dt.timestamp()
    root = home()
    kept: list[dict[str, Any]] = []
    for entry in meta.get("taken") or []:
        cwd = str(entry.get("cwd") or "")
        if entry.get("cwd_existed") and cwd and "/.claude/worktrees/" in f"{cwd}/" and not Path(cwd).is_dir():
            body = _event(body, f"released by {_who(entry)}: worktree removed")
            continue
        scheme_data = _scheme_run_data(root, str(entry.get("id") or ""))
        if scheme_data and scheme_data.get("status") in ("completed", "failed", "stopped", "needs_user_input"):
            body = _event(body, f"released by {_who(entry)}: scheme run ended ({scheme_data['status']})")
            continue
        since_raw = entry.get("since")
        if isinstance(since_raw, str) and since_raw.strip():
            with contextlib.suppress(ValueError):
                since_dt = datetime.fromisoformat(since_raw.strip().replace("Z", "+00:00"))
                if (now_dt - since_dt).total_seconds() > STALE_HOLDER_SECONDS and not _session_recently_active(
                    str(entry.get("id") or ""), now_ts
                ):
                    body = _event(body, f"released by {_who(entry)}: stale holder (>24h inactive)")
                    continue
        kept.append(entry)
    meta["taken"] = kept
    return body


def ticket_take(
    ticket: str, workflow: str, project: str | None, title: str | None, cwd: str | None, chat_id: str | None,
) -> dict[str, Any] | str:
    root = home()
    if not root.is_dir():
        return SKIPPED
    ticket = _ticket_id(ticket)
    if project:
        _load_project(root, project)
    path = _ticket_path(root, ticket)
    path.parent.mkdir(parents=True, exist_ok=True)
    chat = _chat(chat_id)
    pair_raw = os.environ.get(PAIR_VARIABLE, "")
    my_pair = int(pair_raw) if pair_raw.isdigit() else None
    actual_cwd = cwd or os.getcwd()
    _reconcile_scheme_locks(root, path, ticket)
    with _locked(path):
        meta, body = _load_ticket(path, ticket)
        body = _prune_removed_worktrees(meta, body)
        mine = next((entry for entry in meta["taken"] if entry.get("id") == chat["id"]), None)
        if mine is None:
            mine = {**chat, "since": _now()}
            meta["taken"].append(mine)
        changed = mine.get("workflow") != workflow
        mine.update({
            "workflow": workflow,
            "cwd": actual_cwd,
            **({"cwd_existed": True} if Path(actual_cwd).is_dir() else {}),
            **({"title": title} if title else {}),
            **({"pair": my_pair} if my_pair is not None else {}),
        })
        # A worktree that Claude Code made for the chat is remembered after the
        # release too, so that it can be removed once the ticket is closed.
        copies = meta.setdefault("copies", [])
        if "/.claude/worktrees/" in f"{mine['cwd']}/" and all(copy.get("cwd") != mine["cwd"] for copy in copies):
            copies.append({"cwd": mine["cwd"], "chat": chat["id"]})
        if project and project not in meta["projects"]:
            meta["projects"].append(project)
        if changed:
            body = _event(body, f"taken for {workflow} by {_who(mine)}")
        _save_ticket(path, meta, body)
    others = []
    paired_with = []
    for entry in meta["taken"]:
        if entry.get("id") == chat["id"]:
            continue
        public = {key: entry.get(key) for key in ("title", "host", "workflow", "since", "id")}
        if my_pair is not None and entry.get("pair") == my_pair:
            paired_with.append(public)
        else:
            others.append(public)
    return {
        "ticket": ticket,
        "file": str(path),
        "taken_by_this_chat": True,
        "also_taken_by": others,
        **({"paired_with": paired_with} if paired_with else {}),
    }


def ticket_release(ticket: str, result: str | None, pull_request: str | None, chat_id: str | None) -> dict[str, Any] | str:
    root = home()
    if not root.is_dir():
        return SKIPPED
    ticket = _ticket_id(ticket)
    path = _ticket_path(root, ticket)
    if not path.is_file():
        return {"ticket": ticket, "released": False}
    chat = _chat(chat_id)
    reconciled = _reconcile_scheme_locks(
        root, path, ticket, stop_parent=chat["id"] if chat_id is None else None,
        reason=f"parent chat released {ticket}" + (f": {result}" if result else ""),
    )
    with _locked(path):
        meta, body = _load_ticket(path, ticket)
        before_count = len(meta["taken"])
        body = _prune_removed_worktrees(meta, body)
        pruned = len(meta["taken"]) < before_count
        mine = [e for e in meta["taken"] if e.get("id") == chat["id"]
                or (chat_id is None and (_scheme_run_data(root, str(e.get("id") or "")) or {}).get("parent_chat") == chat["id"])]
        mine_ids = {entry.get("id") for entry in mine}
        meta["taken"] = [entry for entry in meta["taken"] if entry.get("id") not in mine_ids]
        if pull_request:
            meta["links"]["pr"] = pull_request
        if mine or result:
            who = _who(mine[0]) if mine else f"chat {chat['id']} ({chat['host']})"
            body = _event(body, f"released by {who}" + (f": {result}" if result else ""))
        _save_ticket(path, meta, body)
    return {"ticket": ticket, "released": bool(mine) or reconciled or pruned, "file": str(path)}


def ticket_note(ticket: str, text: str) -> dict[str, Any] | str:
    root = home()
    if not root.is_dir():
        return SKIPPED
    ticket = _ticket_id(ticket)
    if not text.strip():
        raise ProjectsError("the note is empty")
    path = _ticket_path(root, ticket)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _locked(path):
        meta, body = _load_ticket(path, ticket)
        _save_ticket(path, meta, _event(body, text))
    return {"ticket": ticket, "file": str(path)}


def _is_hidden_pair_report(item: dict[str, Any], my_pair: int, my_event: int | None) -> bool:
    return item.get("pair") == my_pair and (my_event is None or item.get("event") != my_event)


def ticket_show(ticket: str) -> str:
    ticket = _ticket_id(ticket)
    path = _ticket_path(_require_home(), ticket)
    if not path.is_file():
        return _dump({"ticket": ticket, "file": None, "history": "none"})
    pair_raw = os.environ.get(PAIR_VARIABLE, "")
    if not pair_raw.isdigit():
        return f"file: {path}\n{path.read_text(encoding='utf-8')}"
    # Hide the partner's report of the same active pair so a slower blind reviewer cannot read it.
    my_pair = int(pair_raw)
    event_raw = os.environ.get(EVENT_VARIABLE, "")
    my_event = int(event_raw) if event_raw.isdigit() else None
    meta, body = _load_ticket(path, ticket)
    hidden_paths = {
        str(item.get("path"))
        for item in meta.get("reports") or []
        if _is_hidden_pair_report(item, my_pair, my_event)
    }
    if not hidden_paths:
        return f"file: {path}\n{path.read_text(encoding='utf-8')}"
    filtered_meta = {
        **meta,
        "reports": [item for item in meta.get("reports") or [] if str(item.get("path")) not in hidden_paths],
    }
    filtered_lines = [line for line in body.splitlines() if not any(hp in line for hp in hidden_paths)]
    return f"file: {path}\n---\n{_dump(filtered_meta)}---\n\n" + "\n".join(filtered_lines) + "\n"


def ticket_wait(ticket: str) -> str:
    """Last while a chat holds the ticket, and then until its line has had time to reach
    the project chat. A chat runs this in the background, right after it started a chat
    for a step, only to show the step among its background tasks: the result still
    arrives as a message, and the chat then stops this command."""
    ticket = _ticket_id(ticket)
    path = _ticket_path(_require_home(), ticket)

    def held() -> bool:
        return bool(_load_ticket(path, ticket)[0]["taken"])

    # The new chat reads its skills before it records the ticket.
    deadline = time.monotonic() + TAKE_SECONDS
    while not held():
        if time.monotonic() > deadline:
            return f"{ticket}: no chat has recorded it within {int(TAKE_SECONDS // 60)} minutes."
        time.sleep(WAIT_SECONDS)
    while held():
        time.sleep(WAIT_SECONDS)
    time.sleep(GRACE_SECONDS)
    return (f"{ticket}: no chat holds it now. If no line about it has reached this chat, "
            f"`agent-projects ticket show {ticket}` shows its last report.")


def report_add(project: str, ticket: str, kind: str, source: str | None, pr: int | None = None) -> dict[str, Any]:
    """File a report. One about a pull request has its number in the name, so that the reports on
    several pull requests of one ticket are told apart."""
    root = _require_home()
    _load_project(root, project)
    ticket = _ticket_id(ticket)
    if not REPORT_KIND.fullmatch(kind):
        raise ProjectsError(f"report kind must be a lowercase word: {kind!r}")
    text = Path(source).expanduser().read_text(encoding="utf-8") if source else sys.stdin.read()
    if not text.strip():
        raise ProjectsError("the report is empty")
    reports = _project_dir(root, project) / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    path = _ticket_path(root, ticket)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _locked(path):
        stem = f"{_now()[:10]}-{ticket}-{f'pr{pr}-' if pr else ''}{kind}"
        target = reports / f"{stem}.md"
        number = 2
        while target.exists():
            target = reports / f"{stem}-{number}.md"
            number += 1
        _atomic_write(target, text if text.endswith("\n") else f"{text}\n")
        meta, body = _load_ticket(path, ticket)
        event = os.environ.get(EVENT_VARIABLE, "")
        pair_env = os.environ.get(PAIR_VARIABLE, "")
        # Two runs on one ticket at once, such as the two reviews of a pair, each find their own.
        mine = {
            **({"event": int(event)} if event.isdigit() else {}),
            **({"pair": int(pair_env)} if pair_env.isdigit() else {}),
        }
        meta["reports"].append({"path": str(target), "kind": kind, "project": project, "at": _now(),
                                **({"pr": pr} if pr else {}), **mine})
        if project not in meta["projects"]:
            meta["projects"].append(project)
        _save_ticket(path, meta, _event(body, f"{kind} report: {target}"))
    # After the ticket is free again: the news has a lock of its own.
    news_add(root, project, {"kind": "ready", "ticket": ticket, "report": str(target), **mine})
    return {"ticket": ticket, "project": project, "report": str(target)}


def news_add(root: Path, project: str, item: dict[str, Any]) -> None:
    """Keep a piece of news for the project's chat, which reads it with `agent-projects news`."""
    path = _project_dir(root, project) / "news.yaml"
    with _locked(path):
        items = (_load_mapping(path).get("items") or []) if path.is_file() else []
        _atomic_write(path, _dump({"items": [*items, {**item, "at": _now()}][-NEWS_KEPT:]}))


def news_waiting(root: Path, project: str) -> bool:
    """Whether the project has news that its chat has not read yet."""
    path = _project_dir(root, project) / "news.yaml"
    return path.is_file() and bool(_load_mapping(path).get("items"))


def news_take(root: Path, project: str) -> list[dict[str, Any]]:
    """The news that the project's chat has not read yet. Taking it empties the list."""
    path = _project_dir(root, project) / "news.yaml"
    with _locked(path):
        if not path.is_file():
            return []
        items = _load_mapping(path).get("items") or []
        _atomic_write(path, _dump({"items": []}))
    return items


def ticket_links(root: Path) -> dict[str, str]:
    """Where the tickets of each team open in the tracker, by the team's key. Learned from
    the addresses that the watching script has seen, so it is empty before the first one."""
    try:
        seen = (root / "watch.yaml").read_text(encoding="utf-8")
    except OSError:
        return {}
    return {key.upper(): base for base, key in re.findall(r"(https://[\w./-]+/issue/)([A-Za-z][A-Za-z0-9]*)-[0-9]+", seen)}


def linked(text: str, links: dict[str, str]) -> str:
    """The text with each ticket number as a link to the ticket. Code, addresses, and
    numbers that are links already stay as they are."""
    if not links:
        return text
    keys = "|".join(re.escape(key) for key in sorted(links, key=len, reverse=True))
    skipped = r"```.*?```|`[^`\n]*`|\[[^\]\n]*\]\([^)\n]*\)|https?://\S+"
    return re.sub(rf"({skipped})|(?<![\w/-])({keys})-([0-9]+)(?![\w-])",
                  lambda found: found.group(1) or f"[{found.group(2)}-{found.group(3)}]"
                                                  f"({links[found.group(2)]}{found.group(2)}-{found.group(3)})",
                  text, flags=re.DOTALL)


def report_copy(source: str, cwd: str | None) -> dict[str, Any]:
    """Copy a filed report into the calling chat's working directory: the application
    shows the developer only files that lie there, and reports lie outside it. Git is
    told to leave the copies out of the repository's changes. In the copy, ticket
    numbers are links, and so are the screenshots and videos that the report names and
    the project's folder holds; the filed report stays as it was written."""
    root = _require_home().resolve()
    path = Path(source).expanduser().resolve()
    if root not in path.parents or not path.is_file():
        raise ProjectsError(f"{source} is not a file in {root}")
    pair_raw = os.environ.get(PAIR_VARIABLE, "")
    if pair_raw.isdigit():
        my_pair = int(pair_raw)
        event_raw = os.environ.get(EVENT_VARIABLE, "")
        my_event = int(event_raw) if event_raw.isdigit() else None
        tickets_dir = root / "tickets"
        if tickets_dir.is_dir():
            for ticket_file in tickets_dir.glob("*.md"):
                try:
                    t_meta, _ = _load_ticket(ticket_file, ticket_file.stem)
                except (ProjectsError, OSError):
                    continue
                for item in t_meta.get("reports") or []:
                    if str(item.get("path") or "") and Path(str(item["path"])).resolve() == path:
                        if _is_hidden_pair_report(item, my_pair, my_event):
                            raise ProjectsError(
                                "cannot copy the active paired review partner's report while running in a blind pair"
                            )
    folder = Path(cwd or os.getcwd()).resolve() / COPIES
    folder.mkdir(exist_ok=True)
    copy = folder / path.name
    shutil.copyfile(path, copy)
    files: list[str] = []
    if path.suffix == ".md":
        # In the copy the developer reads, a ticket number opens the ticket, and a
        # screenshot that the report names opens too: it is copied next to the report.
        with contextlib.suppress(OSError, UnicodeDecodeError):
            text = linked(path.read_text(encoding="utf-8"), ticket_links(root))
            project = next((parent for parent in path.parents if parent.parent == root and parent.name.startswith("project-")), None)

            spent = [0]
            previews: list[str] = []

            def brought(name: str, source: Path | None = None) -> Path | None:
                """Copy a file the report names next to the copy: the file a link points to when it
                lies in the project's folder, else the newest file of that name there."""
                if project is None:
                    return None
                if source is None:
                    # The newest file of that name in the project's folder, wherever the step put it.
                    kept = sorted((item for item in project.rglob(name) if item.is_file()),
                                  key=lambda item: item.stat().st_mtime)
                    source = kept[-1] if kept else None
                if source is None:
                    return None
                target = folder / path.stem / name
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(source, target)
                files.append(f"{COPIES}/{path.stem}/{name}")
                return target

            def shown(found: re.Match[str]) -> str:
                if found.group(1):
                    return found.group(0)
                if found.group(4) is not None:
                    # A link the step wrote itself, often to the file in the project's folder,
                    # which the application cannot open: it is outside the chat's folder.
                    # Any file there, a log or a probe's output as well as a picture.
                    label, where = found.group(3), found.group(4).strip()
                    if re.match(r"[a-z]+:", where) or where.startswith("#"):
                        return found.group(0)
                    source = Path(where.split("#")[0]).expanduser()
                    if not source.is_absolute():
                        source = path.parent / source
                    source = source.resolve()
                    inside = project is not None and project in source.parents and source.is_file()
                    if not inside and not MEDIA.search(source.name):
                        return found.group(0)
                    target = brought(source.name, source if inside else None)
                else:
                    label = found.group(5)
                    target = brought(label)
                if target is None:
                    return found.group(0)
                link = f"[{label}]({target})"
                if not IMAGE.search(target.name):
                    return link     # a video or a text file stays a link the developer opens
                # A picture is drawn small, and a click on it opens the whole picture.
                small = preview(target)
                if small is None or spent[0] + len(small) > PREVIEW_BUDGET:
                    return link
                spent[0] += len(small)
                # The link stays in the sentence; the preview goes under the paragraph, by the marker.
                previews.append(f"[![{label}]({small})]({target})")
                return f"{link}\x00{len(previews) - 1}\x00"

            text = re.sub(r"(```.*?```|https?://\S+)"
                          r"|(!?)\[([^\]\n]*)\]\(([^)\n]*)\)"
                          r"|`?(?<![\w/.-])([\w][\w.-]*\.(?:png|jpe?g|gif|webp|webm|mp4))`?", shown, text, flags=re.DOTALL)
            copy.write_text(under(text, previews), encoding="utf-8")

    def git(*arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(folder), *arguments], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, timeout=30)

    # 1 means a repository that does not ignore the copy yet. The local exclude file does
    # it without changing a tracked file, and worktrees of one repository share it.
    if git("check-ignore", "-q", str(copy)).returncode == 1:
        exclude = (folder / git("rev-parse", "--git-common-dir").stdout.strip() / "info" / "exclude").resolve()
        exclude.parent.mkdir(exist_ok=True)
        with exclude.open("a", encoding="utf-8") as handle:
            handle.write(f"{COPIES}/\n")
    return {"copy": str(copy), **({"files": list(dict.fromkeys(files))} if files else {})}


def status(project: str | None) -> dict[str, Any]:
    root = _require_home()
    if project:
        _load_project(root, project)
    now = datetime.now(timezone.utc)
    tickets = []
    for path in sorted((root / "tickets").glob("*.md")):
        _reconcile_scheme_locks(root, path, path.stem)
        meta, body = _load_ticket(path, path.stem)
        if project and project not in meta["projects"]:
            continue
        taken = []
        for entry in meta["taken"]:
            if entry.get("cwd_existed") and "/.claude/worktrees/" in f"{entry.get('cwd', '')}/" and not Path(str(entry["cwd"])).is_dir():
                continue
            # A chat that died never releases its record, so the age tells a stale one apart.
            try:
                since = datetime.strptime(entry["since"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                hours: float | None = round((now - since).total_seconds() / 3600, 1)
            except (KeyError, TypeError, ValueError):
                hours = None
            taken.append({
                **{key: entry.get(key) for key in ("title", "host", "workflow", "since", "id")},
                "hours": hours,
            })
        events = [line[2:] for line in body.splitlines() if line.startswith("- ")]
        tickets.append({
            "ticket": meta.get("ticket", path.stem),
            "projects": meta["projects"],
            "taken": taken,
            "pr": meta["links"].get("pr"),
            "last_report": meta["reports"][-1]["path"] if meta["reports"] else None,
            "last_event": events[-1] if events else None,
            "file": str(path),
        })
    import project_watch

    waiting = project_watch.events(project, False)
    order = project_watch.vendor_order(project)
    return {"home": str(root), **({"project": project} if project else {"projects": _project_names(root)}),
            **({"vendor_order": order} if order else {}),
            "tickets": tickets, "trigger_events": waiting["events"], "queue": waiting["queue"],
            "watching": waiting["watching"]}


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-projects",
        description="Projects, ticket records, and reports shared by every agent chat on this machine.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="create the folder; safe to repeat")

    project = commands.add_parser("project", help="create, show, or list projects").add_subparsers(
        dest="action", required=True)
    create = project.add_parser("create", help="create a project")
    create.add_argument("name")
    create.add_argument("--repository", required=True, help="folder of the repository the project works in")
    create.add_argument("--tracker", choices=TRACKERS, default="files")
    create.add_argument("--scope", action="append", default=[], metavar="KEY=VALUE",
                        help="what the project covers: linear_project=<name> for a Linear project, "
                             "assignee=current_user for every ticket assigned to you; repeatable")
    create.add_argument("--ticket", action="append", default=[], help="a ticket the project covers; repeatable")
    create.add_argument("--no-section", action="store_true",
                        help="do not collect the project's chats in a sidebar section")
    project.add_parser("show", help="print a project").add_argument("name")
    project.add_parser("list", help="print project names, and as this_chat the one this chat manages")
    section = project.add_parser("section", help="turn the project's sidebar section on or off")
    section.add_argument("name")
    section.add_argument("state", choices=("on", "off"))
    chat = project.add_parser("chat", help="record the calling chat as the chat that manages the project")
    chat.add_argument("name")
    chat.add_argument("--title")
    chat.add_argument("--chat", help="chat id, when the session variable is not set")

    ticket = commands.add_parser("ticket", help="record who works on a ticket and its history").add_subparsers(
        dest="action", required=True)
    take = ticket.add_parser("take", help="record that the calling chat works on a ticket")
    take.add_argument("ticket")
    take.add_argument("--workflow", choices=WORKFLOWS, required=True)
    take.add_argument("--project")
    take.add_argument("--title", help="the chat's title, so that a person can find the chat")
    take.add_argument("--cwd")
    take.add_argument("--chat", help="chat id, when the session variable is not set")
    release = ticket.add_parser("release", help="record that the calling chat stopped working on a ticket")
    release.add_argument("ticket")
    release.add_argument("--result", help="one line: what came out of the work")
    release.add_argument("--pr", help="pull request URL")
    release.add_argument("--chat", help="release the record of another chat, for example a dead one")
    note = ticket.add_parser("note", help="add a line to the ticket's history, for example a decision")
    note.add_argument("ticket")
    note.add_argument("text", nargs="+")
    ticket.add_parser("show", help="print a ticket's record and history").add_argument("ticket")
    ticket.add_parser("wait", help="last while a chat holds the ticket; a chat runs this in the background "
                                   "to show a step it started").add_argument("ticket")

    report = commands.add_parser("report", help="file a report into a project").add_subparsers(
        dest="action", required=True)
    copy = report.add_parser("copy", help="copy a filed report into the working directory, where the application "
                                          "can open it")
    copy.add_argument("path")
    copy.add_argument("--cwd", help="the chat's working directory, when it is not the current one")
    add = report.add_parser("add", help="save a report; reads standard input without --file")
    add.add_argument("--project", required=True)
    add.add_argument("--ticket", required=True)
    add.add_argument("--kind", required=True, help="review, brainstorm, develop, draft, or another word")
    add.add_argument("--file")
    add.add_argument("--pr", type=int, help="the number of the pull request the report is about")

    commands.add_parser("status", help="print every ticket with who holds it and its last event").add_argument(
        "--project")

    gh_read = commands.add_parser(
        "gh-read", help="strictly read-only GitHub PR comments, review threads, and check runs (safe in no_writes)"
    ).add_subparsers(dest="action", required=True)
    for sub_name, sub_help in (
        ("pr-comments", "read inline review comments, reviews, and issue comments of a PR"),
        ("review-threads", "read GraphQL reviewThreads with isResolved status for a PR"),
        ("check-runs", "read commit check-runs and failure annotations for a PR or commit SHA"),
    ):
        sub = gh_read.add_parser(sub_name, help=sub_help)
        sub.add_argument("target", help="PR number (or commit SHA for check-runs)")
        sub.add_argument("--repo", help="owner/repo; inferred from git origin in --cwd when omitted")
        sub.add_argument("--cwd", help="git worktree to infer owner/repo from")

    validation = commands.add_parser(
        "validation", help="record or inspect deterministic clean-HEAD test validation receipts"
    ).add_subparsers(dest="action", required=True)
    val_record = validation.add_parser("record", help="record a passed test command on a clean HEAD commit")
    val_record.add_argument("--command", dest="check_command", required=True, help="exact command that passed")
    val_record.add_argument("--summary", default="passed", help="short result summary")
    val_record.add_argument("--cwd", help="worktree where the check passed on a clean git tree")
    val_record.add_argument("--ticket", help="optional ticket id")
    val_check = validation.add_parser("show", help="show recorded clean-HEAD validations for a commit SHA or HEAD")
    val_check.add_argument("--sha", help="commit SHA; defaults to HEAD in --cwd")
    val_check.add_argument("--cwd", help="worktree to resolve HEAD and git common dir")

    mcheck = commands.add_parser(
        "model-check", help="check whether the current interactive chat model fits a skill and recommend a peer if not"
    )
    mcheck.add_argument("skill", help="skill name, e.g. develop-task, review-task, brainstorm-task, project-master")
    mcheck.add_argument("--depth", help="optional workflow depth, e.g. architectural")
    mcheck.add_argument("--policy-mode", help="optional develop-task model policy mode, e.g. main_ceiling")
    mcheck.add_argument("--model", help="override detected model id (mainly for testing)")
    mcheck.add_argument("--vendor", help="override vendor hint (claude|gemini|codex)")

    import project_stands
    import project_watch

    project_watch.add_commands(commands, project)
    project_stands.add_commands(commands)
    return parser


REPO_SLUG = re.compile(r"github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?$")
REVIEW_THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      number
      headRefOid
      reviewDecision
      reviewThreads(first: 100, after: $after) {
        totalCount
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          isResolved
          isOutdated
          path
          line
          comments(first: 20) {
            nodes { author { login } body createdAt url }
          }
        }
      }
    }
  }
}
"""


def _infer_github_repo(repo: str | None, cwd: str | None) -> tuple[str, str]:
    if repo:
        owner, sep, name = repo.strip().partition("/")
        if sep and re.fullmatch(r"[\w.-]+", owner) and re.fullmatch(r"[\w.-]+", name):
            return owner, name
        raise ProjectsError(f"--repo must be owner/name, got {repo!r}")
    remote = subprocess.run(
        ["git", "-C", cwd or os.getcwd(), "remote", "get-url", "origin"],
        capture_output=True, text=True,
    )
    match = REPO_SLUG.search(remote.stdout.strip()) if remote.returncode == 0 else None
    if not match:
        raise ProjectsError("cannot infer GitHub owner/repo from git remote origin; pass --repo owner/name")
    return match.group(1), match.group(2)


def _gh_api_get(endpoint: str) -> Any:
    try:
        done = subprocess.run(
            ["gh", "api", "--method", "GET", endpoint],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProjectsError(f"gh api GET {endpoint} timed out after 60s") from exc
    if done.returncode != 0:
        raise ProjectsError(f"gh api GET {endpoint} failed: {(done.stderr or done.stdout).strip()}")
    try:
        return json.loads(done.stdout) if done.stdout.strip() else []
    except json.JSONDecodeError as exc:
        raise ProjectsError(f"gh api GET {endpoint} returned invalid JSON: {exc}") from exc


def gh_read_run(action: str, target: str, repo: str | None, cwd: str | None) -> dict[str, Any]:
    owner, name = _infer_github_repo(repo, cwd)
    if action in ("pr-comments", "review-threads"):
        if not target.isdigit():
            raise ProjectsError(f"{action} requires a numeric PR number, got {target!r}")
        pr_num = int(target)
        if action == "pr-comments":
            return {
                "repo": f"{owner}/{name}",
                "pr": pr_num,
                "reviews": _gh_api_get(f"repos/{owner}/{name}/pulls/{pr_num}/reviews?per_page=100"),
                "inline_comments": _gh_api_get(f"repos/{owner}/{name}/pulls/{pr_num}/comments?per_page=100"),
                "issue_comments": _gh_api_get(f"repos/{owner}/{name}/issues/{pr_num}/comments?per_page=100"),
            }
        all_nodes: list[dict[str, Any]] = []
        cursor: str | None = None
        pr_data: dict[str, Any] | None = None
        for _ in range(10):
            cmd = [
                "gh", "api", "graphql",
                "-F", f"owner={owner}", "-F", f"name={name}", "-F", f"number={pr_num}",
                "-f", f"query={REVIEW_THREADS_QUERY}",
            ]
            if cursor:
                cmd += ["-f", f"after={cursor}"]
            try:
                done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
            except subprocess.TimeoutExpired as exc:
                raise ProjectsError("gh api graphql timed out after 60s") from exc
            if done.returncode != 0:
                raise ProjectsError(f"gh api graphql failed: {(done.stderr or done.stdout).strip()}")
            try:
                payload = json.loads(done.stdout)
            except json.JSONDecodeError as exc:
                raise ProjectsError(f"gh api graphql returned invalid JSON: {exc}") from exc
            raw_pr = ((payload.get("data") or {}).get("repository") or {}).get("pullRequest")
            if not isinstance(raw_pr, dict):
                raise ProjectsError(f"pull request #{pr_num} not found in {owner}/{name}")
            pr_data = raw_pr
            threads_block = raw_pr.get("reviewThreads") or {}
            nodes = threads_block.get("nodes") or []
            if isinstance(nodes, list):
                all_nodes.extend(nodes)
            page_info = threads_block.get("pageInfo") if isinstance(threads_block, dict) else None
            if isinstance(page_info, dict) and page_info.get("hasNextPage") and page_info.get("endCursor"):
                cursor = str(page_info["endCursor"])
            else:
                break
        assert pr_data is not None
        merged_pr = {
            **pr_data,
            "reviewThreads": {**(pr_data.get("reviewThreads") or {}), "nodes": all_nodes},
        }
        return {"repo": f"{owner}/{name}", "pr": pr_num, "pull_request": merged_pr}
    ref = target.strip()
    if ref.isdigit():
        pr_obj = _gh_api_get(f"repos/{owner}/{name}/pulls/{int(ref)}")
        ref = str((pr_obj.get("head") or {}).get("sha") or ref)
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", ref):
        raise ProjectsError(f"check-runs target must be a PR number or commit SHA, got {target!r}")
    runs_resp = _gh_api_get(f"repos/{owner}/{name}/commits/{ref}/check-runs?per_page=100")
    check_runs = runs_resp.get("check_runs") if isinstance(runs_resp, dict) else []
    summarized = []
    for item in check_runs or []:
        entry = {
            key: item.get(key)
            for key in ("id", "name", "status", "conclusion", "html_url", "details_url")
        }
        if item.get("conclusion") not in (None, "success", "skipped", "neutral") and item.get("id"):
            with contextlib.suppress(ProjectsError):
                entry["annotations"] = _gh_api_get(
                    f"repos/{owner}/{name}/check-runs/{item['id']}/annotations?per_page=50"
                )
        summarized.append(entry)
    return {"repo": f"{owner}/{name}", "sha": ref, "check_runs": summarized}


def _validation_paths(sha: str, cwd: str | None) -> list[Path]:
    paths: list[Path] = []
    root = home()
    if root.is_dir():
        paths.append(root / "validations" / f"validation-{sha}.json")
    common = subprocess.run(
        ["git", "-C", cwd or os.getcwd(), "rev-parse", "--git-common-dir"],
        capture_output=True, text=True,
    )
    if common.returncode == 0 and common.stdout.strip():
        common_dir = (Path(cwd or os.getcwd()).resolve() / common.stdout.strip()).resolve()
        candidate = common_dir / "agent-validations" / f"validation-{sha}.json"
        if candidate not in paths:
            paths.append(candidate)
    return paths


def validation_record(check_command: str, summary_text: str, cwd: str | None, ticket: str | None) -> dict[str, Any]:
    work = Path(cwd or os.getcwd()).resolve()
    dirty = subprocess.run(["git", "-C", str(work), "status", "--porcelain"], capture_output=True, text=True)
    if dirty.returncode != 0:
        raise ProjectsError(f"{work} is not a git worktree")
    if dirty.stdout.strip():
        raise ProjectsError(
            "validation record requires a clean git working tree (commit first so the receipt matches exact HEAD)"
        )
    head = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], capture_output=True, text=True)
    if head.returncode != 0 or not head.stdout.strip():
        raise ProjectsError("cannot resolve git HEAD")
    sha = head.stdout.strip()
    targets = _validation_paths(sha, str(work))
    if not targets:
        raise ProjectsError("cannot determine storage directory for validation receipt")
    targets[0].parent.mkdir(parents=True, exist_ok=True)
    with _locked(targets[0]):
        existing: dict[str, Any] = {"head_sha": sha, "checks": []}
        for path in targets:
            if path.is_file():
                with contextlib.suppress(OSError, ValueError):
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict) and isinstance(loaded.get("checks"), list):
                        existing = loaded
                        break
        entry = {
            "command": check_command.strip(),
            "summary": summary_text.strip(),
            "recorded_at": _now(),
            "worktree": str(work),
            **({"ticket": _ticket_id(ticket)} if ticket else {}),
            "chat": _chat(),
        }
        existing["head_sha"] = sha
        existing["checks"].append(entry)
        serialized = json.dumps(existing, indent=2, ensure_ascii=False) + "\n"
        written: list[str] = []
        for path in targets:
            path.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(path, serialized)
            written.append(str(path))
    return {"head_sha": sha, "recorded": entry, "files": written}


def validation_show(sha: str | None, cwd: str | None) -> dict[str, Any]:
    work = Path(cwd or os.getcwd()).resolve()
    resolved = (sha or "").strip()
    if not resolved:
        head = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], capture_output=True, text=True)
        if head.returncode != 0 or not head.stdout.strip():
            raise ProjectsError("cannot resolve git HEAD; pass --sha")
        resolved = head.stdout.strip()
    elif not re.fullmatch(r"[0-9a-fA-F]{40}", resolved):
        full = subprocess.run(
            ["git", "-C", str(work), "rev-parse", "--verify", f"{resolved}^{{commit}}"],
            capture_output=True, text=True,
        )
        if full.returncode != 0 or not re.fullmatch(r"[0-9a-fA-F]{40}", full.stdout.strip()):
            raise ProjectsError(f"cannot resolve commit {resolved!r}")
        resolved = full.stdout.strip()
    resolved = resolved.lower()
    for path in _validation_paths(resolved, str(work)):
        if path.is_file():
            with contextlib.suppress(OSError, ValueError):
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return {"found": True, "file": str(path), **loaded}
    return {"found": False, "head_sha": resolved, "checks": []}


def run(args: argparse.Namespace) -> dict[str, Any] | str:
    if args.command in ("watch", "trigger", "board", "news", "compact-hint", "pause", "resume") or (args.command == "project" and args.action in ("triggers", "stop", "start", "remove")):
        import project_watch

        return project_watch.run(args)
    if args.command == "model-check":
        import vendor_routing

        return vendor_routing.check_main_model_for_skill(
            args.skill,
            model=args.model,
            vendor=args.vendor,
            depth=args.depth,
            policy_mode=args.policy_mode,
        )
    if args.command == "stand":
        import project_stands

        return project_stands.run(args)
    if args.command == "gh-read":
        return gh_read_run(args.action, args.target, args.repo, args.cwd)
    if args.command == "validation":
        if args.action == "record":
            return validation_record(args.check_command, args.summary, args.cwd, args.ticket)
        return validation_show(args.sha, args.cwd)
    if args.command == "init":
        return init()
    if args.command == "status":
        return status(args.project)
    if args.command == "project":
        if args.action == "create":
            return project_create(args.name, args.repository, args.tracker, args.scope, args.ticket,
                                  section=not args.no_section)
        if args.action == "section":
            return project_section(args.name, args.state == "on")
        if args.action == "show":
            return project_show(args.name)
        if args.action == "chat":
            return project_chat(args.name, args.title, args.chat)
        root = _require_home()
        this = _this_chat_project(root)
        return {"projects": _project_names(root), **({"this_chat": this} if this else {})}
    if args.command == "ticket":
        if args.action == "take":
            return ticket_take(args.ticket, args.workflow, args.project, args.title, args.cwd, args.chat)
        if args.action == "release":
            return ticket_release(args.ticket, args.result, args.pr, args.chat)
        if args.action == "note":
            return ticket_note(args.ticket, " ".join(args.text))
        if args.action == "wait":
            return ticket_wait(args.ticket)
        return ticket_show(args.ticket)
    if args.action == "copy":
        return report_copy(args.path, args.cwd)
    return report_add(args.project, args.ticket, args.kind, args.file, args.pr)


def main(argv: list[str] | None = None) -> int:
    args = _argument_parser().parse_args(argv)
    try:
        output = run(args)
    except (ProjectsError, OSError) as error:
        print(f"agent-projects: {error}", file=sys.stderr)
        return 2
    exit_code = 0
    if isinstance(output, tuple) and len(output) == 3 and output[0] == "__exit__":
        _, exit_code, output = output
    print((output if isinstance(output, str) else _dump(output)).rstrip("\n"))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
