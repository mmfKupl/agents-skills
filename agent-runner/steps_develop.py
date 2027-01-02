"""The steps of develop-task: the request and its Scope, the chat's contract, the fresh target
branch, one worker session that writes and fixes the code, the contract's commands, the reviews
and one fix before the push, and the final check of the pushed head while the pull request's checks
run, which are waited for at zero tokens.

The chat has the Scope made when there is none, writes the contract and the report, and walks the
scenarios on the running change; everything else is Python. `develop_work` holds the work in the
worktree, `develop_fix` the reviews and the check of a fix, `develop_final` the rounds after the push.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

import yaml

import contract as C
import develop_final
import develop_fix
import evidence
import scheme
import stand_place
import steps_common as common
import steps_review
import task_context
import workflow_context as wctx
# The interpreter takes `nested_launches` and `work_dir` from this module.
from develop_fix import (
    FINAL_REVIEW_FILE, NOT_FIXED_FILE, REQUEST_FILE, entry, fix, is_production, nested_launches, open_at_stop, review_dirs,
    verdict_line,
)
from develop_work import (
    CONTRACT_FILE, OUTPUT_TAIL, SCOPE_APPROVAL_WORD, SCOPE_FILE, SCOPE_SNAPSHOT, SETUP_FILE, TICKET_TEXT_FILE, WORK_DIR,
    WORKER_REQUEST_FILE, base_branch, catch_up, check_scope_unchanged, commit_owned, contract_of, criteria_files,
    finish_open_merge, gh, git, has_scope, head_of, held_before_merge, is_ancestor, merge_owed, merge_target, pr_view,
    read, record_scope_hash, resolved_files, scope_changed, scope_changes, scope_hash, state_of, tail, target_ref,
    verify_until_green, work_dir, worker_packet, worker_turn, worktree,
)

PROG = "agent-dev"
REPORT_KIND = "develop"
CHAT_ACCESS = "full"
PROMOTE = ("draft", "verify")
BRAINSTORM_DIR = "brainstorm"
CHECKS_DIR = "checks"
POLL_SECONDS = 240
MAX_POLLS = 30
EMPTY_POLLS = 3
DEADLINE_MINUTES = 120
MAX_WAIT_EXITS = 6
DECISIONS = ("wait", "fix", "sync", "done", "stop")
RED_BUCKETS = ("fail", "cancel")
UI_EXTENSIONS = (".html", ".vue", ".svelte", ".tsx", ".jsx", ".css", ".scss", ".sass", ".less")
# Where in the tracker the chat found the Scope: a link, or words such as "the comment of Ada of 12 May in ABC-7".
SCOPE_SOURCE = re.compile(r"Scope-source:[ \t]*\S")
TRACKER_LINE = re.compile(r"^- \*\*Tracker:\*\*[ \t]*\S", re.M)
REPORT_SECTIONS = ("What changed", "How to see it", "Needs from you", "Follow-ups", "Final review",
                   "Not checked", "Accepted risks", "State", "Details", "Suggestions")
OPTIONS: list[tuple[str, dict[str, Any]]] = [
    ("--request-file", {"help": "the developer's request, word for word"}),
    ("--notes-file", {"help": "notes from whoever started the run"}),
]
sleep = time.sleep


def _check_contract(run: scheme.Run) -> None:
    agreed = C.load(run.dir / CONTRACT_FILE, Path(state_of(run)["repo"]))
    if not agreed.criteria and run.size == "draft":
        raise ValueError("a draft has no Scope, so the contract needs `criteria`: the definition of done, one line each")
    if agreed.criteria and has_scope(run):
        raise ValueError(f"leave `criteria` out: the requirements are in {run.dir / SCOPE_FILE}, and the worker and the "
                         "reviewers read them there")
    ticket = run.data.get("ticket")
    if ticket and not read(run.dir / TICKET_TEXT_FILE):
        raise ValueError(f"save the description of {ticket} and its comments word for word to {run.dir / TICKET_TEXT_FILE}: "
                         "the worker cannot open the tracker and reads the ticket there")
    if ticket and not agreed.tracker:
        raise ValueError(f"the contract of {ticket} has no `tracker`: read the repository's rules for the tracker, bring the "
                         "ticket to the state they give for the start of work, and write under `tracker` what you set, or "
                         "why the rules ask for nothing")


def _validate_scope(run: scheme.Run) -> bool:
    """Validate scope.md without side effects; returns True when backed by an inner brainstorm run."""
    text, inner = read(run.dir / SCOPE_FILE), run.dir / BRAINSTORM_DIR / scheme.RUN_FILE
    if not text:
        raise ValueError(f"{SCOPE_FILE} is empty")
    if not inner.is_file():
        # A Scope the ticket holds is taken as it is; `scope_changes` says what its missing header leaves out.
        if not run.data.get("ticket") or not SCOPE_SOURCE.match(text):
            raise ValueError("a Scope comes from a finished brainstorm-task run in this run's folder, or from the ticket: then "
                             "the first line is `Scope-source:` with the link to the description or the comment that holds it")
        missing = [name for name in ("Goal", "Requirements") if name.lower() not in task_context.scope_sections(text)]
        if missing:
            raise ValueError(f"{SCOPE_FILE} is not a whole Scope: it has no {' and no '.join(missing)} section")
        return False
    if wctx.load_yaml_mapping(inner).get("status") != "completed":
        raise ValueError(f"the brainstorm-task run in {inner.parent} is not finished; continue it with `next`")
    header = wctx.parse_scope_header(text)
    if not header["base_sha"] or not header["owning_modules"]:
        raise ValueError(f"{SCOPE_FILE} must be the whole Scope, with its Base-SHA and Owning-modules lines at the top")
    return True


_UNAPPROVED_SETTLED_BY = ("autopilot default", "the blind approach")


def _carry_brainstorm_decisions(run: scheme.Run, inner_dir: Path) -> None:
    """Carry decisions taken without asking in the inner brainstorm-task run into this run."""
    inner_data = wctx.load_yaml_mapping(inner_dir / scheme.RUN_FILE)
    items: list[tuple[str, str]] = [
        (str(item.get("question") or ""), str(item.get("answer") or "").strip())
        for item in common.answers_by(inner_data, common.ANSWER_BY_CHAT)
        if str(item.get("answer") or "").strip()
    ]
    approve_file = inner_dir / "approve.yaml"
    if approve_file.is_file():
        approve = wctx.load_yaml_mapping(approve_file)
        for raw in approve.get("decisions") or []:
            if not isinstance(raw, dict):
                continue
            settled_by = " ".join(str(raw.get("settled_by") or "").split()).lower()
            if settled_by not in _UNAPPROVED_SETTLED_BY:
                continue
            decision = str(raw.get("decision") or "").strip()
            why = str(raw.get("why") or "").strip()
            text = f"{decision} ({why})" if decision and why else decision
            if text:
                items.append(("brainstorm-task autopilot decision", text))
    if not items:
        return
    existing = {(item.get("by"), item.get("answer")) for item in run.data.get("answers") or []}
    added = False
    for question, text in items:
        if (common.ANSWER_BY_CHAT, text) in existing:
            continue
        run.data.setdefault("answers", []).append({
            "question": question, "answer": text, "by": common.ANSWER_BY_CHAT, "source": "brainstorm",
        })
        existing.add((common.ANSWER_BY_CHAT, text))
        run.mark(f"{common.DECIDED_WITHOUT_YOU}: {' '.join(text.split())}")
        added = True
    if added:
        run.save()


def _check_scope(run: scheme.Run) -> None:
    if _validate_scope(run):
        _carry_brainstorm_decisions(run, run.dir / BRAINSTORM_DIR)
    record_scope_hash(run)


def _is_ui_path(path: str) -> bool:
    lower = path.lower()
    return is_production(path) and (lower.endswith(UI_EXTENSIONS) or ".stories." in Path(lower).name)


def _visible_change(run: scheme.Run) -> bool:
    agreed, state = contract_of(run), state_of(run)
    if agreed.visible_change:
        return True
    for folder in review_dirs(run):
        run_file = run.dir / folder / scheme.RUN_FILE
        with contextlib.suppress(OSError, ValueError):
            if run_file.is_file() and wctx.load_yaml_mapping(run_file).get("visible_change") is True:
                return True
    work = state.get("work")
    if work and Path(work).is_dir():
        names = git(work, "diff", "--name-only", f"{state.get('start_head') or target_ref(run)}...HEAD", check=False).split()
        return any(_is_ui_path(name) for name in names)
    return False


def _take_scope(run: scheme.Run, ticket: str | None) -> Path | None:
    """The newest local Scope of the ticket, whole, into the run folder."""
    scope = wctx.find_local_scope_file(run.workspace, ticket)
    if scope:
        shutil.copyfile(scope, run.dir / SCOPE_FILE)
        record_scope_hash(run)
    return scope


def context(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    try:
        target = wctx.parse_target(run.data.get("target"))
        snap = wctx.git_snapshot(run.workspace)
    except ValueError as error:
        raise common.StepFailed(str(error)) from error
    ticket = target.get("ticket")
    given = {"request": read(run.option("request_file")), "notes": read(run.option("notes_file"))}
    # The nested review gets the request without the ticket and adds the ticket itself; the
    # worker is not told to read the tracker.
    for name, text in ((REQUEST_FILE, task_context.request_text(ticket=None, **given)),
                       ("ticket.md", task_context.request_text(ticket=ticket, find_ticket=True, **given)),
                       (WORKER_REQUEST_FILE, task_context.request_text(ticket=ticket, tracker=False, **given))):
        (run.dir / name).write_text(text, encoding="utf-8")
    scope = None if run.size == "draft" else _take_scope(run, ticket)
    state = state_of(run)
    # Kept in the state: the chat's `scope` step writes the same file, and its condition is asked again after that.
    state.update(repo=snap["repo_root"], scope_exists=bool(scope))
    run.data.update(ticket=ticket, chat_id=f"scheme-{run.dir.name}")
    run.save()
    common.ticket_take(ticket, "develop", run.data.get("project"), snap["repo_root"], run.data["chat_id"])
    return {"base": snap["base_ref"], "branch": snap["branch"], "scope": str(scope) if scope else None}


def _open_pr(run: scheme.Run, work: Path) -> dict[str, str | None]:
    """The pushed head of the branch and its pull request, when it already has an open one with work in it."""
    agreed = contract_of(run)
    remote = git(work, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{agreed.branch}", check=False).strip()
    if not remote:
        return {"pushed": None}
    pr = pr_view(work, agreed.branch)
    head = str((pr or {}).get("headRefOid") or "").strip() or remote
    if not pr or is_ancestor(work, head, target_ref(run)):
        return {"pushed": None}
    return {"pushed": head, "pr": pr.get("url")}


def _leave_to_the_review(run: scheme.Run, work: Path) -> None:
    """Hands a resolution over to the review of the whole change, which is still to come: what the branch held before
    the merge goes to it."""
    state = state_of(run)
    if state.get("resolved_from"):
        state["merge_note"] = held_before_merge(run, work)
        state["merge_before"] = state.get("merge_before") or state["resolved_from"]
        for key in ("resolved", "resolved_from"):
            state.pop(key, None)
        run.save()


def prepare(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    """Merges the fresh target branch in before any code is written, and notes where this run begins.

    A run on an open pull request is reviewed from `start_head`. It is taken after the merge, so that no
    commit of the target branch is in the review. It stays empty, and the whole pull request is reviewed,
    when the merge also holds work nobody reviewed: commits not pushed yet or a resolved conflict."""
    state, work = state_of(run), worktree(run)
    if "began" not in state:
        state["began"] = {"head": head_of(work), **_open_pr(run, work)}
        run.save()
    began = state["began"]
    jobs = finish_open_merge(run, work)
    jobs += merge_target(run, work, "before the work begins")
    # The review of the whole change judges a resolution made here, against what the branch held before it.
    _leave_to_the_review(run, work)
    head, resolved = head_of(work), state.get("merge_before")
    start = began["pushed"]
    if start and head != began["head"]:
        start = head if began["head"] == start and not resolved else None
        if not start:
            run.mark("The review covers the whole pull request, not this run alone: the merge of the target branch came "
                     "with resolved conflicts or commits that were not pushed.")
    state["start_head"] = start
    if head != began["head"] and state.pop("set_up", None):
        # The dependencies were installed for the tree before the merge.
        worktree(run)
    run.save()
    scope_changes(run, work)
    if has_scope(run) and not state.get("scope_hash"):
        record_scope_hash(run)
    return {"base": target_ref(run), "start_head": start, "jobs": jobs}


def implement(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    return {"jobs": [worker_turn(run, "implement", worker_packet(run) + "\n", holds_task=True)]}


def verify(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    return {"jobs": verify_until_green(run, "verify")}


def commit(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    return commit_owned(run, "commit")


def _push(run: scheme.Run, *, code: bool = True) -> None:
    """`code`: whether the commits hold work of the run, and not only the target branch merged in."""
    work, agreed, state = worktree(run), contract_of(run), state_of(run)
    if merge_owed(run, work):
        raise common.StepFailed(f"a merge of {target_ref(run)} was resolved and is not checked yet, so nothing was pushed")
    catch_up(run, work, agreed.branch)
    on_branch = git(work, "rev-parse", "--abbrev-ref", "HEAD").strip() == agreed.branch
    args = ["-u", "origin", agreed.branch] if on_branch else ["origin", f"HEAD:refs/heads/{agreed.branch}"]
    done = subprocess.run(["git", "-C", str(work), "push", *args],
                          capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise common.Stop(f"git push failed:\n\n{tail(done.stdout, done.stderr)}")
    head = head_of(work)
    if code and head != state.get("pushed"):
        state["pushes"] = state.get("pushes", 0) + 1
    state.update(pushed=head, pushed_at=time.time())
    run.save()


def push(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    work, agreed, state = worktree(run), contract_of(run), state_of(run)
    sync_jobs: list[dict[str, Any]] = []
    needs_sync = merge_owed(run, work)
    if needs_sync or not state.get("pushed"):
        if not needs_sync:
            fetched = subprocess.run(["git", "-C", str(work), "fetch", "--quiet", "origin", base_branch(agreed.base)],
                                     capture_output=True, text=True, check=False)
            needs_sync = fetched.returncode == 0 and not is_ancestor(work, target_ref(run), "HEAD")
        if needs_sync:
            sync_jobs = _sync(run, "branch is behind base before first push", push_after=False)
    _push(run)
    draft = run.size == "draft" or agreed.pr.draft
    info = pr_view(work, agreed.branch)
    if info is None:
        created = gh(work, "pr", "create", "--base", base_branch(agreed.base), "--head", agreed.branch,
                      "--title", agreed.pr.title, "--body-file", str(agreed.pr.body_file), *(["--draft"] if draft else []))
        if created.returncode != 0:
            raise common.StepFailed(f"gh pr create: {(created.stderr or created.stdout).strip()[:600]}")
        info = pr_view(work, agreed.branch)
        if info is None:
            raise common.StepFailed(f"the pull request of {agreed.branch} was created but cannot be read")
    elif info.get("isDraft") and not draft:
        ready = gh(work, "pr", "ready", str(info["number"]))
        if ready.returncode != 0:
            raise common.StepFailed(f"gh pr ready: {(ready.stderr or ready.stdout).strip()[:600]}")
    state.update(pr=info["number"], pr_url=info["url"], pushed=git(work, "rev-parse", "HEAD").strip())
    run.data["pr_url"] = info["url"]
    run.save()
    return {"pr": info["number"], "url": info["url"], "draft": draft, **({"jobs": sync_jobs} if sync_jobs else {})}


def _finish_sync(run: scheme.Run, jobs: list[dict[str, Any]], push_after: bool) -> list[dict[str, Any]]:
    state, work = state_of(run), worktree(run)
    pending = state["sync_verify_pending"]
    if not pending.get("verified"):
        jobs += verify_until_green(run, "sync-verify")
        jobs += commit_owned(run, "sync-fix").get("jobs", [])
        pending["verified"] = True
        run.save()
    if run.size == "draft":
        _leave_to_the_review(run, work)
    else:
        # The merge itself is no base for a review: its diff holds the target branch's commits. A
        # resolution is judged as the whole change against the target, a fix of the checks by itself.
        since, resolved = pending["merged"], any(is_production(path) for path in resolved_files(run, work))
        if resolved:
            since = git(work, "merge-base", target_ref(run), "HEAD").strip()
            if not git(work, "diff", "--name-only", since, "HEAD").strip():
                raise common.Stop(f"after the conflicts with {target_ref(run)} were resolved, nothing of the change is left: "
                                  f"the branch equals its target. The branch held it at {state.get('resolved_from')}. Commit "
                                  f"in {work} what has to stay and continue the run, or stop it when the target already "
                                  "has the change.")
        about = held_before_merge(run, work) or "The target branch was merged into the work branch without a conflict."
        jobs += develop_fix.settle(run, pending["label"], since,
                                   f"{about} What the merged code then failed in the contract's checks was fixed.",
                                   ["sync-conflicts"], before_merge=state.get("resolved_from") if resolved else None)["jobs"]
    code = bool(state.get("resolved_from")) or head_of(work) != pending["merged"]
    if push_after and code and not develop_final.may_push(run):
        raise common.Stop(f"{target_ref(run)} was merged in with work of the author after {state['pushes']} pushes of code. "
                          "It is checked and committed, and not pushed. Push it?")
    for key in ("sync_verify_pending", "resolved", "resolved_from"):
        state.pop(key, None)
    run.save()
    if push_after:
        _push(run, code=code)
    return jobs


def _sync(run: scheme.Run, reason: str, *, push_after: bool = True) -> list[dict[str, Any]]:
    """Merges the target branch into the work branch, runs the contract's checks, has a resolution or a
    fix of production code reviewed, and optionally pushes."""
    work, agreed, state = worktree(run), contract_of(run), state_of(run)
    if state.get("sync_verify_pending"):
        return _finish_sync(run, [], push_after)
    start = head_of(work)
    jobs = finish_open_merge(run, work)
    catch_up(run, work, agreed.branch)
    jobs += merge_target(run, work, reason)
    head = head_of(work)
    unpushed = git(work, "rev-list", "--count", f"refs/remotes/origin/{agreed.branch}..HEAD", check=False).strip()
    if head == start and not state.get("resolved_from") and (not push_after or unpushed == "0"):
        return jobs
    state["syncs"] = state.get("syncs", 0) + 1
    state["sync_verify_pending"] = {"merged": head, "label": f"sync-fix-{state['syncs']}"}
    run.save()
    return _finish_sync(run, jobs, push_after)


def _pr_checks(work: Path, pr: int) -> list[dict[str, Any]]:
    done = gh(work, "pr", "checks", str(pr), "--json", "name,state,bucket,link")
    try:
        return json.loads(done.stdout or "[]")
    except ValueError:
        return []


def _red_of(items: list[dict[str, Any]]) -> str:
    red = [item for item in items if item.get("bucket") in RED_BUCKETS]
    return "\n".join(f"- {item['name']}: {item.get('state')} {item.get('link', '')}" for item in red)


def _red_now(run: scheme.Run) -> str:
    """What is red on the pull request already, without waiting for the rest."""
    return _red_of(_pr_checks(worktree(run), state_of(run)["pr"]))


def _poll(run: scheme.Run, work: Path, pr: int) -> dict[str, Any]:
    """Waits until no check goes on; what is red then is one text."""
    state = state_of(run)
    if state.get("pushes", 0) > 1 and time.time() - state.get("pushed_at", 0) < POLL_SECONDS:
        # Right after a push the checks are still those of the old head.
        sleep(POLL_SECONDS)
    deadline, empty = time.monotonic() + DEADLINE_MINUTES * 60, 0
    for _ in range(MAX_POLLS):
        items = _pr_checks(work, pr)
        if items and all(item.get("bucket") not in ("pending", None) for item in items):
            return {"red": _red_of(items)}
        if not items:
            empty += 1
            if empty >= EMPTY_POLLS:
                run.mark("The pull request reported no checks.")
                return {"red": ""}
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
    state, agreed = state_of(run), contract_of(run)
    pr = state.get("pr")
    head = str(state.get("pushed") or git(work, "rev-parse", "HEAD", check=False).strip())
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
        code, text = str(done.returncode), tail(done.stdout, done.stderr, OUTPUT_TAIL * 2)
    except (OSError, subprocess.TimeoutExpired) as error:
        code, text = "not run", str(error)[-OUTPUT_TAIL * 2:]
    output.write_text(f"$ {shlex.join(resolved)}\nexit {code}\n\n{text}\n", encoding="utf-8")
    return output


def _red_output(run: scheme.Run, work: Path, index: int) -> Path | None:
    """The red checks as a file for the chat, or None when nothing is red."""
    output = run.dir / CHECKS_DIR / f"wait-{index}.txt"
    if not output.is_file():
        red = _poll(run, work, state_of(run)["pr"])["red"]
        if not red:
            return None
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(f"The pull request's checks have ended. These are red:\n\n{red}\n", encoding="utf-8")
    return output


def _wait_with_chat(run: scheme.Run, work: Path, look: Callable[[int], Path | None]) -> dict[str, Any]:
    """Waits with `look`, whose output the chat judges each time; with none there is nothing to judge."""
    state, jobs, turns = state_of(run), [], []
    while True:
        answers, head = common.developer_answer_count(run.data), state.get("pushed")
        # The limit is on the waits for the checks of one pushed head. A state without `wait_head` is an older version's.
        if answers > state.get("wait_answers", 0) or head != state.get("wait_head", head):
            state["real_waits"] = 0
            for key in ("wait_chat", "wait_again", "wait_closed"):
                state.pop(key, None)
        state.update(wait_answers=answers, wait_head=head)
        run.save()
        index = state.get("wait_exits", 0) + 1
        if state.get("real_waits", 0) >= MAX_WAIT_EXITS and state.get("wait_again") != index:
            # A chat decision given after the stop buys one more look at the checks, `wait_again`, and no second one.
            decided = len(common.answers_by(run.data, common.ANSWER_BY_CHAT))
            if "wait_again" in state or decided <= state.get("wait_chat", decided):
                # `wait_closed`: the look a chat decision buys is used, so the next one is refused before it is recorded.
                state.update(wait_chat=decided, wait_closed="wait_again" in state)
                run.save()
                raise common.Stop(f"the run waited {MAX_WAIT_EXITS} times for the pull request's checks without settling")
            state["wait_again"] = index
            run.save()
        output = look(index)
        if output is None:
            return {"red": "", "jobs": jobs, "turns": turns}
        decision_file = run.dir / CHECKS_DIR / f"decision-{index}.yaml"
        turns += scheme.ask_chat(run, run.scheme.root / "steps" / "checks.md", decision_file,
                                 [output, run.dir / CONTRACT_FILE, run.dir / "ticket.md"], _check_decision)
        decision = yaml.safe_load(decision_file.read_text(encoding="utf-8"))
        if decision["decision"] == "done":
            state["wait_exits"] = index
            run.save()
            return {"red": "", "jobs": jobs, "turns": turns}
        if decision["decision"] == "fix":
            state["wait_exits"] = index
            run.save()
            return {"red": f"{decision['reason']}\n\nThe output: {output}", "jobs": jobs, "turns": turns}
        if decision["decision"] == "stop":
            state["wait_exits"] = index
            run.save()
            raise common.Stop(str(decision["reason"]))
        pushes = state.get("pushes", 0)
        if decision["decision"] == "sync":
            jobs += _sync(run, str(decision["reason"]))
        elif decision["decision"] == "wait":
            state["real_waits"] = state.get("real_waits", 0) + 1
        state["wait_exits"] = index
        run.save()
        if state.get("pushes", 0) > pushes:
            # The final check starts again on that head before anyone waits for its checks.
            return {"red": "", "jobs": jobs, "turns": turns}


def _wait(run: scheme.Run) -> dict[str, Any]:
    agreed, state, work = contract_of(run), state_of(run), worktree(run)
    if agreed.wait:
        return _wait_with_chat(run, work, lambda index: _wait_command(run, work, agreed.wait, index))
    if state["final"].get("red_answered"):
        # The developer said something about a red check, and only the chat can tell what it settles.
        return _wait_with_chat(run, work, lambda index: _red_output(run, work, index))
    return _poll(run, work, state["pr"])


def _finish_merge_left_open(run: scheme.Run) -> list[dict[str, Any]]:
    """A merge a stopped sync left open is judged as a sync, so that a fix starts from a reviewed head."""
    return _sync(run, "a merge was left open", push_after=False) if merge_owed(run, worktree(run)) else []


def final_check(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    """The rounds on the pushed head; `develop_final` has them."""
    return develop_final.final_check(run, visible=_visible_change, wait=_wait, red_now=_red_now, push=_push,
                                     finish_merge=_finish_merge_left_open)


def _check_report(run: scheme.Run) -> None:
    report = (run.dir / scheme.REPORT_FILE).read_text(encoding="utf-8")
    missing = [name for name in REPORT_SECTIONS if f"### {name}" not in report]
    if missing:
        raise ValueError(f"the report has no section {', '.join(missing)}; keep every section, `none` when empty")
    ticket, state_section = run.data.get("ticket"), report.partition("### State")[2].partition("\n### ")[0]
    if ticket and not TRACKER_LINE.search(state_section):
        raise ValueError(f"the report does not say what {ticket} shows in the tracker: after the closeout the repository's "
                         "rules ask for, add a line `- **Tracker:** <what the ticket shows now>` to State")
    unnamed = _missing_not_fixed(run, report)
    if unnamed:
        raise ValueError(f"the report leaves out findings that were not fixed: {', '.join(unnamed)}; under `Not fixed` in "
                         "Final review each row of "
                         f"{NOT_FIXED_FILE} is an entry of its own with its full id, its severity and its title as the "
                         f"review wrote it: take them from {FINAL_REVIEW_FILE}")
    # A run without a review, such as a draft, says why in its own words.
    line = verdict_line(_not_fixed_rows(run))
    if review_dirs(run) and _plain(_verdict(report)) != _plain(line):
        raise ValueError(f"the Verdict of Final review is the run's own line and nothing else: `- **Verdict:** {line}`; "
                         "explanations stand in the entries below it")
    common.check_no_disposable_links(
        report, run.dir, (WORK_DIR, *(f"{folder}/{steps_review.CHECKOUT_DIR}" for folder in review_dirs(run)))
    )
    partial = [folder for folder in review_dirs(run) if (run.dir / folder / scheme.RUN_FILE).exists()
               and wctx.load_yaml_mapping(run.dir / folder / scheme.RUN_FILE).get("partial_review")]
    details = report.partition("### Details")[2].partition("\n### ")[0]
    if partial and "partial review" not in details.lower():
        raise ValueError(f"the review in {', '.join(partial)} stopped at its context limit: say `partial review: not read "
                         "<what>` in Details")


def _not_fixed_rows(run: scheme.Run) -> list[dict[str, Any]]:
    path = run.dir / NOT_FIXED_FILE
    return yaml.safe_load(path.read_text(encoding="utf-8")) or [] if path.is_file() else []


def _plain(text: str) -> str:
    """`text` without markdown marks, letter case and line breaks."""
    return " ".join(re.sub(r"[*_`]", "", text).split()).casefold()


def _point(report: str, label: str) -> str:
    """The labelled point `label` of Final review, up to the next labelled one."""
    review = report.partition("### Final review")[2].partition("\n### ")[0]
    found = re.search(rf"^(?:[-*] +)?\**{label}\b.*?(?=^[-*] +\*\*[^*/\n]+:\*\*|\Z)", review, re.M | re.S | re.I)
    return found.group(0) if found else ""


def _verdict(report: str) -> str:
    return re.sub(r"^[-* ]*Verdict[* ]*:", "", _point(report, "Verdict").strip(), flags=re.I)


def _missing_not_fixed(run: scheme.Run, report: str) -> list[str]:
    entries = [_plain(part) for part in re.split(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+", _point(report, "Not fixed"), flags=re.M)]

    def listed(row: dict[str, Any]) -> bool:
        cid = re.compile(rf"(?<![\w-]){re.escape(_plain(row['id']))}(?!\d)")
        return any(cid.search(item) and re.search(rf"\b{row['severity'].lower()}\b", item) and _plain(row["title"]) in item
                   for item in entries)

    return [row["id"] for row in _not_fixed_rows(run) if not listed(row)]


def _review_files(run: scheme.Run) -> list[Path]:
    return [run.dir / folder / name for folder in review_dirs(run)
            for name in (scheme.REPORT_FILE, steps_review.FINDINGS_FILE)]


def _last_walk(run: scheme.Run) -> list[Path]:
    """The evidence and the place of the last walk of the last round, and when that one was not made, also of the last one of
    that round that was. A walk of an earlier head shows code that was changed since."""
    last = ((state_of(run).get("final") or {}).get("rounds") or [{}])[-1]
    walks = dict.fromkeys([*(last.get("walks") or [])[-1:], *([last["walk"]] if "walk" in last else [])])
    return [run.dir / walk / name for walk in walks for name in (evidence.EVIDENCE_FILE, stand_place.STAND_FILE)]


def chat_writes_scope(run: scheme.Run) -> bool:
    return run.size != "draft" and not state_of(run).get("scope_exists")


CONDITIONS = {"scope_exists": lambda run: bool(state_of(run).get("scope_exists"))}
STEPS = {"context": context, "prepare": prepare, "verify": verify, "commit": commit, "fix": fix, "push": push,
         "final-check": final_check}
AGENTS = {"implement": implement}
VALIDATORS = {"scope": _check_scope, "contract": _check_contract, "closeout": _check_report}
CHAT_FILES = {
    "scope": lambda run: [run.dir / "ticket.md", run.dir / scheme.RUN_FILE],
    "contract": lambda run: [run.dir / "ticket.md", run.dir / SCOPE_FILE, *criteria_files()],
    "closeout": lambda run: [run.dir / "ticket.md", run.dir / CONTRACT_FILE, run.dir / SCOPE_FILE,
                             *sorted({*run.dir.glob("*verify.md"), *run.dir.glob("fix*.md"), *run.dir.glob("*-fix-*.md")}),
                             *_last_walk(run), run.dir / develop_final.WARNINGS_FILE, run.dir / SETUP_FILE, run.dir / NOT_FIXED_FILE,
                             run.dir / FINAL_REVIEW_FILE,
                             *_review_files(run), run.dir / CHECKS_DIR, run.dir / scheme.RUN_FILE,
                             run.scheme.root / "SKILL.md"],
}


def stop_report(run: scheme.Run, status: str, text: str) -> str:
    state = state_of(run)
    stat = ""
    if state.get("work") and Path(state["work"]).is_dir():
        stat = git(state["work"], "diff", "--stat", f"{state['base']}...HEAD", check=False).strip()
    question = text if status == "needs_user_input" else "none"
    rows = open_at_stop(run)
    left = [entry(row) for row in rows]
    reviewed = any((run.dir / name / scheme.RUN_FILE).is_file()
                   and wctx.load_yaml_mapping(run.dir / name / scheme.RUN_FILE).get("status") == "completed"
                   for name in review_dirs(run))
    verdict = verdict_line(rows) if reviewed else "there was no review yet"
    sections = {
        "What changed": f"```\n{stat}\n```" if stat else "nothing was committed",
        "How to see it": "none",
        "Needs from you": question,
        "Follow-ups": "none",
        "Final review": f"- **Verdict:** {verdict}\n- **Fixed after the first review:** none\n"
                        "- **Not fixed:** " + ("".join(f"\n  - {line}" for line in left) or "none"),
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
        folder = wctx.ensure_reports_dir(state_of(run).get("repo") or run.workspace, prefer_main_checkout=True)
    except (OSError, ValueError) as error:
        run.warn([f"the report was not copied to .agent-reports: {error}"])
        return
    name = run.data.get("ticket") or wctx.safe_slug(run.dir.name, "develop", 28)
    copy = common.unique_path(folder, f"{wctx.utc_now()[:10]}-{str(name).lower()}-develop")
    shutil.copyfile(report, copy)
    state_of(run)["report_copy"] = str(copy)
    run.data["report_copy"] = str(copy)


def finish(run: scheme.Run, status: str) -> None:
    common.ticket_release(run.data.get("ticket"), f"develop {status}", run.data.get("chat_id") or "")
    if status == "needs_user_input" and run.data.get("ticket") and run.data.get("mode") != "headless":
        # The chat that reads this output is the one that keeps the ticket; a headless run has no such reader.
        print((run.scheme.root / "steps" / "stop.md").read_text(encoding="utf-8").strip())
    if status == "completed":
        _copy_report(run)
    else:
        develop_final.stopped(run)
    state = state_of(run)
    work = Path(state.get("work") or "")
    if status == "completed" and work == run.dir / WORK_DIR and work.is_dir():
        git(state["repo"], "worktree", "remove", "--force", str(work), check=False)
        state.pop("work", None)


def promoted(run: scheme.Run, draft: str) -> None:
    for name in (*review_dirs(run), CHECKS_DIR):
        folder = run.dir / name
        if folder.is_dir():
            folder.rename(common.unique_path(run.dir, f"{name}-{draft}", ""))
    path = run.dir / CONTRACT_FILE
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["pr"]["draft"] = False
    state = state_of(run)
    for key in ("final", "pushes", "push_limit", "limit_told", "superseded", "wait_exits", "real_waits", "wait_answers", "wait_head", "wait_chat", "wait_again", "wait_closed",
                "reviewed_head", "reviews", "review_commits", "left_open", "left_checked",
                "seats", "settled", "turns", "report_copy",
                # The draft's worker never saw the Scope, its push says nothing about the target branch by now, and
                # its worktree, with what `setup` installed there, is gone.
                "worker_job", "pushed", *(() if state.get("work") else ("set_up",))):
        state.pop(key, None)
    # A draft has no Scope of its own; one that the ticket has by now is what the reviews judge by.
    if not has_scope(run) and _take_scope(run, run.data.get("ticket")):
        scope_changes(run, Path(state["repo"]))
    if has_scope(run):
        # They stood in for the Scope.
        data.pop("criteria", None)
        if not state.get("scope_hash"):
            record_scope_hash(run)
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")


_SCOPE_APPROVAL = re.compile(rf"^\s*{re.escape(SCOPE_APPROVAL_WORD)}(?::|\b)", re.I)


def on_developer_answer(run: scheme.Run, text: str = "") -> None:
    """Mark answers to the Scope question so they do not unlock a push or round, and move the baseline on approval."""
    state = state_of(run)
    pending = state.get("scope_change_pending")
    if not isinstance(pending, dict):
        develop_final.check_next_lines(run, text)
        return
    answers = run.data.get("answers") or []
    if answers:
        answers[-1]["scope_question"] = True
    if not _SCOPE_APPROVAL.match(text) or scope_hash(run) != pending.get("hash"):
        return
    state.pop("scope_change_pending", None)
    if has_scope(run):
        record_scope_hash(run)
    else:
        state.pop("scope_hash", None)
        (run.dir / SCOPE_SNAPSHOT).unlink(missing_ok=True)


def before_drive(run: scheme.Run) -> None:
    check_scope_unchanged(run)


def _push_limit_blocks_chat(run: scheme.Run) -> bool:
    state = state_of(run)
    limit_told = state.get("limit_told")
    if limit_told is None or common.developer_answer_count(run.data) > limit_told:
        return False
    if state.get("sync_verify_pending"):
        return True
    rounds = (state.get("final") or {}).get("rounds") or []
    if rounds and rounds[-1].get("open") and not rounds[-1].get("open_p0_p2"):
        return False
    return True


def _wait_limit_blocks_chat(run: scheme.Run) -> bool:
    """The run stopped at the limit of waits again after the one more look a chat decision bought."""
    state = state_of(run)
    return bool(state.get("wait_closed")) and run.data.get("status") == "needs_user_input" \
        and state.get("pushed") == state.get("wait_head") \
        and common.developer_answer_count(run.data) <= state.get("wait_answers", 0)


def check_chat_decision(run: scheme.Run, text: str) -> None:
    """Refuse --chat-decision where only the developer may decide."""
    ask = "ask the developer and continue with `--answer`"
    if _wait_limit_blocks_chat(run):
        raise scheme.SchemeError("--chat-decision already had the checks looked at once more after the limit of waits, and "
                                 f"only the developer's answer continues the run now: {ask}")
    if state_of(run).get("scope_change_pending") and scope_changed(run):
        raise scheme.SchemeError(f"--chat-decision cannot approve a change to scope.md: {ask}")
    open_state = develop_fix.open_p0_p2_state(run)
    if open_state == "continues":
        raise scheme.SchemeError(
            f"--chat-decision is refused while a confirmed P0-P2 finding is open: {ask}. "
            "If you only repaired the environment with nothing else decided, run plain `next` and tell the developer."
        )
    if open_state == "needs_answer":
        raise scheme.SchemeError(
            f"--chat-decision is refused while a confirmed P0-P2 finding is open: {ask}. "
            "Only `--answer` from the developer reopens this round."
        )
    if develop_fix.tries_to_dismiss_p0_p2(run, text):
        raise scheme.SchemeError(f"--chat-decision cannot dismiss or waive a confirmed P0-P2 finding: {ask}")
    if _push_limit_blocks_chat(run):
        raise scheme.SchemeError(f"--chat-decision cannot override the push limit: {ask}")
    scope_step = next(((i, s) for i, s in enumerate(run.scheme.steps) if s.name == "scope"), None)
    if scope_step and scheme.record_of(run, *scope_step).get("status") == "needs_user_input":
        try:
            _validate_scope(run)
        except ValueError as error:
            raise scheme.SchemeError(f"--chat-decision cannot answer a stopped scope step: {ask}") from error


def launch(args: argparse.Namespace) -> int | None:
    for name in ("request_file", "notes_file"):
        value = getattr(args, name, None)
        if value:
            setattr(args, name, str(Path(value).expanduser().resolve()))
    return None
