"""The work of one develop-task run in its worktree: the contract it follows, the worker's turns,
the contract's commands, commits, and the target branch merged in.

The steps of `steps_develop.py` and the review and check of a fix in `develop_fix.py` stand on this.
"""

from __future__ import annotations

import contextlib
import difflib
import fnmatch
import hashlib
import json
import os
import posixpath
import shlex
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import contract as C
import run_manifest
import scheme
import steps_common as common
import steps_review
import verified_checks
import workflow_context as wctx
from task_context import read, saved_ticket_part, scope_part

JOBS_DIR = "jobs"
WORK_DIR = "worktree"
CONTRACT_FILE = "contract.yaml"
SCOPE_FILE = "scope.md"
SCOPE_SNAPSHOT = ".scope-baseline.md"
SCOPE_APPROVAL_WORD = "approve-scope"
SCOPE_DIFF_LIMIT = 2000
TICKET_TEXT_FILE = "ticket-text.md"
WORKER_REQUEST_FILE = "worker-request.md"
SETUP_FILE = "setup.md"
VERIFY_ROUNDS = 2
COMMAND_TIMEOUT_SECONDS = 1800
OUTPUT_TAIL = 6000
MEDIA_FRAMES_DIR = "media-frames"
SCOPE_CHANGES = "## Changed in its modules since this Scope was written"
MAX_CHANGED_FILES = 200
REASON_LIMIT = 4000
NOT_REPRODUCED = "not reproduced"
REMARKS_RULE = (
    "The remarks of a reviewer are in the reviewer's own words. What they say goes wrong is what to look at; a fix "
    "they suggest is advice, not an order. Reproduce a remark before you change code for it: run the check it names, "
    f"or write one. When it does not reproduce, change nothing for it and answer `{NOT_REPRODUCED}` with the command "
    "you ran and its output; that answer is checked. Fix the cause where it is, with the code that is already there. "
    "A fix adds no new mechanism, such as a flag, a cache, a retry or a layer: when only that would help, stop with "
    "`replan_required` and say why."
)


def state_of(run: scheme.Run) -> dict[str, Any]:
    return run.data.setdefault("develop", {})


def work_dir(run: scheme.Run) -> str:
    work = state_of(run).get("work")
    return str(work) if work and Path(work).is_dir() else run.workspace


def git(cwd: str | Path, *args: str, check: bool = True) -> str:
    return steps_review._git(cwd, *args, check=check)


def contract_of(run: scheme.Run) -> C.Contract:
    try:
        return C.load(run.dir / CONTRACT_FILE, Path(state_of(run)["repo"]))
    except C.ContractError as error:
        raise common.StepFailed(f"the contract: {error}") from error


def has_scope(run: scheme.Run) -> bool:
    return (run.dir / SCOPE_FILE).is_file()


def is_ancestor(work: str | Path, older: str, newer: str) -> bool:
    return subprocess.run(["git", "-C", str(work), "merge-base", "--is-ancestor", older, newer],
                          capture_output=True, check=False).returncode == 0


def head_of(work: str | Path) -> str:
    return git(work, "rev-parse", "HEAD").strip()


def target_ref(run: scheme.Run) -> str:
    """The branch the pull request goes to, as origin has it."""
    return f"origin/{base_branch(contract_of(run).base)}"


def _branch_worktree(repo: str, branch: str) -> str | None:
    current = ""
    for line in git(repo, "worktree", "list", "--porcelain", check=False).splitlines():
        if line.startswith("worktree "):
            current = line.removeprefix("worktree ").strip()
        elif line == f"branch refs/heads/{branch}" and current:
            return current
    return None


