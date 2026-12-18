"""The steps of develop-task: the request, a plan or a fresh Scope, the chat's contract, one
worker session that writes and fixes the code, the contract's commands, a nested review
before the push, and the pull request's checks waited for at zero tokens.

The chat writes the contract, the visual evidence and the report; everything else is Python.
"""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import hashlib
import json
import os
import posixpath
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import yaml

import contract as C
import findings as F
import run_manifest
import scheme
import steps_common as common
import steps_review
import workflow_context as wctx

PROG = "agent-dev"
REPORT_KIND = "develop"
CHAT_ACCESS = "full"
PROMOTE = ("draft", "verify")
JOBS_DIR = "jobs"
WORK_DIR = "worktree"
CONTRACT_FILE = "contract.yaml"
REQUEST_FILE = "request.md"
WORKER_REQUEST_FILE = "worker-request.md"
CHECKS_FILE = "checks.yaml"
SETUP_FILE = "setup.md"
CONTRACT_NOTES_FILE = "contract-criteria.md"
CHECKS_DIR = "checks"
MEDIA_FRAMES_DIR = "media-frames"
REVIEW_DIRS = ("review", "review-main")
RECHECK_DIR = "recheck-review"
VERIFY_ROUNDS = 2
COMMAND_TIMEOUT_SECONDS = 1800
OUTPUT_TAIL = 6000
POLL_SECONDS = 240
MAX_POLLS = 30
EMPTY_POLLS = 3
DEADLINE_MINUTES = 120
MAX_WAIT_EXITS = 6
TEST_RECHECK_LINES = 100
DECISIONS = ("wait", "fix", "sync", "done", "stop")
RED_BUCKETS = ("fail", "cancel")
UI_EXTENSIONS = (".html", ".vue", ".svelte", ".tsx", ".jsx", ".css", ".scss", ".sass", ".less")
REPORT_SECTIONS = ("What changed", "How to see it", "Needs from you", "Follow-ups", "Final review",
                   "Not checked", "Accepted risks", "State", "Details", "Suggestions")
PLAN_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["plan"],
    "properties": {"plan": {"type": "string"}},
}
OPTIONS: list[tuple[str, dict[str, Any]]] = [
    ("--request-file", {"help": "the developer's request, word for word"}),
    ("--notes-file", {"help": "notes from whoever started the run"}),
]
sleep = time.sleep


def _state(run: scheme.Run) -> dict[str, Any]:
    return run.data.setdefault("develop", {})


def work_dir(run: scheme.Run) -> str:
    work = _state(run).get("work")
    return str(work) if work and Path(work).is_dir() else run.workspace


def _git(cwd: str | Path, *args: str, check: bool = True) -> str:
    return steps_review._git(cwd, *args, check=check)


def _read(path: str | Path | None) -> str:
    return Path(path).read_text(encoding="utf-8").strip() if path and Path(path).is_file() else ""


def _contract(run: scheme.Run) -> C.Contract:
    try:
        return C.load(run.dir / CONTRACT_FILE, Path(_state(run)["repo"]))
    except C.ContractError as error:
        raise common.StepFailed(f"the contract: {error}") from error


def _check_contract(run: scheme.Run) -> None:
    C.load(run.dir / CONTRACT_FILE, Path(_state(run)["repo"]))


def _is_ui_path(path: str) -> bool:
    lower = path.lower()
    return not steps_review.TEST_NAME.search(path) and (lower.endswith(UI_EXTENSIONS) or ".stories." in Path(lower).name)


def _visible_change(run: scheme.Run) -> bool:
    agreed, state = _contract(run), _state(run)
    if agreed.visible_change:
        return True
    for folder in (*REVIEW_DIRS, RECHECK_DIR):
        run_file = run.dir / folder / scheme.RUN_FILE
        with contextlib.suppress(OSError, ValueError):
            if run_file.is_file() and wctx.load_yaml_mapping(run_file).get("visible_change") is True:
                return True
    work = state.get("work")
    if work and Path(work).is_dir():
        names = _git(work, "diff", "--name-only", f"{state.get('start_head') or agreed.base}...HEAD", check=False).split()
        return any(_is_ui_path(name) for name in names)
    return False


def _request_text(run: scheme.Run) -> str:
    parts = ["# The request"]
    for title, name in (("Request", "request_file"), ("Notes", "notes_file")):
        text = _read(run.option(name))
        if text:
            parts.append(f"## {title}\n\n{text}")
    return "\n\n".join(parts) + "\n"


def _ticket_section(ticket: str | None, *, reader: bool) -> str:
    if not ticket:
        return f"\n\n{wctx.TICKET_FINDING}\n" if reader else ""
    parts = [f"## Ticket {ticket}" + (f"\n\n{wctx.TICKET_READING}" if reader else "")]
    record = wctx.ticket_record_context(ticket)
    if record.get("available") and record.get("content"):
        parts.append(wctx.fence_untrusted(str(record["content"]), "ticket record"))
    return "\n\n" + "\n\n".join(parts) + "\n"


