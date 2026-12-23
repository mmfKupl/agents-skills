"""The chat a headless run keeps for its chat steps: which chat gets the next packet, and what a fresh one is told of the
chat before it.

A chat goes on with its next step while it has room for one. A chat whose context is full is set aside, and a fresh one
takes its place and is told where to find what the full one did, wrote and left running.
"""

from __future__ import annotations

import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

import run_chat
import steps_common as common
import workflow_context as wctx

CHAT_DIR = "chat"
RUN_ENV = "AGENT_SCHEME_RUN"
# A chat whose context was full, moved out of the way of the one that took its place.
FULL_DIR = "chat-full"
# In run.yaml: what the chat was last asked for.
ASKED = "chat_asked"
# In run.yaml: the folder of each chat set aside, in order, with what it was last asked for.
ASIDE = "chats_aside"
FULL = "context_exhausted"
# The run's own records, which say nothing of what a chat wrote.
RECORDS = ("run.yaml", "steps")
FILES_TOLD = 60


def turn(run: Any, asked: str, text: str, *, access: str, timeout: float) -> dict[str, Any]:
    """One turn of the run's chat, or of a fresh one in its place. `asked` names what the packet asks for."""
    chat_dir = run.dir / CHAT_DIR
    again = asked == run.data.get(ASKED)
    goes_on = _goes_on(run, again)
    if not (goes_on and again):
        text += _handover(run, asked, not goes_on)
    run.update(**{ASKED: asked})
    prompt = Path(tempfile.mkstemp(prefix="scheme-chat-", suffix=".md", dir=run.dir)[1])
    prompt.write_text(text, encoding="utf-8")
    env = {RUN_ENV: str(run.dir)}
    try:
        if goes_on:
            _code, output = run_chat.resume(run_dir=str(chat_dir), prompt_file=str(prompt), timeout_minutes=timeout, extra_env=env)
        else:
            vendor = run.vendor()
            model, effort = common.model_for(vendor, "T2" if run.size == "small" else "T3", "high", run.data.get("ceiling"))
            if run.data.get("lower_models"):
                model = common.lower_model(model) or model
            _code, output = run_chat.start(
                workspace=run.workspace, model=model, effort=effort, prompt_file=str(prompt), vendor=vendor,
                run_dir=str(chat_dir), name=f"{run.scheme.skill}-chat", access=access,
                timeout_minutes=timeout, profile=common.SIZE_PROFILES.get(run.size, "standard"),
                ignore_reserve=True, extra_env={**common.project_env(), **env})
    finally:
        prompt.unlink(missing_ok=True)
    return yaml.safe_load(output) or {}


def _goes_on(run: Any, again: bool) -> bool:
    """Whether the run's chat gets the packet. One that cannot take it is set aside: it has no session, its context is
    full, or it is asked for something new with too little room left. What it is asked for again it knows best itself."""
    chat_dir = run.dir / CHAT_DIR
    file = chat_dir / "chat.yaml"
    if not file.is_file():
        return False
    record = wctx.load_yaml_mapping(file)
    if record.get("status") == FULL or (record.get("session") and not again and run_chat.crowded(record)):
        aside = common.unique_path(run.dir, FULL_DIR, "")
        chat_dir.rename(aside)
        run.update(**{ASIDE: {**(run.data.get(ASIDE) or {}), aside.name: run.data.get(ASKED)}})
        return False
    if not record.get("session"):
        chat_dir.rename(common.unique_path(run.dir, f"{CHAT_DIR}-stopped", ""))
        return False
    return True


def _handover(run: Any, asked: str, fresh: bool) -> str:
    """What the chat that gets the packet is told of the chats set aside: of each that worked on what is asked now, and, when
    there was none, a fresh one of the chat before it. A chat that goes on without a reason to hear of one is told nothing."""
    aside: dict[str, str] = run.data.get(ASIDE) or {}
    own = [name for name, worked_on in aside.items() if worked_on == asked]
    told = own or (list(aside)[-1:] if fresh else [])
    if not told:
        return ""
    lines = ["", "## The chat before you", "",
             (f"{'A chat' if len(told) == 1 else f'{len(told)} chats'} of this run worked on this step before you and had no room left: "
              "you finish the step." if own else "The chat that did an earlier step of this run has no room left, so you do this one.")
             + " Look at what is there before you do any of it again, also outside the run folder: a comment, a changed status or a "
             "new ticket may be there already.", ""]
    began = []
    for name in told:
        last = (wctx.load_yaml_mapping(run.dir / name / "chat.yaml").get("turns") or [{}])[-1]
        began.append(str(last.get("started") or ""))
        handoff, said = (run.dir / name / f"{kind}-{last.get('number')}.md" for kind in ("handoff", "result"))
        if handoff.is_file():
            lines.append(f"- What it did, with its commands and the tools it called, is in {handoff}.")
        elif said.is_file():
            lines.append(f"- What it said at its end is in {said}.")
    files = _written_since(run.dir, min(began)) if own else []
    if files:
        more = f", and {len(files) - FILES_TOLD} more" if len(files) > FILES_TOLD else ""
        lines.append(f"- Files in the run folder written since then, of which the newest may be half written: "
                     f"{', '.join(files[:FILES_TOLD])}{more}.")
    for stand in common.stands_of(list(run.data.get("stand_dirs") or []), str(run.dir)):
        lines.append(f"- The run holds the stand {stand['name']} ({', '.join(stand.get('services') or [])}) of {stand['worktree']}, "
                     f"{stand.get('state')}, until {stand.get('until')}: use it, or give it back with "
                     f"`agent-projects stand done --cwd {stand['worktree']}` when nothing needs it.")
    return "\n".join(lines) + "\n"


def _written_since(folder: Path, started: str) -> list[str]:
    """The files of the run folder written since `started`, the newest first, without the chats, the run's records and the copies of
    the repository."""
    try:
        since = datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return []
    found: list[tuple[float, str]] = []
    for root, folders, files in os.walk(folder):
        here = Path(root)
        folders[:] = [name for name in folders if not (here / name / ".git").exists() and name not in RECORDS
                      and not (here == folder and name.startswith(CHAT_DIR))]
        for name in files:
            path = here / name
            if name not in RECORDS and not path.is_symlink() and path.stat().st_mtime >= since:
                found.append((path.stat().st_mtime, str(path.relative_to(folder))))
    return [name for _time, name in sorted(found, reverse=True)]