def worktree(run: scheme.Run) -> Path:
    """Where the worker writes: the workspace when it is on the contract's branch, else a
    worktree of the run."""
    state, agreed = state_of(run), contract_of(run)
    repo = state["repo"]
    if state.get("work") and Path(state["work"]).is_dir():
        work = Path(state["work"])
    elif git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == agreed.branch:
        work = Path(repo)
    else:
        work = run.dir / WORK_DIR
        for name in (agreed.branch, base_branch(agreed.base)):
            git(repo, "fetch", "--quiet", "origin", name, check=False)
        other = _branch_worktree(repo, agreed.branch)
        if other:
            remote = f"refs/remotes/origin/{agreed.branch}"
            start = (f"origin/{agreed.branch}" if git(repo, "rev-parse", "--verify", "--quiet", remote, check=False).strip()
                     else f"refs/heads/{agreed.branch}")
            git(repo, "worktree", "add", "--detach", str(work), start)
            run.warn([f"{agreed.branch} is checked out in {other}; working on a detached HEAD and pushing to origin/{agreed.branch}"])
        elif git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{agreed.branch}", check=False).strip():
            git(repo, "worktree", "add", str(work), agreed.branch)
        elif git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{agreed.branch}", check=False).strip():
            git(repo, "worktree", "add", "-b", agreed.branch, str(work), f"origin/{agreed.branch}")
        else:
            git(repo, "worktree", "add", "-b", agreed.branch, str(work), agreed.base)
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
        catch_up(run, work, agreed.branch)
    needs_setup = (
        work != Path(repo)
        or ((work / "package.json").is_file() and not (work / "node_modules").is_dir())
        or ((work / ".husky").is_dir() and not (work / ".husky" / "_").is_dir())
    )
    if agreed.setup and not state.get("set_up") and needs_setup:
        ok, text = run_command(work, C.Command("setup", ".", agreed.setup))
        (run.dir / SETUP_FILE).write_text(text + "\n", encoding="utf-8")
        state["set_up"] = True
        run.save()
        if not ok:
            run.warn([f"the contract's setup command failed; see {run.dir / SETUP_FILE}"])
    return work


def manifest_of(run: scheme.Run, work: Path) -> Path:
    state = state_of(run)
    known = Path(state.get("manifest") or "")
    if known.is_file() and Path(wctx.load_yaml_mapping(known)["run"]["workspace"]) == work.resolve():
        return known
    path = run_manifest.init_manifest(str(work))
    state["manifest"] = str(path)
    run.save()
    return path


def _worker_job(run: scheme.Run) -> common.Job:
    return run.job(next(step for step in run.scheme.steps if step.name == "implement"))


def answer_path(run: scheme.Run, name: str) -> Path:
    """What the worker answered in the turn `name`, whole."""
    return run.dir / JOBS_DIR / f"{name}-answer.md"


def _report_of(summary: dict[str, Any]) -> str:
    """The worker's summary and its report, from the job's own file: the copy in the summary may be cut."""
    report = read(summary.get("report_path")) or str(summary.get("report") or "").strip()
    said = str(summary.get("summary") or "").strip()
    return "\n\n".join(dict.fromkeys(filter(None, (said, report))))


def _worker_question(summary: dict[str, Any]) -> str:
    said = _report_of(summary)
    # The runner's status for both is `blocked`; the worker names `replan_required` in its own words.
    lead = ("The worker stopped before finishing: the Scope or the contract does not hold as written, and changing it "
            "is your decision. Its reason:" if "replan_required" in said else "The worker is blocked. Its reason:")
    return f"{lead}\n\n{_clip(said, REASON_LIMIT) or 'it gave none'}"


def criteria_files() -> list[Path]:
    root = scheme.load("review-task").root / "criteria"
    return [root / name for name in steps_review.CRITERIA]


def scope_hash(run: scheme.Run) -> str:
    path = run.dir / SCOPE_FILE
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def record_scope_hash(run: scheme.Run) -> None:
    path = run.dir / SCOPE_FILE
    if not path.is_file():
        return
    state = state_of(run)
    state["scope_hash"] = scope_hash(run)
    (run.dir / SCOPE_SNAPSHOT).write_bytes(path.read_bytes())
    run.save()


def _step_done(run: scheme.Run, name: str) -> bool:
    found = next(((i, s) for i, s in enumerate(run.scheme.steps) if s.name == name), None)
    return bool(found and scheme.record_of(run, *found).get("status") in ("done", "skipped"))