def context(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    try:
        target = wctx.parse_target(run.data.get("target"))
        snap = wctx.git_snapshot(run.workspace)
    except ValueError as error:
        raise common.StepFailed(str(error)) from error
    ticket = target.get("ticket")
    request = _request_text(run)
    # The nested review gets the request without the ticket and adds the ticket itself; the
    # worker is not told to read the tracker.
    (run.dir / REQUEST_FILE).write_text(request, encoding="utf-8")
    (run.dir / "ticket.md").write_text(request + _ticket_section(ticket, reader=True), encoding="utf-8")
    (run.dir / WORKER_REQUEST_FILE).write_text(request + _ticket_section(ticket, reader=False), encoding="utf-8")
    fresh: dict[str, Any] = {"fresh": False, "reason": "no Scope from brainstorm-task"}
    scope = wctx.find_local_scope_file(run.workspace, ticket)
    if scope:
        text = scope.read_text(encoding="utf-8")
        (run.dir / "scope.md").write_text(text, encoding="utf-8")
        fresh = wctx.check_fresh_scope(snap["repo_root"], text, snap["base_ref"])
    state = _state(run)
    state.update(repo=snap["repo_root"], fresh_scope=bool(fresh["fresh"]), scope_reason=fresh["reason"])
    run.data.update(ticket=ticket, chat_id=f"scheme-{run.dir.name}")
    run.save()
    common.ticket_take(ticket, "develop", run.data.get("project"), snap["repo_root"], run.data["chat_id"])
    return {"base": snap["base_ref"], "branch": snap["branch"], "fresh_scope": bool(fresh["fresh"]),
            "scope": str(scope) if scope else None}


def _criteria_files() -> list[Path]:
    root = scheme.load("review-task").root / "criteria"
    return [root / name for name in steps_review.CRITERIA]


def _plan_read_dirs(run: scheme.Run) -> list[str]:
    dirs = [str(run.dir)]
    ticket = run.data.get("ticket")
    if ticket:
        with contextlib.suppress(Exception):
            path = common.projects._ticket_path(common.projects.home(), common.projects._ticket_id(str(ticket)))
            for item in (common.projects._load_ticket(path, str(ticket))[0].get("reports") or []) if path.is_file() else []:
                raw = item.get("path") if isinstance(item, dict) else None
                parent = Path(raw).expanduser().resolve().parent if isinstance(raw, str) and raw.strip() else None
                if parent and parent.is_dir() and str(parent) not in dirs:
                    dirs.append(str(parent))
    return dirs


def plan(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    ticket = _read(run.dir / "ticket.md")
    parts = [job.text.read_text(encoding="utf-8").strip(), ticket if job.tracker else wctx.without_tracker(ticket),
             _read(run.dir / "scope.md"),
             *(_read(path) for path in _criteria_files()), scheme.answers_text(run)]
    summary = common.dispatch(run.dir / JOBS_DIR, job, "plan", "\n\n".join(filter(None, parts)) + "\n",
                              workspace=_state(run)["repo"], output_schema=PLAN_SCHEMA, read_dirs=_plan_read_dirs(run))
    output = steps_review._output(run, summary)
    (run.dir / "plan.md").write_text(str(output["plan"]).strip() + "\n", encoding="utf-8")
    return {"jobs": [common.job_record(summary)]}


def _branch_worktree(repo: str, branch: str) -> str | None:
    current = ""
    for line in _git(repo, "worktree", "list", "--porcelain", check=False).splitlines():
        if line.startswith("worktree "):
            current = line.removeprefix("worktree ").strip()
        elif line == f"branch refs/heads/{branch}" and current:
            return current
    return None


def _work(run: scheme.Run) -> Path:
    """Where the worker writes: the workspace when it is on the contract's branch, else a
    worktree of the run."""
    state, agreed = _state(run), _contract(run)
    repo = state["repo"]
    if state.get("work") and Path(state["work"]).is_dir():
        work = Path(state["work"])
    elif _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == agreed.branch:
        work = Path(repo)
    else:
        work = run.dir / WORK_DIR
        _git(repo, "fetch", "--quiet", "origin", agreed.branch, check=False)
        other = _branch_worktree(repo, agreed.branch)
        if other:
            remote = f"refs/remotes/origin/{agreed.branch}"
            start = (f"origin/{agreed.branch}" if _git(repo, "rev-parse", "--verify", "--quiet", remote, check=False).strip()
                     else f"refs/heads/{agreed.branch}")
            _git(repo, "worktree", "add", "--detach", str(work), start)
            run.warn([f"{agreed.branch} is checked out in {other}; working on a detached HEAD and pushing to origin/{agreed.branch}"])
        elif _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{agreed.branch}", check=False).strip():
            _git(repo, "worktree", "add", str(work), agreed.branch)
        elif _git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{agreed.branch}", check=False).strip():
            _git(repo, "worktree", "add", "-b", agreed.branch, str(work), f"origin/{agreed.branch}")
        else:
            _git(repo, "worktree", "add", "-b", agreed.branch, str(work), agreed.base)
        try:
            steps_review.run_dispatch.populate_worktree_dependencies(Path(repo), work, hardlink=True)
        except Exception as error:
            run.warn([f"the worktree's dependencies were not linked: {error}"])
    if state.get("work") != str(work):
        stands = run.data.setdefault("stand_dirs", [])
        if str(work) not in stands:
            stands.append(str(work))
        state.update(work=str(work), base=agreed.base)
        run.save()
        _catch_up(run, work, agreed.branch)
    if "start_head" not in state and not _merging(work):
        if state.get("commits"):
            state["start_head"] = None
        else:
            remote_ref = _git(work, "rev-parse", "--verify", "--quiet",
                              f"refs/remotes/origin/{agreed.branch}", check=False).strip()
            base_sha = _git(work, "rev-parse", "--verify", "--quiet", agreed.base, check=False).strip()
            pr = _pr_view(work, agreed.branch) if remote_ref and remote_ref != base_sha else None
            remote_head = str((pr or {}).get("headRefOid") or "").strip() or remote_ref
            state["start_head"] = remote_head if pr and remote_head and remote_head != base_sha else None
        run.save()
    needs_setup = (
        work != Path(repo)
        or ((work / "package.json").is_file() and not (work / "node_modules").is_dir())
        or ((work / ".husky").is_dir() and not (work / ".husky" / "_").is_dir())
    )
    if agreed.setup and not state.get("set_up") and needs_setup:
        ok, text = _run_command(work, C.Command("setup", ".", agreed.setup))
        (run.dir / SETUP_FILE).write_text(text + "\n", encoding="utf-8")
        state["set_up"] = True
        run.save()
        if not ok:
            run.warn([f"the contract's setup command failed; see {run.dir / SETUP_FILE}"])
    return work


def _manifest(run: scheme.Run, work: Path) -> Path:
    state = _state(run)
    known = Path(state.get("manifest") or "")
    if known.is_file() and Path(wctx.load_yaml_mapping(known)["run"]["workspace"]) == work.resolve():
        return known
    path = run_manifest.init_manifest(str(work))
    state["manifest"] = str(path)
    run.save()
    return path


def _worker_job(run: scheme.Run) -> common.Job:
    return run.job(next(step for step in run.scheme.steps if step.name == "implement"))


def _worker(run: scheme.Run, name: str, text: str) -> dict[str, Any]:
    """One turn of the run's worker session; the session goes on from the last turn."""
    state, work = _state(run), _work(run)
    job = _worker_job(run)
    if scheme.answers_text(run):
        text = f"{text}\n\n{scheme.answers_text(run)}"
    summary = common.dispatch_worker(run.dir / JOBS_DIR, job, name, text, manifest=_manifest(run, work),
                                     resume_job=state.get("worker_job"), read_dirs=[str(run.dir)])
    scheme._check_stopping()
    run.warn(common.warnings_of([summary]))
    if summary.get("code") == 0 and summary.get("execution_status") == "completed":
        state["worker_job"] = summary.get("job")
        run.save()
        return common.job_record(summary)
    said = summary.get("summary") or (summary.get("error") or {}).get("message") or summary.get("report") or ""
    if common.stops_run(summary):
        raise common.Stop(f"the worker stopped ({summary.get('execution_status')}): {str(said).strip()[:1500]}",
                          str(summary.get("execution_status")))
    raise common.StepFailed(f"the worker failed ({summary.get('execution_status') or 'not run'}): {str(said).strip()[:600]}")


def _media_section(run: scheme.Run) -> list[str]:
    """The ticket's media for the worker to open; a video is given as its frames."""
    lines: list[str] = []
    for number, path in enumerate(_contract(run).media, 1):
        if path.suffix.lower() not in common.VIDEO_SUFFIXES:
            lines.append(f"- {path}")
            continue
        frames, reason = common.video_frames(path, run.dir / MEDIA_FRAMES_DIR / f"{number}-{path.stem}")
        if not frames:
            lines.append(f"- {path}: the video could not be split into frames ({reason})")
            continue
        lines.append(f"- {path}, as frames:")
        lines += [f"  - {frame} ({seconds:.1f} s)" for frame, seconds in frames]
    return ["## Ticket media\n\nOpen each file and match it.\n\n" + "\n".join(lines)] if lines else []


def implement(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    guide = run.dir / ("scope.md" if _state(run).get("fresh_scope") else "plan.md")
    draft_note = (["Draft PoC mode: build the quickest working prototype that meets the contract's criteria; "
                   "do not write new tests unless the contract explicitly asks for them."]
                  if run.size == "draft" else [])
    criteria = [path for path in _criteria_files() if not (run.size == "draft" and path.name == "tests.md")]
    parts = [job.text.read_text(encoding="utf-8").strip(), *draft_note,
             f"## The contract\n\n```yaml\n{_read(run.dir / CONTRACT_FILE)}\n```",
             f"## The request\n\nRead {run.dir / WORKER_REQUEST_FILE}.",
             *([f"## The {guide.stem}\n\n{_read(guide)}"] if guide.is_file() else []),
             *_media_section(run),
             *(_read(path) for path in criteria)]
    return {"jobs": [_worker(run, "implement", "\n\n".join(parts) + "\n")]}


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = limit // 3
    return f"{text[:head]}\n... [truncated {len(text) - limit} chars] ...\n{text[-(limit - head):]}"


def _tail(stdout: str, stderr: str, limit: int = OUTPUT_TAIL) -> str:
    out, err = stdout.strip(), stderr.strip()
    if out and err:
        return f"stdout:\n{_clip(out, limit)}\n\nstderr:\n{_clip(err, limit)}"
    return _clip(out or err, limit)


def _run_command(work: Path, command: C.Command) -> tuple[bool, str]:
    cwd = work / command.cwd
    try:
        done = subprocess.run(list(command.argv), cwd=cwd, env=common.command_env(), capture_output=True, text=True,
                              timeout=COMMAND_TIMEOUT_SECONDS, check=False)
        ok, code, output = done.returncode == 0, str(done.returncode), _tail(done.stdout, done.stderr)
    except (OSError, subprocess.TimeoutExpired) as error:
        ok, code, output = False, "not run", _clip(str(error), OUTPUT_TAIL)
    return ok, (f"## {command.name}: exit {code}\n\n`{shlex.join(command.argv)}` in `{command.cwd}`\n\n"
                f"```\n{output}\n```")


def _is_pycache(path: str) -> bool:
    return "__pycache__" in Path(path.replace("\\", "/")).parts or path.endswith((".pyc", ".pyo"))


def _worktree_digest(work: Path) -> str:
    digest = hashlib.sha256()
    for args in (("rev-parse", "HEAD"), ("diff", "HEAD", "--binary"), ("diff", "--cached", "--binary")):
        digest.update(subprocess.run(["git", "-C", str(work), *args], capture_output=True, check=False).stdout + b"\0")
    untracked = subprocess.run(["git", "-C", str(work), "ls-files", "-z", "--others", "--exclude-standard"],
                               capture_output=True, check=False).stdout.split(b"\0")
    for raw in sorted(filter(None, untracked)):
        rel = raw.decode("utf-8", errors="replace")
        if _is_pycache(rel):
            continue
        digest.update(raw + b"\0")
        path = work / rel
        with contextlib.suppress(OSError):
            if path.is_symlink():
                digest.update(b"L" + os.fsencode(os.readlink(path)) + b"\0")
            elif path.is_file():
                digest.update(b"F" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def _run_verify(run: scheme.Run, label: str) -> list[str]:
    """Runs the contract's commands into `<label>.md`; returns the names that failed."""
    work, failed, parts = _work(run), [], [f"# {label}"]
    for command in _contract(run).verify:
        ok, text = _run_command(work, command)
        parts.append(text)
        if not ok:
            failed.append(command.name)
    (run.dir / f"{label}.md").write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    return failed


def _verify_until_green(run: scheme.Run, label: str) -> list[dict[str, Any]]:
    work, jobs = _work(run), []
    for round_number in range(VERIFY_ROUNDS + 1):
        failed = _run_verify(run, label)
        if not failed:
            return jobs
        if round_number == VERIFY_ROUNDS:
            raise common.Stop(f"the contract's checks still fail after {VERIFY_ROUNDS} rounds of fixes: "
                              f"{', '.join(failed)}. The output is in {run.dir / f'{label}.md'}.")
        output = _read(run.dir / f"{label}.md")
        before = _worktree_digest(work)
        jobs.append(_worker(run, f"{label}-fix-{round_number + 1}",
                            "The contract's checks failed. Fix the code so that they pass; do not weaken the checks.\n\n"
                            f"The contract is {run.dir / CONTRACT_FILE}.\n\n{output}\n"))
        if _worktree_digest(work) == before:
            raise common.Stop(f"the contract's checks failed and the worker made no changes: {', '.join(failed)}. "
                              f"The output is in {run.dir / f'{label}.md'}.")
    return jobs


def verify(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    return {"jobs": _verify_until_green(run, "verify")}


def _stage_owned(work: Path, owned: tuple[str, ...]) -> bool:
    """Stages the changes under the contract's owned paths only, so that what the checks
    leave behind, such as `__pycache__`, stays out of the commit. True when something is staged."""
    for path in owned:
        _git(work, "add", "-A", "--", path, check=False)
    diff = ["git", "-C", str(work), "diff", "--cached", "--quiet"]
    if owned and not _merging(work):
        diff += ["--", *owned]
    return subprocess.run(diff, check=False).returncode != 0


def _git_commit(work: Path, message: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(work), "commit", "-m", message], capture_output=True, text=True, check=False)


def _path_owned(path: str, owned: tuple[str, ...]) -> bool:
    target = posixpath.normpath(path.replace("\\", "/"))
    for raw in owned:
        spec = posixpath.normpath(raw.replace("\\", "/"))
        if spec == "." or target == spec or target.startswith(f"{spec}/"):
            return True
        if any(ch in spec for ch in "*?[") and (
            fnmatch.fnmatchcase(target, spec) or fnmatch.fnmatchcase(target, f"{spec}/*")
        ):
            return True
    return False


def _status_entries(work: Path) -> list[tuple[str, tuple[str, ...], str]]:
    tokens = _git(work, "status", "--porcelain", "-z").split("\0")
    entries: list[tuple[str, tuple[str, ...], str]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        xy, path = token[:2], token[3:]
        if ("R" in xy or "C" in xy) and index < len(tokens):
            orig = tokens[index]
            index += 1
            entries.append((xy, (orig, path), f"{xy} {orig} -> {path}"))
        else:
            entries.append((xy, (path,), f"{xy} {path}"))
    return entries


def _check_unowned(run: scheme.Run, work: Path, *, unstage: bool = True) -> None:
    owned = _contract(run).owned_paths
    merging = _merging(work)
    tracked: list[str] = []
    untracked: list[str] = []
    for xy, paths, display in _status_entries(work):
        if xy == "??":
            if not all(_is_pycache(path) or _path_owned(path, owned) for path in paths):
                untracked.append(display)
            continue
        if xy == "!!":
            continue
        outside = any(not _path_owned(path, owned) for path in paths)
        worktree_modified = xy[1] != " "
        index_staged = not merging and xy[0] != " "
        if outside and (worktree_modified or index_staged):
            tracked.append(display)
    if untracked:
        run.mark(f"Left uncommitted, outside owned_paths, in {work}:\n" + "\n".join(untracked))
    if tracked:
        if unstage and not merging:
            _git(work, "reset", "--quiet", "--", *owned, check=False)
        raise common.Stop(
            f"tracked or staged files outside owned_paths in {work} were modified and not committed, so nothing was pushed. "
            f"Add them to owned_paths in {run.dir / CONTRACT_FILE} or revert/unstage them:\n\n" + "\n".join(tracked)
        )


def _commit(run: scheme.Run, label: str) -> dict[str, Any]:
    """Commits with the repository's hooks; a hook that refuses gets one round of the worker.
    A merge a stopped sync left open is finished first, never committed as it is."""
    work, agreed, state = _work(run), _contract(run), _state(run)
    merged = _finish_open_merge(run, work)
    staged = _stage_owned(work, agreed.owned_paths)
    _check_unowned(run, work)
    jobs: list[dict[str, Any]] = merged
    if not staged:
        return {"commit": None, "jobs": jobs}
    done = _git_commit(work, agreed.commit_message)
    if done.returncode != 0:
        output = _tail(done.stdout, done.stderr)
        jobs.append(_worker(run, f"{label}-hooks", "git commit failed in the repository's hooks. Fix what they "
                                                   f"report; never skip a hook.\n\n```\n{output}\n```\n"))
        _stage_owned(work, agreed.owned_paths)
        _check_unowned(run, work)
        done = _git_commit(work, agreed.commit_message)
        if done.returncode != 0:
            raise common.Stop("git commit failed in the repository's hooks after one fix round:\n\n"
                              + _tail(done.stdout, done.stderr))
    left = _git(work, "status", "--porcelain", "--untracked-files=no").strip()
    if left:
        raise common.Stop(f"tracked files in {work} remain modified and not committed, so nothing was pushed:\n\n{left}")
    head = _git(work, "rev-parse", "HEAD").strip()
    state.setdefault("commits", []).append(head)
    run.save()
    return {"commit": head, "jobs": jobs}


def commit(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    return _commit(run, "commit")


def _checks_file(run: scheme.Run) -> Path:
    path = run.dir / CHECKS_FILE
    path.write_text(yaml.safe_dump([command.as_check() for command in _contract(run).verify], sort_keys=False),
                    encoding="utf-8")
    return path


def _contract_notes(run: scheme.Run) -> Path:
    path = run.dir / CONTRACT_NOTES_FILE
    path.write_text("### What the change must do, by its author's reading of the request\n\n"
                    + "\n".join(f"- {line}" for line in _contract(run).criteria)
                    + "\n\nA claim that the change misses one of these holds. A claim that asks to remove what one of "
                    "them requires holds only when that line goes against the request.\n", encoding="utf-8")
    return path


def nested_launches(run: scheme.Run, step: scheme.Step) -> list[dict[str, Any]]:
    agreed, state, work = _contract(run), _state(run), _work(run)
    start = state.get("start_head")
    head = _git(work, "rev-parse", "HEAD").strip()
    incremental = bool(start and start != head and subprocess.run(
        ["git", "-C", str(work), "merge-base", "--is-ancestor", start, head], check=False).returncode == 0)
    request_path = run.dir / REQUEST_FILE
    if incremental:
        request_path = run.dir / "review-request.md"
        request_path.write_text(
            _read(run.dir / REQUEST_FILE)
            + f"\n\nThis run updates an existing pull request from its prior head {start} "
            f"(branched from {agreed.base}). Review only this run's changes ({start}..HEAD) and their callers; "
            f"ticket requirements already implemented at {start} are already in the branch.\n",
            encoding="utf-8",
        )
    base_options = {"base": start if incremental else agreed.base, "checks_file": str(_checks_file(run)),
                    "request_file": str(request_path), "notes_file": str(_contract_notes(run)),
                    "decisions_file": None, "pair_role": None, "for_develop": True,
                    "ticket": run.data.get("ticket"), "main_vendor": run.vendor()}
    if run.size == "hard":
        return [
            {"folder": "review", "vendor": run.vendor("second"), "target": None, "workspace": str(work),
             "options": {**base_options, "pair_role": "secondary"}},
            {"folder": "review-main", "vendor": run.vendor(), "target": None, "workspace": str(work),
             "options": base_options},
        ]
    review_size = step.tier(run.size)["size"]
    review_vendor, _, _ = run.second_model("review", "T2" if review_size == "small" else "T3", "high")
    return [{"folder": "review", "vendor": review_vendor, "target": None, "workspace": str(work), "options": base_options}]


def _confirmed(run: scheme.Run, folders: tuple[str, ...] = REVIEW_DIRS) -> list[dict[str, Any]]:
    """Confirmed findings of the review runs, new to this change: defects and cuts."""
    claims: list[dict[str, Any]] = []
    for folder in folders:
        path = run.dir / folder / steps_review.FINDINGS_FILE
        found = F.load(path).get("claims") or [] if path.is_file() else []
        kept = [claim for claim in found if (claim.get("result") or {}).get("verdict") == "confirmed"
                and not (claim["kind"] == "defect" and (claim.get("result") or {}).get("on_base"))]
        groups: dict[str, list[dict[str, Any]]] = {}
        for claim in sorted(kept, key=lambda item: bool(item.get(F.SAME_AS))):
            target = claim.get(F.SAME_AS)
            if target and target in groups:
                groups[target].append(claim)
            else:
                groups[claim["id"]] = [claim]
        order = {claim["id"]: position for position, claim in enumerate(kept)}
        for group in sorted(groups.values(), key=lambda items: min(order[item["id"]] for item in items)):
            ranked = sorted(group, key=lambda item: (item["kind"] != "defect", F.SEVERITIES.index(item["severity"])))
            lead = {**ranked[0], "id": f"{folder}/{ranked[0]['id']}"}
            if len(ranked) > 1:
                lead["also_ids"] = [f"{folder}/{item['id']}" for item in ranked[1:]]
            claims.append(lead)
    return claims


def _card(claim: dict[str, Any]) -> str:
    result = claim.get("result") or {}
    also = f" (also {', '.join(claim['also_ids'])})" if claim.get("also_ids") else ""
    return "\n".join([f"### {claim['id']}{also}: {claim['title']} ({claim['kind']})", "",
                      f"- Where: {claim.get('where', '')}", f"- What happens: {claim.get('what_happens', '')}",
                      f"- Fix direction: {claim.get('fix_direction', '')}",
                      f"- The verifier's check: {result.get('check') or claim.get('how_to_check', '')}",
                      f"- Its evidence: {result.get('evidence', '')}"])


def fix(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    state, claims = _state(run), _confirmed(run)
    head = _git(_work(run), "rev-parse", "HEAD").strip()
    state.setdefault("reviewed_head", head)
    run.save()
    if not claims:
        return {"claims": 0}
    text = ("# Fix the confirmed findings\n\nThe review of this change confirmed the findings below. Fix each one; "
            "a cut means removing the code or test it names. Change nothing else.\n\n"
            + "\n\n".join(_card(claim) for claim in claims) + "\n")
    (run.dir / "fix.md").write_text(text, encoding="utf-8")
    jobs: list[dict[str, Any]] = []
    if state.get("fix_applied") != state["reviewed_head"]:
        jobs.append(_worker(run, "fix", text + f"\nThe contract is {run.dir / CONTRACT_FILE}.\n"))
        state["fix_applied"] = state["reviewed_head"]
        run.save()
    jobs += _verify_until_green(run, "fix-verify")
    committed = _commit(run, "fix")
    state.pop("fix_applied", None)
    run.save()
    return {"claims": len(claims), "jobs": jobs + committed.get("jobs", []), "commit": committed["commit"]}


def _verifier_job(run: scheme.Run) -> common.Job:
    vendor, model, effort = run.second_model("recheck", "T2" if run.size == "small" else "T3", "high")
    text = scheme.load("review-task").root / "steps" / "verify-findings.md"
    return common.Job("finding-verifier", vendor, model, effort, common.SIZE_PROFILES[run.size], text)


def _still_there(
    run: scheme.Run, claims: list[dict[str, Any]], cached: dict[str, dict[str, Any]],
) -> tuple[list[str], list[dict[str, Any]]]:
    pending = [claim for claim in claims if (cached.get(claim["id"]) or {}).get("verdict") != "did_not_hold_up"]
    if not pending:
        return [], []
    job, work = _verifier_job(run), _work(run)
    answers = scheme.answers_text(run)
    answer_note = ("If the developer's answer resolves or dismisses this claim, return `did_not_hold_up` "
                   "citing that answer. ") if answers else ""
    job_names = {
        claim["id"]: common.unique_path(run.dir / JOBS_DIR, f"recheck-{claim['id'].replace('/', '-')}", ".yaml").stem
        for claim in pending
    }
    summaries = common.dispatch_many([
        lambda claim=claim: common.dispatch(
            run.dir / JOBS_DIR, job, job_names[claim["id"]],
            "\n\n".join(filter(None, [
                job.text.read_text(encoding="utf-8").strip(), F.verifier_packet(claim), answers,
                "The change now holds a fix for this claim. Run the check again on the change as it is now. "
                "Answer `confirmed` only when the problem is still there. Wrap multi-step or env-setting checks in "
                f"a scratch script rather than raw `&&`/`env`. {answer_note}The earlier check: "
                f"{(claim.get('result') or {}).get('check', '')}",
            ])) + "\n",
            workspace=str(work), ephemeral_copy=True, ref="HEAD", output_schema=F.VERDICT_SCHEMA)
        for claim in pending])
    run.warn(common.warnings_of(summaries))
    still = []
    for claim, summary in zip(pending, summaries):
        verdict = (summary.get("output") or {}).get("verdict") if not common.job_problem(summary) else "could_not_check"
        cached[claim["id"]] = {"verdict": verdict, "job": common.job_record(summary)}
        if verdict != "did_not_hold_up":
            still.append(f"{claim['id']} {claim['title']}: {verdict}")
    return still, [common.job_record(summary) for summary in summaries]


def _needs_recheck_review(work: Path, since: str, test_line_threshold: int = TEST_RECHECK_LINES) -> bool:
    test_added = 0
    for line in _git(work, "diff", "--numstat", since, "HEAD").splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 3:
            continue
        added, _removed, name = parts
        if not steps_review.TEST_NAME.search(name):
            return True
        if added.isdigit() and not name.endswith(".snap"):
            test_added += int(added)
    return test_added > test_line_threshold


def recheck(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    state, claims, work = _state(run), _confirmed(run), _work(run)
    if not claims:
        return {"skipped": "the review confirmed nothing to fix"}
    head = _git(work, "rev-parse", "HEAD").strip()
    clean = not _git(work, "status", "--porcelain", "--untracked-files=no").strip()
    cache = state.get("recheck") if (clean and (state.get("recheck") or {}).get("head") == head) else None
    if not isinstance(cache, dict):
        cache = {"head": head, "verified": False, "verdicts": {}}
        state["recheck"] = cache
        run.save()
    if not cache.get("verified"):
        failed = _run_verify(run, "recheck-verify")
        if failed:
            raise common.Stop(f"after the fix the contract's checks fail: {', '.join(failed)}; see {run.dir / 'recheck-verify.md'}")
        cache["verified"] = True
        run.save()
    still, jobs = _still_there(run, claims, cache.setdefault("verdicts", {}))
    run.save()
    record: dict[str, Any] = {"jobs": jobs}
    if _needs_recheck_review(work, state["reviewed_head"]):
        request = run.dir / "recheck-request.md"
        request.write_text(
            _read(run.dir / "fix.md") + "\n\nReview only the fix: the diff from the reviewed head "
            f"{state['reviewed_head']}, and the callers of the code it changes; for test-only fixes, "
            "check test quality, fake-pass gaps, and duplication.\n", encoding="utf-8",
        )
        review_vendor, _, _ = run.second_model("recheck-review", "T2", "high")
        result = scheme.nested(run, "review-task", "small", {
            "folder": RECHECK_DIR, "vendor": review_vendor, "target": None, "workspace": str(work),
            "options": {"base": state["reviewed_head"], "checks_file": str(_checks_file(run)),
                        "request_file": str(request), "notes_file": str(_contract_notes(run)), "decisions_file": None,
                        "pair_role": None, "for_develop": True, "ticket": run.data.get("ticket"),
                        "main_vendor": run.vendor()}})
        if result["code"] != scheme.EXIT_DONE:
            raise common.Stop(f"the review of the fix did not finish: {result['question'] or result['error']}")
        new_claims = _confirmed(run, (RECHECK_DIR,))
        if new_claims:
            answers_now = len(run.data.get("answers") or [])
            if "review_answers" not in cache:
                cache["review_answers"] = answers_now
                run.save()
            if answers_now > cache["review_answers"]:
                extra_still, extra_jobs = _still_there(run, new_claims, cache.setdefault("verdicts", {}))
                still += extra_still
                jobs += extra_jobs
                run.save()
            else:
                still += [f"{claim['id']} {claim['title']}: new in the fix" for claim in new_claims]
        record["review"] = result["child"]
    if still:
        raise common.Stop("open after the fix round:\n" + "\n".join(f"- {line}" for line in still))
    return record


def _base_branch(base: str) -> str:
    return base.removeprefix("origin/")


def _gh(work: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["gh", *args], cwd=work, capture_output=True, text=True, check=False, timeout=120)
    except (OSError, subprocess.SubprocessError) as error:
        raise common.StepFailed(f"gh {args[0]} {args[1] if len(args) > 1 else ''}: {error}") from error


def _pr_view(work: Path, branch: str) -> dict[str, Any] | None:
    done = _gh(work, "pr", "view", branch, "--json", "number,url,isDraft,state,headRefOid")
    if done.returncode != 0:
        return None
    info = json.loads(done.stdout or "{}")
    return info if info.get("state") == "OPEN" else None


def _merging(work: Path) -> bool:
    return bool(_git(work, "rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).strip())


def _catch_up(run: scheme.Run, work: Path, branch: str) -> None:
    """Brings the branch up to its origin: a fast-forward, or, when both moved, a rebase of the
    run's own commits, or a merge when they hold a merge commit that a rebase would flatten.
    Only a catch-up that conflicts stops the run; a merge in progress is left alone."""
    if _merging(work):
        return
    _git(work, "fetch", "--quiet", "origin", branch, check=False)
    remote = f"refs/remotes/origin/{branch}"
    if not _git(work, "rev-parse", "--verify", "--quiet", remote, check=False).strip():
        return
    if _git(work, "rev-parse", "HEAD").strip() == _git(work, "rev-parse", remote).strip():
        return
    if subprocess.run(["git", "-C", str(work), "merge-base", "--is-ancestor", remote, "HEAD"], check=False).returncode == 0:
        return
    merge = bool(_git(work, "rev-list", "--merges", f"{remote}..HEAD").strip())
    how = ["merge", "--no-edit", "--autostash", remote] if merge else ["rebase", "--autostash", remote]
    done = subprocess.run(["git", "-C", str(work), *how], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        subprocess.run(["git", "-C", str(work), how[0], "--abort"], capture_output=True, check=False)
        raise common.Stop(f"{branch} moved on origin and the run's commits do not {how[0]} with it:\n\n"
                          f"{_tail(done.stdout, done.stderr)}")
    run.warn([f"{branch} was brought up to origin/{branch} before the work went on"])


def _push(run: scheme.Run) -> None:
    work, agreed, state = _work(run), _contract(run), _state(run)
    _catch_up(run, work, agreed.branch)
    on_branch = _git(work, "rev-parse", "--abbrev-ref", "HEAD").strip() == agreed.branch
    args = ["-u", "origin", agreed.branch] if on_branch else ["origin", f"HEAD:refs/heads/{agreed.branch}"]
    done = subprocess.run(["git", "-C", str(work), "push", *args],
                          capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise common.Stop(f"git push failed:\n\n{_tail(done.stdout, done.stderr)}")
    state["pushed"] = _git(work, "rev-parse", "HEAD").strip()
    run.save()


def push(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    work, agreed, state = _work(run), _contract(run), _state(run)
    sync_jobs: list[dict[str, Any]] = []
    if not state.get("pushed"):
        needs_sync = bool(state.get("sync_verify_pending") or _merging(work))
        if not needs_sync:
            base_branch = _base_branch(agreed.base)
            remote_base = f"origin/{base_branch}"
            fetched = subprocess.run(["git", "-C", str(work), "fetch", "--quiet", "origin", base_branch],
                                     capture_output=True, text=True, check=False)
            needs_sync = (
                fetched.returncode == 0
                and bool(_git(work, "rev-parse", "--verify", "--quiet", remote_base, check=False).strip())
                and subprocess.run(["git", "-C", str(work), "merge-base", "--is-ancestor", remote_base, "HEAD"],
                                   check=False).returncode != 0
            )
        if needs_sync:
            sync_jobs = _sync(run, "branch is behind base before first push", push_after=False)
    _push(run)
    draft = run.size == "draft" or agreed.pr.draft
    info = _pr_view(work, agreed.branch)
    if info is None:
        created = _gh(work, "pr", "create", "--base", _base_branch(agreed.base), "--head", agreed.branch,
                      "--title", agreed.pr.title, "--body-file", str(agreed.pr.body_file), *(["--draft"] if draft else []))
        if created.returncode != 0:
            raise common.StepFailed(f"gh pr create: {(created.stderr or created.stdout).strip()[:600]}")
        info = _pr_view(work, agreed.branch)
        if info is None:
            raise common.StepFailed(f"the pull request of {agreed.branch} was created but cannot be read")
    elif info.get("isDraft") and not draft:
        ready = _gh(work, "pr", "ready", str(info["number"]))
        if ready.returncode != 0:
            raise common.StepFailed(f"gh pr ready: {(ready.stderr or ready.stdout).strip()[:600]}")
    state.update(pr=info["number"], pr_url=info["url"], pushed=_git(work, "rev-parse", "HEAD").strip())
    run.data["pr_url"] = info["url"]
    run.save()
    return {"pr": info["number"], "url": info["url"], "draft": draft, **({"jobs": sync_jobs} if sync_jobs else {})}


def _red_round(run: scheme.Run, what: str) -> list[dict[str, Any]]:
    """The one fix round red checks get: worker, the contract's commands, commit, push."""
    state = _state(run)
    if state.get("checks_fixed"):
        raise common.Stop(f"the pull request's checks are red again after one fix round:\n\n{what}")
    jobs = _finish_open_merge(run, _work(run))
    if not state.get("checks_fix_applied"):
        jobs += [_worker(run, "checks-fix", "The pull request's checks are red. Find the cause in their logs "
                                           f"(`gh run view --log-failed` reads them) and fix it.\n\n{what}\n")]
        state["checks_fix_applied"] = True
        run.save()
    jobs += _verify_until_green(run, "checks-verify")
    jobs += _commit(run, "checks-fix").get("jobs", [])
    _push(run)
    state.pop("checks_fix_applied", None)
    state["checks_fixed"] = True
    run.save()
    return jobs


def _stage_merge(work: Path, conflicted: list[str], owned: tuple[str, ...]) -> str:
    """Stages the resolved files and the owned paths; returns the conflict markers still in them."""
    _git(work, "add", "--", *conflicted, check=False)
    _stage_owned(work, owned)
    return _git(work, "grep", "-n", "-E", "^(<<<<<<<|>>>>>>>) ", "--", *conflicted, check=False).strip()


def _finish_merge(run: scheme.Run, work: Path, before: str, base: str, conflicted: list[str]) -> list[dict[str, Any]]:
    """Commits the merge the worker resolved, with the repository's hooks; a hook that refuses gets
    one round of the worker. A merge that still fails stops the run with the tree as it is."""
    agreed, jobs = _contract(run), []
    for label in ("sync-conflicts-hooks", None):
        if not _merging(work) and _git(work, "rev-parse", "HEAD").strip() != before:
            return jobs
        markers = _stage_merge(work, conflicted, agreed.owned_paths)
        if markers:
            raise common.Stop(f"the merge of {base} could not be finished; conflict markers are left in {work}:\n\n{markers}")
        done = subprocess.run(["git", "-C", str(work), "commit", "--no-edit"], capture_output=True, text=True, check=False)
        if done.returncode == 0:
            return jobs
        output = _tail(done.stdout, done.stderr)
        if label is None:
            raise common.Stop(f"the merge of {base} could not be committed after one fix round; it is left in {work}:"
                              f"\n\n{output}")
        jobs.append(_worker(run, label, "git commit of the merge failed in the repository's hooks. Fix what they "
                                        f"report; never skip a hook, do not commit.\n\n```\n{output}\n```\n"))
    return jobs


def _finish_open_merge(run: scheme.Run, work: Path) -> list[dict[str, Any]]:
    """Finishes the merge a stopped sync left open, with the same marker check and hooks round;
    it is never merged again or undone."""
    if not _merging(work):
        return []
    state = _state(run)
    conflicted = state.get("sync_conflicted") or _git(work, "diff", "--name-only", "--cached", check=False).split()
    return _finish_merge(run, work, _git(work, "rev-parse", "HEAD").strip(), state.get("sync_base", "the base"),
                         conflicted)


def _finish_sync(run: scheme.Run, jobs: list[dict[str, Any]], push_after: bool) -> list[dict[str, Any]]:
    jobs += _verify_until_green(run, "sync-verify")
    jobs += _commit(run, "sync-fix").get("jobs", [])
    _state(run).pop("sync_verify_pending", None)
    run.save()
    if push_after:
        _push(run)
    return jobs


def _sync(run: scheme.Run, reason: str, *, push_after: bool = True) -> list[dict[str, Any]]:
    """Merges the base into the branch, runs the contract's checks and optionally pushes. Conflicts
    go to the worker, which may decline them; a merge that still fails stops the run."""
    work, agreed, state = _work(run), _contract(run), _state(run)
    if state.get("sync_verify_pending"):
        return _finish_sync(run, [], push_after)
    start = _git(work, "rev-parse", "HEAD").strip()
    jobs = _finish_open_merge(run, work)
    _catch_up(run, work, agreed.branch)
    base = f"origin/{_base_branch(agreed.base)}"
    fetched = subprocess.run(["git", "-C", str(work), "fetch", "--quiet", "origin", _base_branch(agreed.base)],
                             capture_output=True, text=True, check=False)
    if fetched.returncode != 0:
        raise common.Stop(f"git fetch of {base} failed:\n\n{_tail(fetched.stdout, fetched.stderr)}")
    before = _git(work, "rev-parse", "HEAD").strip()
    done = subprocess.run(["git", "-C", str(work), "merge", "--no-edit", base],
                          capture_output=True, text=True, check=False)
    if done.returncode != 0:
        conflicted = _git(work, "diff", "--name-only", "--diff-filter=U", check=False).split()
        if not conflicted:
            subprocess.run(["git", "-C", str(work), "merge", "--abort"], capture_output=True, check=False)
            raise common.Stop(f"merging {base} failed:\n\n{_tail(done.stdout, done.stderr)}")
        state.update(sync_base=base, sync_conflicted=conflicted)
        run.save()
        try:
            jobs.append(_worker(run, "sync-conflicts",
                                f"{base} was merged into the branch ({reason}) and these files conflict. "
                                "Resolve the conflict markers so that both sides' intent holds; do not commit. "
                                "When a conflict cannot be resolved safely, do not guess: change nothing and answer "
                                "`blocked` with what makes it unsafe.\n\n"
                                + "\n".join(f"- {path}" for path in conflicted) + "\n"))
        except common.Stop as stop:
            if stop.status != "blocked":
                raise common.Stop(f"the merge of {base} is left open in {work}: {stop.question}") from stop
            subprocess.run(["git", "-C", str(work), "merge", "--abort"], capture_output=True, check=False)
            raise common.Stop(f"the merge of {base} was not resolved, so it was undone: {stop.question}") from stop
        except common.StepFailed as error:
            raise common.Stop(f"the merge of {base} is left open in {work}: {error}") from error
        jobs += _finish_merge(run, work, before, base, conflicted)
    head = _git(work, "rev-parse", "HEAD").strip()
    unpushed = _git(work, "rev-list", "--count", f"refs/remotes/origin/{agreed.branch}..HEAD", check=False).strip()
    if head == start and (not push_after or unpushed == "0"):
        return jobs
    state["sync_verify_pending"] = True
    run.save()
    return _finish_sync(run, jobs, push_after)


def _poll(run: scheme.Run, work: Path, pr: int) -> dict[str, Any]:
    jobs: list[dict[str, Any]] = []
    deadline, empty = time.monotonic() + DEADLINE_MINUTES * 60, 0
    for polls in range(1, MAX_POLLS + 1):
        done = _gh(work, "pr", "checks", str(pr), "--json", "name,state,bucket,link")
        try:
            items = json.loads(done.stdout or "[]")
        except ValueError:
            items = []
        red = [item for item in items if item.get("bucket") in RED_BUCKETS]
        if red:
            jobs += _red_round(run, "\n".join(f"- {item['name']}: {item.get('state')} {item.get('link', '')}" for item in red))
        elif items and all(item.get("bucket") not in ("pending", None) for item in items):
            return {"polls": polls, "checks": len(items), "jobs": jobs}
        elif not items:
            empty += 1
            if empty >= EMPTY_POLLS:
                run.mark("The pull request reported no checks.")
                return {"polls": polls, "checks": 0, "jobs": jobs}
        if time.monotonic() >= deadline:
            break
        sleep(POLL_SECONDS)
    raise common.Stop(f"the pull request's checks did not finish within {DEADLINE_MINUTES} minutes and {MAX_POLLS} polls")


def _check_decision(path: Path) -> None:
    value = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("decision") not in DECISIONS or not str(value.get("reason") or "").strip():
        raise ValueError(f"write {{decision: {' | '.join(DECISIONS)}, reason: \"<one line>\"}}")


def _wait_command(run: scheme.Run, work: Path, argv: tuple[str, ...], index: int) -> Path:
    output = run.dir / CHECKS_DIR / f"wait-{index}.txt"
    if output.is_file():
        return output
    output.parent.mkdir(parents=True, exist_ok=True)
    state, agreed = _state(run), _contract(run)
    pr = state.get("pr")
    head = str(state.get("pushed") or _git(work, "rev-parse", "HEAD", check=False).strip())
    resolved = [
        arg.replace("{branch}", agreed.branch)
           .replace("{head}", head)
           .replace("{pr}", str(pr) if pr is not None else "{pr}")
        for arg in argv
    ]
    env = {
        **os.environ,
        "AGENT_DEV_BRANCH": agreed.branch,
        **({"AGENT_DEV_PR": str(pr)} if pr is not None else {}),
        **({"AGENT_DEV_HEAD": head} if head else {}),
    }
    try:
        done = subprocess.run(resolved, cwd=work, env=env, capture_output=True, text=True,
                              timeout=DEADLINE_MINUTES * 60, check=False)
        code, text = str(done.returncode), _tail(done.stdout, done.stderr, OUTPUT_TAIL * 2)
    except (OSError, subprocess.TimeoutExpired) as error:
        code, text = "not run", str(error)[-OUTPUT_TAIL * 2:]
    output.write_text(f"$ {shlex.join(resolved)}\nexit {code}\n\n{text}\n", encoding="utf-8")
    return output


def _wait_with_command(run: scheme.Run, work: Path, argv: tuple[str, ...]) -> dict[str, Any]:
    state, jobs, turns = _state(run), [], []
    while True:
        answers = len(run.data.get("answers") or [])
        if answers > state.get("wait_answers", 0):
            state.update(real_waits=0, wait_answers=answers)
            run.save()
        if state.get("real_waits", 0) >= MAX_WAIT_EXITS:
            state["wait_answers"] = answers
            run.save()
            raise common.Stop(f"the repository's wait command waited {MAX_WAIT_EXITS} times without settling")
        index = state.get("wait_exits", 0) + 1
        output = _wait_command(run, work, argv, index)
        decision_file = run.dir / CHECKS_DIR / f"decision-{index}.yaml"
        turns += scheme.ask_chat(run, run.scheme.root / "steps" / "checks.md", decision_file,
                                 [output, run.dir / CONTRACT_FILE, run.dir / "ticket.md"], _check_decision)
        decision = yaml.safe_load(decision_file.read_text(encoding="utf-8"))
        if decision["decision"] == "done":
            state["wait_exits"] = index
            run.save()
            return {"wait_exits": index, "jobs": jobs, "turns": turns}
        if decision["decision"] == "stop":
            state["wait_exits"] = index
            run.save()
            raise common.Stop(str(decision["reason"]))
        if decision["decision"] == "fix":
            jobs += _red_round(run, f"{decision['reason']}\n\nThe wait command's output: {output}")
        elif decision["decision"] == "sync":
            jobs += _sync(run, str(decision["reason"]))
        elif decision["decision"] == "wait":
            state["real_waits"] = state.get("real_waits", 0) + 1
        state["wait_exits"] = index
        run.save()


def checks(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    agreed, state, work = _contract(run), _state(run), _work(run)
    if agreed.wait:
        return _wait_with_command(run, work, agreed.wait)
    return _poll(run, work, state["pr"])


def _check_report(run: scheme.Run) -> None:
    report = (run.dir / scheme.REPORT_FILE).read_text(encoding="utf-8")
    missing = [name for name in REPORT_SECTIONS if f"### {name}" not in report]
    if missing:
        raise ValueError(f"the report has no section {', '.join(missing)}; keep every section, `none` when empty")
    common.check_no_disposable_links(
        report, run.dir, (WORK_DIR, *(f"{folder}/{steps_review.CHECKOUT_DIR}" for folder in (*REVIEW_DIRS, RECHECK_DIR)))
    )
    partial = [folder for folder in (*REVIEW_DIRS, RECHECK_DIR) if (run.dir / folder / scheme.RUN_FILE).exists()
               and wctx.load_yaml_mapping(run.dir / folder / scheme.RUN_FILE).get("partial_review")]
    details = report.partition("### Details")[2].partition("\n### ")[0]
    if partial and "partial review" not in details.lower():
        raise ValueError(f"the review in {', '.join(partial)} stopped at its context limit: say `partial review: not read "
                         "<what>` in Details")


def _review_files(run: scheme.Run) -> list[Path]:
    return [run.dir / folder / name for folder in (*REVIEW_DIRS, RECHECK_DIR)
            for name in (scheme.REPORT_FILE, steps_review.FINDINGS_FILE)]


CONDITIONS = {"fresh_scope": lambda run: bool(_state(run).get("fresh_scope")), "visible_change": _visible_change}
STEPS = {"context": context, "verify": verify, "commit": commit, "fix": fix, "recheck": recheck, "push": push,
         "checks": checks}
AGENTS = {"plan": plan, "implement": implement}
VALIDATORS = {"contract": _check_contract, "closeout": _check_report}
CHAT_FILES = {
    "contract": lambda run: [run.dir / "ticket.md", run.dir / "scope.md", run.dir / "plan.md", *_criteria_files()],
    "evidence": lambda run: [run.dir / "ticket.md", run.dir / CONTRACT_FILE, run.dir / scheme.RUN_FILE],
    "closeout": lambda run: [run.dir / "ticket.md", run.dir / CONTRACT_FILE, run.dir / "plan.md",
                             *(run.dir / f"{name}.md" for name in ("verify", "fix", "fix-verify", "recheck-verify",
                                                                   "sync-verify", "checks-verify", "evidence")),
                             run.dir / SETUP_FILE,
                             *_review_files(run), run.dir / CHECKS_DIR, run.dir / scheme.RUN_FILE,
                             run.scheme.root / "SKILL.md"],
}


def stop_report(run: scheme.Run, status: str, text: str) -> str:
    state = _state(run)
    stat = ""
    if state.get("work") and Path(state["work"]).is_dir():
        stat = _git(state["work"], "diff", "--stat", f"{state['base']}...HEAD", check=False).strip()
    question = text if status == "needs_user_input" else "none"
    sections = {
        "What changed": f"```\n{stat}\n```" if stat else "nothing was committed",
        "How to see it": "none",
        "Needs from you": question,
        "Follow-ups": "none",
        "Final review": "- **Verdict:** the run ended before its report.\n- **Fixed after the first review:** none\n"
                        "- **Not fixed:** none",
        "Not checked": "none",
        "Accepted risks": "none",
        "State": f"The run ended as {status}" + (f": {text}" if question == "none" and text else "") + ". "
                 f"Worktree {state.get('work') or 'not made'}; pull request {state.get('pr_url') or 'none'}. "
                 f"Continue with `{PROG} next {run.dir}`.",
        "Details": f"```\n{scheme.status_text(run)}\n```",
        "Suggestions": "none",
    }
    return "\n".join(f"### {name}\n\n{body}\n" for name, body in sections.items())


def _copy_report(run: scheme.Run) -> None:
    report = Path(run.data.get("report_path") or "")
    if not report.is_file():
        return
    try:
        folder = wctx.ensure_reports_dir(_state(run).get("repo") or run.workspace, prefer_main_checkout=True)
    except (OSError, ValueError) as error:
        run.warn([f"the report was not copied to .agent-reports: {error}"])
        return
    name = run.data.get("ticket") or wctx.safe_slug(run.dir.name, "develop", 28)
    copy = common.unique_path(folder, f"{wctx.utc_now()[:10]}-{str(name).lower()}-develop")
    shutil.copyfile(report, copy)
    _state(run)["report_copy"] = str(copy)
    run.data["report_copy"] = str(copy)


def finish(run: scheme.Run, status: str) -> None:
    common.ticket_release(run.data.get("ticket"), f"develop {status}", run.data.get("chat_id") or "")
    if status == "completed":
        _copy_report(run)
    state = _state(run)
    work = Path(state.get("work") or "")
    if status == "completed" and work == run.dir / WORK_DIR and work.is_dir():
        _git(state["repo"], "worktree", "remove", "--force", str(work), check=False)
        state.pop("work", None)


def promoted(run: scheme.Run, draft: str) -> None:
    for name in (*REVIEW_DIRS, RECHECK_DIR, CHECKS_DIR):
        folder = run.dir / name
        if folder.is_dir():
            folder.rename(common.unique_path(run.dir, f"{name}-{draft}", ""))
    path = run.dir / CONTRACT_FILE
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["pr"]["draft"] = False
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    state = _state(run)
    for key in ("checks_fixed", "checks_fix_applied", "wait_exits", "real_waits", "wait_answers",
                "reviewed_head", "fix_applied", "recheck", "sync_verify_pending", "report_copy"):
        state.pop(key, None)


def launch(args: argparse.Namespace) -> int | None:
    for name in ("request_file", "notes_file"):
        value = getattr(args, name, None)
        if value:
            setattr(args, name, str(Path(value).expanduser().resolve()))
    return None