def _scope_locked(run: scheme.Run) -> bool:
    return bool(state_of(run).get("scope_exists")) or _step_done(run, "scope")


def scope_changed(run: scheme.Run) -> bool:
    expected = state_of(run).get("scope_hash")
    return bool(expected) and _scope_locked(run) and scope_hash(run) != expected


def _scope_diff(run: scheme.Run) -> tuple[str, str]:
    baseline, current = run.dir / SCOPE_SNAPSHOT, run.dir / SCOPE_FILE
    if not current.is_file():
        return "scope.md was removed.", ""
    if not baseline.is_file():
        return f"scope.md hash changed ({str(state_of(run).get('scope_hash') or '')[:12]} -> {scope_hash(run)[:12]}).", ""
    diff = "\n".join(difflib.unified_diff(
        baseline.read_text(encoding="utf-8").splitlines(), current.read_text(encoding="utf-8").splitlines(),
        fromfile="scope.md (before)", tofile="scope.md (now)", n=1, lineterm="",
    ))
    if not diff:
        return "scope.md changed.", ""
    if len(diff) <= SCOPE_DIFF_LIMIT:
        return diff, ""
    cut = len(diff) - SCOPE_DIFF_LIMIT
    note = (f"The diff above was cut by {cut} characters. Compare the full files before approving: "
            f"{baseline} and {current}.\n\n")
    return diff[:SCOPE_DIFF_LIMIT], note


def check_scope_unchanged(run: scheme.Run) -> None:
    """Stop with a question to the developer if scope.md changed without their approval."""
    state = state_of(run)
    expected = state.get("scope_hash")
    if not expected or not _scope_locked(run):
        return
    current = scope_hash(run)
    if current == expected:
        if state.pop("scope_change_pending", None) is not None:
            run.save()
        return
    state["scope_change_pending"] = {"hash": current}
    run.save()
    diff, cut_note = _scope_diff(run)
    raise common.Stop(
        "scope.md changed without the developer's approval:\n\n"
        f"```diff\n{diff}\n```\n\n"
        f"{cut_note}"
        f"Ask the developer whether to approve this Scope change. If they agree, continue with "
        f"`--answer \"{SCOPE_APPROVAL_WORD}: <their reply>\"` (the first word must be `{SCOPE_APPROVAL_WORD}`); "
        f"otherwise restore {SCOPE_FILE} from {SCOPE_SNAPSHOT} and continue."
    )


def scope_changes(run: scheme.Run, work: Path) -> None:
    """Adds to the run's Scope what changed in its modules since it was written; the Scope itself stays whole."""
    path = run.dir / SCOPE_FILE
    if not path.is_file():
        return
    check_scope_unchanged(run)
    text = path.read_text(encoding="utf-8").partition(f"\n{SCOPE_CHANGES}")[0].rstrip()
    found = wctx.scope_changes(work, text, target_ref(run))
    files = found["changed_files"]
    lines = [f"- {name}" for name in files[:MAX_CHANGED_FILES]]
    if len(files) > len(lines):
        lines.append(f"- and {len(files) - len(lines)} more")
    if found["note"]:
        lines.append(f"Not compared: {found['note']}.")
    path.write_text("\n\n".join([text, SCOPE_CHANGES, "\n".join(lines) or "Nothing."]) + "\n", encoding="utf-8")
    record_scope_hash(run)


def _media_section(run: scheme.Run) -> str:
    """The ticket's media for the worker to open; a video is given as its frames, cut once for all turns."""
    state, files, lines = state_of(run), contract_of(run).media, []
    known = state.get("media") or {}
    if known.get("files") == [str(path) for path in files]:
        return str(known["text"])
    for number, path in enumerate(files, 1):
        if path.suffix.lower() not in common.VIDEO_SUFFIXES:
            lines.append(f"- {path}")
            continue
        frames, reason = common.video_frames(path, run.dir / MEDIA_FRAMES_DIR / f"{number}-{path.stem}")
        if not frames:
            lines.append(f"- {path}: the video could not be split into frames ({reason})")
            continue
        lines.append(f"- {path}, as frames:")
        lines += [f"  - {frame} ({seconds:.1f} s)" for frame, seconds in frames]
    text = "## Ticket media\n\nOpen each file and match it.\n\n" + "\n".join(lines) if lines else ""
    state["media"] = {"files": [str(path) for path in files], "text": text}
    run.save()
    return text


def worker_packet(run: scheme.Run) -> str:
    """What every worker session starts from: the step's text, the request, the ticket word for word, the Scope whole
    with what changed in its modules, the contract, how to treat remarks, the media and the criteria."""
    check_scope_unchanged(run)
    if SCOPE_CHANGES not in read(run.dir / SCOPE_FILE):
        # A conflict in the first merge of the target branch comes before `prepare` adds them.
        scope_changes(run, worktree(run))
    ticket, scope, draft = read(run.dir / TICKET_TEXT_FILE), read(run.dir / SCOPE_FILE), run.size == "draft"
    return "\n\n".join(filter(None, [
        read(_worker_job(run).text),
        "Draft PoC mode: build the quickest working prototype that meets the contract's criteria; "
        "do not write new tests unless the contract explicitly asks for them." if draft else "",
        read(run.dir / WORKER_REQUEST_FILE), saved_ticket_part(ticket) if ticket else "", scope_part(scope) if scope else "",
        f"## The contract\n\n```yaml\n{read(run.dir / CONTRACT_FILE)}\n```",
        f"## Remarks of a reviewer\n\nWhen the request or the ticket holds some:\n\n{REMARKS_RULE}",
        _media_section(run),
        *(read(path) for path in criteria_files() if not (draft and path.name == "tests.md"))]))


def _session_task(run: scheme.Run) -> str:
    return (f"{worker_packet(run)}\n\n# This turn\n\nThe work above was begun in a session you do not see; what it wrote "
            "is in the worktree. Everything above still binds you. What to do now:")


def worker_turn(run: scheme.Run, name: str, text: str, *, holds_task: bool = False) -> dict[str, Any]:
    """One turn of the run's worker session; the session goes on from the last turn. One that starts fresh
    gets the task before `text`, unless `text` `holds_task` already."""
    state, work = state_of(run), worktree(run)
    job = _worker_job(run)
    if common.answers_text(run):
        text = f"{text}\n\n{common.answers_text(run)}"
    summary = common.dispatch_worker(run.dir / JOBS_DIR, job, name, text, manifest=manifest_of(run, work),
                                     resume_job=state.get("worker_job"), read_dirs=[str(run.dir)],
                                     session_task="" if holds_task else _session_task(run))
    scheme._check_stopping()
    run.warn(common.warnings_of([summary]))
    answer_path(run, name).parent.mkdir(parents=True, exist_ok=True)
    answer_path(run, name).write_text(_report_of(summary) + "\n", encoding="utf-8")
    if summary.get("code") == 0 and summary.get("execution_status") == "completed":
        state["worker_job"] = summary.get("job")
        run.save()
        return common.job_record(summary)
    said = summary.get("summary") or (summary.get("error") or {}).get("message") or summary.get("report") or ""
    if summary.get("execution_status") == "blocked":
        raise common.Stop(_worker_question(summary), "blocked")
    if common.stops_run(summary):
        raise common.Stop(f"the worker stopped ({summary.get('execution_status')}): {str(said).strip()[:1500]}",
                          str(summary.get("execution_status")))
    raise common.StepFailed(f"the worker failed ({summary.get('execution_status') or 'not run'}): {str(said).strip()[:600]}")


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = limit // 3
    return f"{text[:head]}\n... [truncated {len(text) - limit} chars] ...\n{text[-(limit - head):]}"


def tail(stdout: str, stderr: str, limit: int = OUTPUT_TAIL) -> str:
    out, err = stdout.strip(), stderr.strip()
    if out and err:
        return f"stdout:\n{_clip(out, limit)}\n\nstderr:\n{_clip(err, limit)}"
    return _clip(out or err, limit)


_VERIFY_RAW = threading.local()


def run_command(work: Path, command: C.Command) -> tuple[bool, str]:
    cwd = work / command.cwd
    try:
        done = subprocess.run(list(command.argv), cwd=cwd, env=common.command_env(), capture_output=True, text=True,
                              timeout=COMMAND_TIMEOUT_SECONDS, check=False)
        ok, code, raw, output = done.returncode == 0, str(done.returncode), done.stdout + done.stderr, tail(done.stdout, done.stderr)
    except (OSError, subprocess.TimeoutExpired) as error:
        ok, code, raw, output = False, "not run", str(error), _clip(str(error), OUTPUT_TAIL)
    capture = getattr(_VERIFY_RAW, "capture", None)
    if capture is not None:
        capture.append((code, raw))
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


def run_verify(run: scheme.Run, label: str) -> list[str]:
    """Runs the contract's commands into `<label>.md`; returns the names that failed."""
    work, agreed = worktree(run), contract_of(run)
    clean_before = verified_checks.is_clean_tree(work)
    identity = verified_checks.commit_identity(work) if clean_before else None
    failed, parts, raw_results = [], [f"# {label}"], []
    for command in agreed.verify:
        scheme._check_stopping()
        captured: list[tuple[str, str]] = []
        _VERIFY_RAW.capture = captured
        try:
            ok, text = run_command(work, command)
        finally:
            _VERIFY_RAW.capture = None
        scheme._check_stopping()
        parts.append(text)
        if not ok:
            failed.append(command.name)
        code, output = captured[-1] if captured else ("0" if ok else "1", text)
        raw_results.append({"name": command.name, "code": code, "output": output})
    (run.dir / f"{label}.md").write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    if not failed and clean_before and identity is not None:
        verified_checks.record_worktree_verify(
            run.dir / verified_checks.VERIFY_RESULTS_FILE,
            work,
            identity=identity,
            commands=[command.as_check() for command in agreed.verify],
            setup=agreed.setup,
            source=label,
            source_run=str(run.dir),
            results=raw_results,
        )
    return failed


def verify_until_green(run: scheme.Run, label: str) -> list[dict[str, Any]]:
    work, jobs = worktree(run), []
    for round_number in range(VERIFY_ROUNDS + 1):
        failed = run_verify(run, label)
        if not failed:
            return jobs
        if round_number == VERIFY_ROUNDS:
            raise common.Stop(f"the contract's checks still fail after {VERIFY_ROUNDS} rounds of fixes: "
                              f"{', '.join(failed)}. The output is in {run.dir / f'{label}.md'}.")
        output = read(run.dir / f"{label}.md")
        before = _worktree_digest(work)
        jobs.append(worker_turn(run, f"{label}-fix-{round_number + 1}",
                            "The contract's checks failed. Fix the code so that they pass; do not weaken the checks.\n\n"
                            f"The contract is {run.dir / CONTRACT_FILE}.\n\n{output}\n"))
        if _worktree_digest(work) == before:
            raise common.Stop(f"the contract's checks failed and the worker made no changes: {', '.join(failed)}. "
                              f"The output is in {run.dir / f'{label}.md'}.")
    return jobs


def _stage_owned(work: Path, owned: tuple[str, ...]) -> bool:
    """Stages the changes under the contract's owned paths only, so that what the checks
    leave behind, such as `__pycache__`, stays out of the commit. True when something is staged."""
    for path in owned:
        git(work, "add", "-A", "--", path, check=False)
    diff = ["git", "-C", str(work), "diff", "--cached", "--quiet"]
    if owned and not merging(work):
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
    tokens = git(work, "status", "--porcelain", "-z").split("\0")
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
    owned = contract_of(run).owned_paths
    in_merge = merging(work)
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
        index_staged = not in_merge and xy[0] != " "
        if outside and (worktree_modified or index_staged):
            tracked.append(display)
    if untracked:
        run.mark(f"Left uncommitted, outside owned_paths, in {work}:\n" + "\n".join(untracked))
    if tracked:
        if unstage and not in_merge:
            git(work, "reset", "--quiet", "--", *owned, check=False)
        raise common.Stop(
            f"tracked or staged files outside owned_paths in {work} were modified and not committed, so nothing was pushed. "
            f"Add them to owned_paths in {run.dir / CONTRACT_FILE} or revert/unstage them:\n\n" + "\n".join(tracked)
        )


def commit_owned(run: scheme.Run, label: str) -> dict[str, Any]:
    """Commits with the repository's hooks; a hook that refuses gets one round of the worker.
    A merge a stopped sync left open is finished first, never committed as it is."""
    work, agreed, state = worktree(run), contract_of(run), state_of(run)
    merged = finish_open_merge(run, work)
    staged = _stage_owned(work, agreed.owned_paths)
    _check_unowned(run, work)
    jobs: list[dict[str, Any]] = merged
    if not staged:
        return {"commit": None, "jobs": jobs}
    done = _git_commit(work, agreed.commit_message)
    if done.returncode != 0:
        output = tail(done.stdout, done.stderr)
        jobs.append(worker_turn(run, f"{label}-hooks", "git commit failed in the repository's hooks. Fix what they "
                                                   f"report; never skip a hook.\n\n```\n{output}\n```\n"))
        _stage_owned(work, agreed.owned_paths)
        _check_unowned(run, work)
        done = _git_commit(work, agreed.commit_message)
        if done.returncode != 0:
            raise common.Stop("git commit failed in the repository's hooks after one fix round:\n\n"
                              + tail(done.stdout, done.stderr))
    left = git(work, "status", "--porcelain", "--untracked-files=no").strip()
    if left:
        raise common.Stop(f"tracked files in {work} remain modified and not committed, so nothing was pushed:\n\n{left}")
    head = git(work, "rev-parse", "HEAD").strip()
    state.setdefault("commits", []).append(head)
    run.save()
    return {"commit": head, "jobs": jobs}


def base_branch(base: str) -> str:
    return base.removeprefix("origin/")


def gh(work: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["gh", *args], cwd=work, capture_output=True, text=True, check=False, timeout=120)
    except (OSError, subprocess.SubprocessError) as error:
        raise common.StepFailed(f"gh {args[0]} {args[1] if len(args) > 1 else ''}: {error}") from error


def pr_view(work: Path, branch: str) -> dict[str, Any] | None:
    done = gh(work, "pr", "view", branch, "--json", "number,url,isDraft,state,headRefOid")
    if done.returncode != 0:
        return None
    info = json.loads(done.stdout or "{}")
    return info if info.get("state") == "OPEN" else None


def merging(work: Path) -> bool:
    return bool(git(work, "rev-parse", "--verify", "--quiet", "MERGE_HEAD", check=False).strip())


def _git_dir(work: Path) -> Path:
    return Path(git(work, "rev-parse", "--path-format=absolute", "--git-dir").strip())


def _merge_clean(work: Path, ref: str) -> subprocess.CompletedProcess[str]:
    """Merges `ref` with hooks on. When a clean merge fails because a hook expects `COMMIT_EDITMSG`
    while git only wrote `MERGE_MSG` in a fresh worktree, copy `MERGE_MSG`, abort, and retry once."""
    done = subprocess.run(["git", "-C", str(work), "merge", "--no-edit", "--autostash", ref],
                          capture_output=True, text=True, check=False)
    if done.returncode == 0 or git(work, "diff", "--name-only", "--diff-filter=U", check=False).strip():
        return done
    if "COMMIT_EDITMSG" not in (done.stdout or "") + (done.stderr or ""):
        return done
    gitdir = _git_dir(work)
    merge_msg, edit_msg = gitdir / "MERGE_MSG", gitdir / "COMMIT_EDITMSG"
    if not merge_msg.is_file() or edit_msg.exists():
        return done
    shutil.copyfile(merge_msg, edit_msg)
    subprocess.run(["git", "-C", str(work), "merge", "--abort"], capture_output=True, check=False)
    return subprocess.run(["git", "-C", str(work), "merge", "--no-edit", "--autostash", ref],
                          capture_output=True, text=True, check=False)


def catch_up(run: scheme.Run, work: Path, branch: str) -> None:
    """Brings the branch up to its origin: a fast-forward, or, when both moved, a rebase of the
    run's own commits, or a merge when they hold a merge commit that a rebase would flatten.
    Only a catch-up that conflicts stops the run; a merge in progress is left alone."""
    if merging(work):
        return
    git(work, "fetch", "--quiet", "origin", branch, check=False)
    remote = f"refs/remotes/origin/{branch}"
    if not git(work, "rev-parse", "--verify", "--quiet", remote, check=False).strip():
        return
    if git(work, "rev-parse", "HEAD").strip() == git(work, "rev-parse", remote).strip():
        return
    if subprocess.run(["git", "-C", str(work), "merge-base", "--is-ancestor", remote, "HEAD"], check=False).returncode == 0:
        return
    merge = bool(git(work, "rev-list", "--merges", f"{remote}..HEAD").strip())
    if merge:
        how = ["merge"]
        done = _merge_clean(work, remote)
    else:
        how = ["rebase", "--autostash", remote]
        done = subprocess.run(["git", "-C", str(work), *how], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        subprocess.run(["git", "-C", str(work), how[0], "--abort"], capture_output=True, check=False)
        raise common.Stop(f"{branch} moved on origin and the run's commits do not {how[0]} with it:\n\n"
                          f"{tail(done.stdout, done.stderr)}")
    run.warn([f"{branch} was brought up to origin/{branch} before the work went on"])


def _stage_merge(work: Path, conflicted: list[str], owned: tuple[str, ...]) -> str:
    """Stages the resolved files and the owned paths; returns the conflict markers still in them."""
    git(work, "add", "--", *conflicted, check=False)
    _stage_owned(work, owned)
    return git(work, "grep", "-n", "-E", "^(<<<<<<<|>>>>>>>) ", "--", *conflicted, check=False).strip()


def _finish_merge(run: scheme.Run, work: Path, before: str, base: str, conflicted: list[str]) -> list[dict[str, Any]]:
    """Commits the merge the worker resolved, with the repository's hooks; a hook that refuses gets
    one round of the worker. A merge that still fails stops the run with the tree as it is."""
    agreed, jobs = contract_of(run), []
    for label in ("sync-conflicts-hooks", None):
        if not merging(work) and git(work, "rev-parse", "HEAD").strip() != before:
            return jobs
        markers = _stage_merge(work, conflicted, agreed.owned_paths)
        if markers:
            raise common.Stop(f"the merge of {base} could not be finished; conflict markers are left in {work}:\n\n{markers}")
        done = subprocess.run(["git", "-C", str(work), "commit", "--no-edit"], capture_output=True, text=True, check=False)
        if done.returncode == 0:
            return jobs
        output = tail(done.stdout, done.stderr)
        if label is None:
            raise common.Stop(f"the merge of {base} could not be committed after one fix round; it is left in {work}:"
                              f"\n\n{output}")
        jobs.append(worker_turn(run, label, "git commit of the merge failed in the repository's hooks. Fix what they "
                                        f"report; never skip a hook, do not commit.\n\n```\n{output}\n```\n"))
    return jobs


def _note_resolved(state: dict[str, Any], before: str, conflicted: list[str]) -> None:
    """Keeps which files the worker resolves and the head before the merge, until a review has judged them."""
    state["resolved"] = list(dict.fromkeys([*(state.get("resolved") or []), *conflicted]))
    state.setdefault("resolved_from", before)


def merge_owed(run: scheme.Run, work: Path) -> bool:
    """Whether a merge of the target branch the worker took part in still has to be checked and reviewed. The state
    says so from before the worker resolves it until `_finish_sync` or the review of the change has judged it."""
    state = state_of(run)
    return bool(state.get("sync_verify_pending") or state.get("resolved_from") or merging(work))


def resolved_files(run: scheme.Run, work: Path) -> list[str]:
    """Every file the worker touched in the merges since `resolved_from`: those that conflicted, and those where the
    merge commit is not what git merges by itself, such as a repair of what the hooks refused."""
    state = state_of(run)
    before = state.get("resolved_from")
    if before:
        for merge in git(work, "rev-list", "--merges", "--first-parent", f"{before}..HEAD").split():
            _note_resolved(state, before, list(filter(None, git(
                work, "show", "--remerge-diff", "--format=", "--name-only", "-z", merge).strip("\n").split("\0"))))
        run.save()
    return list(state.get("resolved") or [])


def held_before_merge(run: scheme.Run, work: Path) -> str:
    """Shows a reviewer what the branch held in the resolved files: a change that a resolution lost is in no diff
    against the target."""
    files, before = resolved_files(run, work), state_of(run).get("resolved_from")
    if not files or not before:
        return ""
    target = git(work, "merge-base", target_ref(run), "HEAD").strip()
    fork, names = git(work, "merge-base", target_ref(run), before).strip(), shlex.join(files)
    return ("The target branch was merged into the work branch, and the author changed these files by hand to finish the "
            f"merge: {', '.join(files)}. The diff does not show a change that a resolution dropped. See what the branch held "
            f"before the merge with `git diff {fork} {before} -- {names}` and what is left of it with "
            f"`git diff {target} HEAD -- {names}`: what is gone or works differently, when the target's own change does "
            "not replace it, is a defect.")


def finish_open_merge(run: scheme.Run, work: Path) -> list[dict[str, Any]]:
    """Finishes the merge a stopped sync left open, with the same marker check and hooks round;
    it is never merged again or undone."""
    if not merging(work):
        return []
    state = state_of(run)
    conflicted = state.get("sync_conflicted") or git(work, "diff", "--name-only", "--cached", check=False).split()
    _note_resolved(state, head_of(work), conflicted)
    run.save()
    return _finish_merge(run, work, head_of(work), state.get("sync_base", "the base"), conflicted)


def merge_target(run: scheme.Run, work: Path, reason: str) -> list[dict[str, Any]]:
    """Merges the fresh target branch into the work branch. Conflicts go to the worker, which may
    decline them, and their files are kept in the state as `resolved`; a merge that still fails
    stops the run."""
    state, base = state_of(run), target_ref(run)
    fetched = subprocess.run(["git", "-C", str(work), "fetch", "--quiet", "origin", base_branch(base)],
                             capture_output=True, text=True, check=False)
    if fetched.returncode != 0:
        raise common.Stop(f"git fetch of {base} failed:\n\n{tail(fetched.stdout, fetched.stderr)}")
    if is_ancestor(work, base, "HEAD"):
        return []
    before = head_of(work)
    done = _merge_clean(work, base)
    if done.returncode == 0:
        return []
    conflicted = git(work, "diff", "--name-only", "--diff-filter=U", check=False).split()
    if not conflicted:
        subprocess.run(["git", "-C", str(work), "merge", "--abort"], capture_output=True, check=False)
        raise common.Stop(f"merging {base} failed:\n\n{tail(done.stdout, done.stderr)}")
    known = {key: state[key] for key in ("resolved", "resolved_from") if key in state}
    state.update(sync_base=base, sync_conflicted=conflicted)
    _note_resolved(state, before, conflicted)
    run.save()
    try:
        jobs = [worker_turn(run, "sync-conflicts",
                            f"{base} was merged into the branch ({reason}) and these files conflict. "
                            "Resolve the conflict markers so that both sides' intent holds; do not commit. "
                            "When a conflict cannot be resolved safely, do not guess: change nothing and answer "
                            "`blocked` with what makes it unsafe.\n\n"
                            + "\n".join(f"- {path}" for path in conflicted) + "\n")]
    except common.Stop as stop:
        if stop.status != "blocked":
            raise common.Stop(f"the merge of {base} is left open in {work}: {stop.question}") from stop
        subprocess.run(["git", "-C", str(work), "merge", "--abort"], capture_output=True, check=False)
        for key in ("resolved", "resolved_from"):
            state.pop(key, None)
        state.update(known)
        run.save()
        raise common.Stop(f"the merge of {base} was not resolved, so it was undone: {stop.question}") from stop
    except common.StepFailed as error:
        raise common.Stop(f"the merge of {base} is left open in {work}: {error}") from error
    return jobs + _finish_merge(run, work, before, base, conflicted)
