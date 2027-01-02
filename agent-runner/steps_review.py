"""The steps of review-task: the change and its context, a disposable checkout, a place where the change runs, the
tests, one reviewer beside an independent approach, verifiers of the claims, then the report chat.

A pair is two full runs of this scheme, one per vendor, and a comparing chat; see `launch`.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

import agent_models
import agent_vendors
import compaction
import evidence
import findings as F
import review_access
import run_chat
import run_dispatch
import replacing
import scheme
import stand_place
import steps_common as common
import task_context
import vendor_routing
import verification
import verified_checks
import workflow_context as wctx
from linear_api import TICKET_TEXT_FILE, save_ticket_text
# The interpreter takes the `wait-preview` command from this module.
from pr_preview import add_commands, handle_command

PROG = "agent-review"
REPORT_KIND = "review"
CHECKOUT_DIR = review_access.CHECKOUT_DIR
VERIFIER_INPUTS_DIR = "verifier-inputs"
JOBS_DIR = "jobs"
PAIR_DIRS = (("first", "primary"), ("second", "secondary"))
COMPARE_DIR = "compare"
PAIR_FILE = "pair.yaml"
FINDINGS_FILE = "findings.yaml"
BLIND_REQUEST_FILE = "approach-request.md"
BLOCKS_FILE = "findings-blocks.md"
APPROACH_FILE = "approach.md"
REUSED_FILES = (scheme.REPORT_FILE, FINDINGS_FILE, BLOCKS_FILE)
CRITERIA = ("simplicity.md", "tests.md", "cost.md")
CLAIM_FILES = (("review", "claims-review.yaml"), ("approach", "claims-approach.yaml"), ("watch", "claims-watch.yaml"),
               ("tests", "claims-tests.yaml"))
TEST_NAME = re.compile(r"(^|[/_.-])(tests?|specs?)([/_.-]|$)", re.I)
CHECK_TIMEOUT_SECONDS = 1800
TESTS_OUTPUT_DIR = "tests-output"
# What a claim of a red check carries of each end of the failure: the claim is pasted into prompts.
CLAIM_EXCERPT_CHARS = 4000
# Where a failure begins in the output of a test runner (unittest, pytest, jest, go, a plain error), and where the
# next one, or the summary after them, begins.
FAILURE_START = re.compile(r"^\s*(?:FAIL(?:ED)?\b|ERROR\b|Error:|[●✗✕×]\s|_{3,} \S.* _{3,}$|--- FAIL)")
FAILURE_END = re.compile(r"^(?:={10,}|_{3,} \S.* _{3,})\s*$|^\s*●\s|^--- FAIL|^=+ .*(?:short test summary|failed|passed)")
# With no line that starts a failure, the end of the output stands for it.
FAILURE_TAIL_LINES = 80
REVIEW_SCHEMA: dict[str, Any] = {
    **F.CLAIMS_SCHEMA, "required": [*F.CLAIMS_SCHEMA["required"], "visible_change"],
    "properties": {**F.CLAIMS_SCHEMA["properties"], "visible_change": {"type": "boolean"}},
}
FILE_OPTIONS = ("request_file", "notes_file", "checks_file", "decisions_file", "scope_file", "ticket_file")
OPTIONS: list[tuple[str, dict[str, Any]]] = [
    ("--request-file", {"help": "requirements only (sent to review, verify, and blind approach; exclude Solution and earlier Findings)"}),
    ("--notes-file", {"help": "author explanations, companion PR links, and earlier review context (review and verify only, never sent to approach)"}),
    ("--checks-file", {"help": "YAML list of {name, cwd, argv}: the commands that test the change"}),
    ("--decisions-file", {"help": "decisions the task's owner already took or accepted as a risk, which the review does not "
                                    "reopen; the author's own explanations go in --notes-file"}),
    ("--scope-file", {"help": "the Scope of the task; by default the newest local Scope of the ticket"}),
    ("--ticket-file", {"help": "the saved ticket text and comments, kept in a file for jobs without tracker access"}),
    ("--pair-role", {"choices": ("primary", "secondary")}),
    ("--main-vendor", {"choices": agent_vendors.NAMES, "help": "with --pair-role: the vendor the first review runs on, "
                                                               "which this one keeps away from"}),
    ("--beside-vendor", {"choices": agent_vendors.NAMES, "help": "with --pair-role: the vendor of the other review, which this "
                                                                 "one does not move to"}),
    ("--beside-run", {"help": "with --beside-vendor: the run folder of the other review, which says where it runs by now"}),
    ("--cross", {"action": "store_true", "help": "two runs, one per vendor, and a comparing chat"}),
    ("--no-analysis", {"action": "store_true", "help": "with --cross: no comparing chat"}),
    ("--for-develop", {"action": "store_true", "help": "a step of develop-task: findings only, no report chat"}),
    ("--base", {"help": "the base the change is measured from; by default the repository's main branch"}),
    ("--pr", {"help": "with a ticket target: the URL of the ticket's pull request, when the run cannot find it"}),
    # Set by `launch` when no --size was given: the run chooses its size itself.
    ("--size-open", {"action": "store_true", "help": argparse.SUPPRESS}),
]


# A reviewer names so, in its warnings, what it wanted to see running and could not reach.
SCENARIO = re.compile(r"\bScenario:\s*\S")


def names_scenario(warnings: list[str]) -> bool:
    return any(SCENARIO.search(line) for line in warnings)


def _tests_beside(run: scheme.Run) -> bool:
    """In a review inside develop-task the reviewers do not wait for the tests. Only develop-task names a file of shared
    check results, and it commits before it starts a review."""
    return bool(run.option("checks_results_file"))


CONDITIONS = {
    "tests_beside": _tests_beside,
    "needs_stand": lambda run: not run.data.get("reused") and not run.option("for_develop"),
    "reused": lambda run: bool(run.data.get("reused")),
    "size_open": lambda run: bool(run.option("size_open")) and not (
        run.data.get("reused") or run.option("for_develop") or run.option("recording") or run.option("pair_role")),
    # A run with `recording` judges only the recording another run made of the change.
    "no_new_review": lambda run: bool(run.data.get("reused") or run.option("recording")),
    "for_develop": lambda run: bool(run.option("for_develop")),
    "needs_evidence": lambda run: ((bool(run.data.get("visible_change")) or names_scenario(run.data.get("warnings") or []))
                                   and not run.option("for_develop") and run.option("pair_role") != "secondary"),
    "evidence_media": lambda run: any(evidence.media_files(run.dir)),
    "approach_made": lambda run: (run.dir / APPROACH_FILE).is_file(),
}


def default_vendor() -> str:
    return common.other_vendor(agent_vendors.home_vendor())


def head_sha(run: scheme.Run) -> str:
    head = (run.data.get("review") or {}).get("head")
    if head:
        return str(head)
    folder = run.dir / CHECKOUT_DIR
    return scheme._head_sha(str(folder) if folder.is_dir() else run.workspace)


def _git(cwd: str | Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)
    if check and done.returncode != 0:
        raise common.StepFailed(f"git {' '.join(args)}: {(done.stderr or done.stdout).strip()[:300]}")
    return done.stdout


def _open_prs(repo: str, *args: str) -> list[dict[str, Any]]:
    argv = ["gh", "pr", "list", "--state", "open", "--json", "number,headRefName,title,url", *args]
    try:
        done = subprocess.run(argv, cwd=repo, capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        raise common.StepFailed(f"gh pr list failed: {error}") from error
    if done.returncode != 0:
        raise common.StepFailed(f"gh pr list failed: {(done.stderr or done.stdout).strip()[:300]}")
    try:
        listed = json.loads(done.stdout or "[]")
    except ValueError as error:
        raise common.StepFailed(f"gh pr list gave no JSON: {error}") from error
    return [item for item in listed if isinstance(item, dict) and item.get("number")]


def _ticket_pr(repo: str, ticket: str) -> tuple[int, str | None]:
    """The open pull request of the ticket: its id in the branch name, then in the title, then GitHub's search."""
    listed = _open_prs(repo, "--limit", "500")
    mention = re.compile(rf"(?<![A-Za-z0-9]){re.escape(ticket)}(?![0-9])", re.I)
    found: list[dict[str, Any]] = []
    for field in ("headRefName", "title"):
        found = found or [item for item in listed if mention.search(str(item.get(field) or ""))]
    found = found or _open_prs(repo, "--search", ticket, "--limit", "5")
    if not found:
        raise common.StepFailed(f"no open PR found for {ticket}: pass --pr <URL>")
    if len(found) > 1:
        names = "; ".join(f"{item.get('url') or '#' + str(item['number'])} ({item.get('headRefName')})" for item in found)
        raise common.StepFailed(f"several open PRs match {ticket}: {names}; start one run per PR, each with --pr <URL>")
    parsed = wctx.parse_pr_url(str(found[0].get("url") or ""))
    return int(found[0]["number"]), (parsed[1] if parsed else None)


def _change(run: scheme.Run, target: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
    repo = snap["repo_root"]
    pr: int | None = None
    pr_repo: str | None = None
    given = run.option("pr")
    if given:
        parsed = wctx.parse_pr_url(given)
        if not parsed:
            raise common.StepFailed(f"--pr needs the full URL of the pull request, got {given!r}")
        pr, pr_repo = parsed
    elif target["kind"] == "ticket":
        pr, pr_repo = _ticket_pr(repo, target["ticket"])
    if pr:
        fetched = wctx.fetch_github_pr_context(pr, repo=pr_repo, cwd=repo)
        if not fetched.get("available"):
            raise common.StepFailed(f"cannot read pull request #{pr}: {str(fetched.get('error'))[:300]}")
        info = fetched.get("pr") or {}
        if given and str(info.get("state") or "").upper() != "OPEN":
            raise common.StepFailed(f"pull request {given} is {str(info.get('state')).lower()}: pass the URL of an open PR")
        if not pr_repo:
            parsed_info = wctx.parse_pr_url(str(info.get("url") or ""))
            pr_repo = parsed_info[1] if parsed_info else None
        try:
            head = wctx.fetch_pr_head_ref(repo, pr, pr_repo=pr_repo)
        except ValueError as error:
            raise common.StepFailed(str(error)) from error
        if not head:
            raise common.StepFailed(f"cannot fetch the head of pull request #{pr} from origin of {repo}")
        base_ref = snap["base_ref"]
        if info.get("baseRefName"):
            try:
                _git(repo, "fetch", "--quiet", "origin", info["baseRefName"])
            except common.StepFailed as error:
                # An older copy of the target would leave its later commits in the diff.
                raise common.StepFailed(f"cannot fetch the target branch {info['baseRefName']} of pull request #{pr}: "
                                        f"{error}") from error
            base_ref = f"origin/{info['baseRefName']}"
        base = _git(repo, "merge-base", base_ref, head).strip()
        return {"pr": pr, "pr_info": info, "head": head, "base": base, "local": False, "branch": None,
                "diff": _git(repo, "diff", base, head)}
    if target["kind"] == "ref":
        head = _git(repo, "rev-parse", f"{target['ref']}^{{commit}}").strip()
        base = _git(repo, "merge-base", snap["base_ref"], head).strip()
        return {"pr": None, "pr_info": {}, "head": head, "base": base, "local": False,
                "branch": f"The ref under review: {target['ref']}.", "diff": _git(repo, "diff", base, head)}
    base = _git(repo, *(("rev-parse", snap["base_ref"]) if run.option("exact_base") else ("merge-base", snap["base_ref"], "HEAD"))).strip()
    branch = f"The branch under review: {snap['branch']}." if snap["branch"] not in ("", "HEAD") else None
    return {"pr": None, "pr_info": {}, "head": snap["head_sha"], "base": base, "local": True, "branch": branch,
            "diff": _git(repo, "diff", base)}


def _write_request(run: scheme.Run, ticket: str | None, change: dict[str, Any]) -> None:
    """The request as the jobs read it, and its blind copy for the independent approach."""
    info = change["pr_info"]
    named = (f"## Pull request #{change['pr']}: {info.get('title', '')}\n\nBranch {info.get('headRefName', '')} "
             f"into {info.get('baseRefName', '')}." if info else change["branch"] or "")
    body = ("\n\n" + wctx.fence_untrusted(task_context.without_bot_blocks(str(info.get("body") or "")),
                                          "pull request description")) if info else ""
    request, notes, decisions = (task_context.read(run.option(name)) for name in ("request_file", "notes_file", "decisions_file"))
    scope = task_context.scope_text(run.workspace, ticket, run.option("scope_file"))
    ticket_file = run.option("ticket_file")
    if ticket_file:
        src = Path(ticket_file)
        if not src.is_file():
            raise common.StepFailed(f"the ticket file {ticket_file} does not exist")
        if task_context.read(src):
            dst = run.dir / TICKET_TEXT_FILE
            if src.resolve() != dst.resolve():
                shutil.copyfile(src, dst)
    if ticket and not (run.dir / TICKET_TEXT_FILE).is_file():
        save_ticket_text(ticket, run.dir / TICKET_TEXT_FILE)
    (run.dir / "ticket.md").write_text(task_context.request_text(
        ticket=ticket, request=request, scope=scope, decisions=decisions, notes=notes, change=named + body, judging=True),
        encoding="utf-8")
    (run.dir / BLIND_REQUEST_FILE).write_text(task_context.blind_request_text(
        ticket=ticket, request=request, scope=scope, change=named), encoding="utf-8")


def _launch_text(run: scheme.Run, change: dict[str, Any]) -> str:
    span = [change["base"]] if change["local"] else [change["base"], change["head"]]
    numstat = _git(run.workspace, "diff", "--numstat", *span, check=False).splitlines()
    names = []
    for line in numstat:
        added, removed, name = (line.split("\t", 2) + ["", ""])[:3]
        if name:
            names.append(f"{name} (+{added}/-{removed})" if added != "-" else f"{name} (binary)")
    lines = [
        "# The launch", "",
        f"- Size: {run.size}; vendor: {agent_vendors.label(run.vendor())}",
        f"- Pair role: {run.option('pair_role') or 'none, a single review'}",
        f"- Repository: {run.workspace}" + (
            "; closed to the jobs of this review, which work in the checkout" if common.closed_around(run.dir) else ""),
        f"- Base {change['base']}, head {change['head']}" + (" with the uncommitted changes" if change["local"] else ""),
        f"- The diff: {run.dir / 'diff.patch'}; disposable checkout (deleted on finish, never link to it in report.md): {run.dir / CHECKOUT_DIR}",
        "", "## Changed files", "", *(f"- {name}" for name in names),
    ]
    return "\n".join(lines) + "\n"


def _review_step(run: scheme.Run) -> scheme.Step:
    return next(step for step in run.scheme.steps if step.name == "review")


def _reserve(run: scheme.Run) -> None:
    """Moves a review whose vendor is short of its limit. develop-task seats its reviews itself, and
    the first review of a pair stays where the developer started it. A single review keeps away from
    the vendor of the chat that started it, the second of a pair from the vendor of the first."""
    if run.data.get("seated") or run.option("pair_role") == "primary":
        return
    with replacing.choosing(run):
        vendor, second = run.vendor(), run.option("pair_role") == "secondary"
        beside = _beside(run) if second else []
        own = (beside or [run.option("main_vendor")])[0] or (common.other_vendor(vendor) if second else own_vendor(run))
        if vendor == own and not second:
            return
        effort = _review_step(run).tier(run.size)["effort"]
        # Two models of one vendor were asked for when the first was meant for this one too; else that one moved here.
        met = vendor == own and own != (run.option("main_vendor") or own)
        seat = run.review_seats(1, own=own, effort=effort, lead=[] if met else [vendor], used=[own] if second else [],
                                gap=run.chat_gap if run.holds_chat else None)[0]
        if seat.vendor is None:
            raise common.StepFailed(f"no review can run: {seat.moved}")
        if met:
            why = f"the first review of the pair moved to {agent_vendors.label(own)}"
            seat = dataclasses.replace(seat, moved="; ".join(filter(None, [why, seat.moved])))
        if seat.moved:
            run.data.update(vendor=seat.vendor, lower_models=seat.lower)
            run.mark(f"{'Second review of the pair' if second else 'Review'} {vendor_routing.seat_note(seat, own)}")
        run.save()


def _key(run: scheme.Run, change: dict[str, Any], ticket: str | None) -> str:
    texts = [task_context.read(run.option(name)) for name in ("request_file", "notes_file", "decisions_file", "ticket_file")]
    texts.append(task_context.scope_text(run.workspace, ticket, run.option("scope_file")))
    # A run that chooses its size is not the review of a named size: the choice comes after this key.
    size = "open" if CONDITIONS["size_open"](run) else run.size
    payload = json.dumps([ticket, change.get("base"), change["diff"], texts, size, run.vendor(), bool(run.data.get("lower_models")),
                          bool(run.option("for_develop")), run.option("pair_role") == "secondary", run.option("recording")])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def _earlier(run: scheme.Run, key: str) -> Path | None:
    for path in sorted(run.dir.parent.glob(f"*/{scheme.RUN_FILE}"), reverse=True):
        if path.parent == run.dir:
            continue
        data = wctx.load_yaml_mapping(path)
        if (data.get("kind") == scheme.RUN_KIND and data.get("status") == "completed"
                and (data.get("review") or {}).get("key") == key
                and all((path.parent / name).is_file() for name in REUSED_FILES)):
            return path.parent
    return None


def context(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    try:
        target = wctx.parse_target(run.data.get("target"))
        snap = wctx.git_snapshot(run.workspace, run.option("base"))
    except ValueError as error:
        raise common.StepFailed(str(error)) from error
    change = _change(run, target, snap)
    if not change["diff"].strip():
        raise common.StepFailed(f"nothing to review: no difference between {change['base']} and {change['head']}")
    _reserve(run)
    (run.dir / "diff.patch").write_text(change["diff"], encoding="utf-8")
    ticket = target.get("ticket")
    _write_request(run, run.option("ticket") or ticket, change)
    (run.dir / "launch.md").write_text(_launch_text(run, change), encoding="utf-8")
    key = _key(run, change, run.option("ticket") or ticket)
    pr_info = {field: change["pr_info"][field] for field in ("headRefOid", "url", "baseRefName", "headRefName")
               if change["pr_info"].get(field)}
    run.data.update(ticket=ticket, chat_id=f"scheme-{run.dir.name}", review={
        "repo": snap["repo_root"], "base": change["base"], "head": change["head"], "pr": change["pr"],
        "pr_info": pr_info, "local": change["local"], "key": key})
    earlier = _earlier(run, key)
    if earlier:
        for name in REUSED_FILES:
            (run.dir / name).write_text((earlier / name).read_text(encoding="utf-8"), encoding="utf-8")
        _reuse_evidence(run, earlier)
        run.data.update(reused=str(earlier), size=wctx.load_yaml_mapping(earlier / scheme.RUN_FILE).get("size", run.size),
                        reviewer=_reviewer(scheme.open_run(earlier)))
        run.mark(f"The same diff was reviewed already; this is that review: {earlier}")
    if run.option("recording"):
        _copy_evidence(Path(run.option("recording")), run.dir)
    run.save()
    common.ticket_take(ticket, "review", run.data.get("project"), snap["repo_root"], run.data["chat_id"])
    return {"base": change["base"], "head": change["head"], "key": key}


def _copy_evidence(source: Path, folder: Path) -> list[tuple[Path, Path]]:
    shutil.copyfile(source / evidence.EVIDENCE_FILE, folder / evidence.EVIDENCE_FILE)
    copies = [(media, folder / media.relative_to(source)) for found in evidence.media_files(source) for media in found]
    for media, copy in copies:
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(media, copy)
    return copies


def _reuse_evidence(run: scheme.Run, earlier: Path) -> None:
    """The earlier review's recordings come with its report; the report names them by the earlier folder."""
    if not (earlier / evidence.EVIDENCE_FILE).is_file():
        return
    report = run.dir / scheme.REPORT_FILE
    text = report.read_text(encoding="utf-8")
    for media, copy in _copy_evidence(earlier, run.dir):
        text = text.replace(str(media), str(copy))
    report.write_text(text, encoding="utf-8")


def checkout(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    review, folder = run.data["review"], run.dir / CHECKOUT_DIR
    if not (folder / ".git").exists():
        _git(review["repo"], "worktree", "add", "--detach", str(folder), review["head"])
        if review["local"]:
            patch = subprocess.run(["git", "-C", review["repo"], "diff", "HEAD", "--binary"], capture_output=True, check=False)
            if patch.stdout:
                applied = subprocess.run(["git", "-C", str(folder), "apply", "--binary"], input=patch.stdout,
                                         capture_output=True, check=False)
                if applied.returncode != 0:
                    raise common.StepFailed(f"cannot apply the uncommitted changes: {applied.stderr.decode(errors='replace')[:300]}")
        with contextlib.suppress(Exception):
            run_dispatch.populate_worktree_dependencies(Path(review["repo"]), folder, hardlink=True)
    stands = run.data.setdefault("stand_dirs", [])
    if str(folder) not in stands:
        stands.append(str(folder))
    run.save()
    return {"checkout": str(folder)}


def _checks(path: str) -> list[dict[str, Any]]:
    value = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or []
    if not isinstance(value, list) or not all(isinstance(item, dict) and isinstance(item.get("argv"), list) for item in value):
        raise common.StepFailed(f"{path}: a list of {{name, cwd, argv}} is expected")
    return value


def _given_checks(run: scheme.Run) -> list[dict[str, Any]]:
    checks = _checks(run.option("checks_file")) if run.option("checks_file") else []
    # The tests that need what no job's sandbox has, such as Docker: the stand step names them, the tests step has it.
    return checks + (stand_place.read(run.dir / stand_place.STAND_FILE).get("tests") or [])


def _commands(checks: list[dict[str, Any]]) -> str:
    return "; ".join(f"`{shlex.join(map(str, item['argv']))}` in `{item.get('cwd') or '.'}`" for item in checks)


def _run_check(folder: Path, check: dict[str, Any]) -> dict[str, str]:
    cwd = folder / str(check.get("cwd") or ".")
    argv = [str(item) for item in check["argv"]]
    try:
        done = subprocess.run(argv, cwd=cwd, env=common.command_env(), capture_output=True, text=True,
                              timeout=CHECK_TIMEOUT_SECONDS, check=False)
        code, stdout, stderr = str(done.returncode), done.stdout, done.stderr
    except (OSError, subprocess.TimeoutExpired) as error:
        code, stdout, stderr = "not run", "", str(error)
    return {"name": str(check.get("name") or argv[0]), "command": f"`{shlex.join(argv)}` in `{cwd}`",
            "code": code, "output": stdout + stderr, "stdout": stdout, "stderr": stderr}


def _first_failure(output: str, stderr: str = "") -> str:
    """The first failure in a runner's output, whole: from the line that starts it to the line that starts the next."""
    combined = output + stderr
    lines = combined.splitlines()
    start = next((index for index, line in enumerate(lines) if FAILURE_START.match(line)), None)
    if start is None:
        if output.strip() and stderr.strip():
            out_tail = "\n".join(output.splitlines()[-FAILURE_TAIL_LINES:])
            err_tail = "\n".join(stderr.splitlines()[-FAILURE_TAIL_LINES:])
            return f"stdout:\n{out_tail}\n\nstderr:\n{err_tail}"
        return "\n".join(lines[-FAILURE_TAIL_LINES:])
    end = next((index for index in range(start + 1, len(lines)) if FAILURE_END.match(lines[index])), len(lines))
    return "\n".join(lines[start:end]).rstrip()


def _pr_checks(review: dict[str, Any]) -> str:
    """The pull request's checks in CI, one line each, and whether they ran on the reviewed head."""
    done = subprocess.run(["gh", "pr", "checks", str(review["pr"]), "--json", "name,state,bucket,link"],
                          cwd=review["repo"], capture_output=True, text=True, check=False)
    try:
        checks = json.loads(done.stdout or "null")
    except json.JSONDecodeError:
        checks = None
    if not isinstance(checks, list):
        return f"`gh pr checks {review['pr']}` gave no list: {(done.stderr or done.stdout).strip()[:500] or 'no output'}"
    ci_head = str((review.get("pr_info") or {}).get("headRefOid") or "")
    same = bool(ci_head) and ci_head == review["head"]
    lines = [f"On the reviewed head {review['head'][:12]}: a check that passed here need not run again."
             if same else f"On the pull request's head {ci_head[:12] or 'unknown'}, not the reviewed head "
                          f"{review['head'][:12]}: none of them counts for this review."]
    lines += [f"- {item.get('name')}: {item.get('bucket') or item.get('state')}"
              + (f" ({item['link']})" if item.get("link") else "") for item in checks] or ["none"]
    return "\n".join(lines)


def tests(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    folder, review = run.dir / CHECKOUT_DIR, run.data["review"]
    parts = ["# Tests of the change"]
    checks = _given_checks(run)
    reused_count, ran_count, reused_from = 0, 0, None
    if checks:
        section, failure, reused_count, ran_count, reused_from = verified_checks.run_review_checks(
            run, folder, review, checks,
            logs_dir=run.dir / TESTS_OUTPUT_DIR, run_check=_run_check, first_failure=_first_failure,
        )
        parts.append(section)
        if failure:
            parts.append(failure)
            # The reviewer did not wait for the tests, so the run claims a red check itself, for develop-task to fix.
            if _tests_beside(run):
                # A verifier may be unable to run the check; the warning names it to develop-task whatever the verdict.
                run.warn([f"a check did not pass on the clean copy of the change ({failure.splitlines()[0].lstrip('# ')}): "
                          f"{run.dir / 'tests.md'}"])
                excerpt = failure.lstrip("# ")
                if len(excerpt) > 2 * CLAIM_EXCERPT_CHARS:
                    excerpt = f"{excerpt[:CLAIM_EXCERPT_CHARS]}\n[...]\n{excerpt[-CLAIM_EXCERPT_CHARS:]}"
                F.save(run.dir / CLAIM_FILES[3][1], {"claims": [{
                    "kind": "defect", "severity": "P1", "title": "A check does not pass on a clean copy of the commit",
                    # One place for the claims of sibling reviews: one verifier may give them the same evidence.
                    "where": "the checks on a clean copy of the commit",
                    "what_happens": f"{excerpt}\n\nThe whole failure and the full logs: {run.dir / 'tests.md'}.",
                    "why_it_matters": "The commit does not pass its checks without what is only in the worktree.",
                    # The check of a fix gets the claim without tests.md, so the claim names the commands itself.
                    "how_to_check": f"On a clean copy of the commit run: {_commands(checks)}.",
                    "fix_direction": "Make the check pass on the commit alone."}]})
    else:
        parts.append("No commands were given to the run, and the stand step named no test that needs Docker. A test of the change that did not pass in CI on the reviewed "
                     "head still needs a run.")
    if review["pr"]:
        parts.append("## Checks of the pull request\n\n" + _pr_checks(review))
    names = _git(folder, "diff", "--name-only", review["base"], check=False).split()
    changed = [name for name in names if TEST_NAME.search(name)]
    parts.append("## Test files the change touches\n\n" + ("\n".join(f"- {name}" for name in changed) or "none"))
    (run.dir / "tests.md").write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    result: dict[str, Any] = {"test_files": len(changed), "reused_checks": reused_count, "ran_checks": ran_count}
    if reused_from:
        result["reused_from"] = reused_from
    return result


# The base of a review is the target branch as it was merged in, and what a resolution lost is not there either.
BEFORE_MERGE = """\
## A second base: the change before its merge

The target branch was merged into this change by hand. {before} is the change before that merge; read it with
`git show {before}:<path>`. Compare with it as well as with the base. What worked at {before} and does not now was
lost in the merge: that is a defect of this change, also when the base never had it, unless the target's own change
replaces it. A problem is older than the change, `on_base`, only when {before} has it too."""


def _prompt(run: scheme.Run, text: Path, *, diff: bool, criteria: bool, extra: list[str] = (),
            inputs: Path | None = None, reader: bool = True, search_ticket: bool = True) -> str:
    request = (run.dir / "ticket.md").read_text(encoding="utf-8").strip()
    parts = [text.read_text(encoding="utf-8").strip(), request if reader else wctx.without_tracker(request)]
    if common.answers_text(run):
        parts.append(common.answers_text(run))
    if diff and run.option("before_merge"):
        parts.append(BEFORE_MERGE.format(before=run.option("before_merge")))
    if criteria:
        parts += [(run.scheme.root / "criteria" / name).read_text(encoding="utf-8").strip() for name in CRITERIA]
    if diff:
        where = inputs or run.dir
        review_data = run.data.get("review") or {}
        if review_data.get("base") and review_data.get("head"):
            local = " (with uncommitted changes)" if review_data.get("local") else ""
            parts.append(f"Base revision: {review_data['base']}, head revision: {review_data['head']}{local}. "
                         "This is the base of the change; a base commit named in the Scope is outdated.")
        tested = f"; the test output is {where / 'tests.md'}" if (where / "tests.md").is_file() else ""
        parts.append(f"The diff is {where / 'diff.patch'}; the launch, with the changed files, is {where / 'launch.md'}{tested}.")
        if (where / TICKET_TEXT_FILE).is_file():
            how = "; search it for a named comment or detail rather than reading it through" if search_ticket else ""
            parts.append(f"The saved ticket text (description and comments) is {where / TICKET_TEXT_FILE}{how}.")
    return "\n\n".join([*parts, *extra]) + "\n"


_output = task_context.job_output


def _claims_dir(run: scheme.Run, name: str, folders: list[Path]) -> Path:
    """Where a reader job keeps each claim as it finds it: a fresh folder per job, noted in `folders`."""
    folder = run.dir / JOBS_DIR / f"{name}.claims"
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    folders.append(folder)
    return folder


def _kept_claims(folder: Path) -> list[dict[str, Any]]:
    """The claims a job wrote down before it stopped, in the order it found them; a file that
    is not a whole claim is skipped."""
    claims: list[dict[str, Any]] = []
    files = sorted(folder.glob("*.json"), key=lambda path: (not path.stem.isdigit(), int(path.stem) if path.stem.isdigit() else 0, path.name))
    for path in files:
        with contextlib.suppress(OSError, ValueError, F.FindingsError):
            claims += F.validate_claims({"claims": [json.loads(path.read_text(encoding="utf-8"))]})
    return claims


def _claims(run: scheme.Run, step: str, summary: dict[str, Any], file: str, folders: list[Path],
            *, attempts: list[str] | None = None) -> int:
    """Writes the claims of a step down. `folders` hold what its job, the last one, and those it replaced wrote on the way."""
    limited = bool(summary.get("stopped_at_limit")) or summary.get("execution_status") == "context_exhausted"
    problem = common.job_problem(summary)
    reported_unread = F.not_read_of(summary.get("output")) if not problem else None
    partial = limited and (problem is not None or bool(summary.get("checkpoint_outputs"))
                           or reported_unread is None or bool(reported_unread))
    unread = (reported_unread if reported_unread is not None else list(summary.get("warnings") or [])) if partial else []
    if partial and reported_unread is None:
        # An answer without `not_read` (older code or another role) listed unread areas in warnings.
        summary = {**summary, "warnings": []}
    replaced_by_folder = [_kept_claims(folder) for folder in folders[:-1]]
    replaced = [claim for items in replaced_by_folder for claim in items]
    kept_steps = set(run.data.get("kept_replaced_claims") or ())
    if replaced:
        kept_steps.add(step)
    else:
        kept_steps.discard(step)
    if sorted(kept_steps) != (run.data.get("kept_replaced_claims") or []):
        run.update(kept_replaced_claims=sorted(kept_steps))
    can_keep = (problem or limited or compaction.may_forget(summary)) and summary.get("execution_status") != "interrupted" and not run_dispatch.is_stopping()
    run.warn(compaction.report(summary))
    last_saved = _kept_claims(folders[-1]) if can_keep else []
    kept = F.add_saved(last_saved, replaced) if can_keep else []
    if problem and kept:
        # A reader that stopped at its limit, or whose last answer broke, still hands on
        # what it found up to then.
        run.warn(common.warnings_of([summary]))
        if not partial:
            run.mark(f"Partial review: the {step} step stopped early; its claims are the ones up to that point ({len(kept)}): {problem}.")
        claims, last_contributed = kept, bool(last_saved)
    else:
        try:
            claims = F.validate_claims(_output(run, summary))
        except F.FindingsError as error:
            raise common.StepFailed(f"{summary.get('job')}: {error}") from error
        last_contributed = bool(claims or last_saved)
    if not limited and reported_unread:
        run.warn([f"the {step} step names as not read: {'; '.join(reported_unread)}"])
    if limited and not partial:
        how = "was cut off" if summary.get("stopped_how") == "wrapup" else "was asked to finish"
        run.warn([f"the {step} step {how} at its context limit; it reported nothing left unread."])
    if partial or (problem and kept):
        if partial:
            run.mark(f"Partial review: the {step} step stopped at its context limit"
                     + (f" ({len(kept)} claims kept)" if problem and kept else "") + "; not read: "
                     + ("; ".join(unread) or "the job did not list what it skipped") + ".")
        run.update(partial_review=True)
    # What a job stopped at its limit wrote down, or handed on in a checkpoint, its last answer may not repeat.
    claims = F.add_saved(F.add_saved(claims, kept), replaced)
    for output in summary.get("checkpoint_outputs") or []:
        with contextlib.suppress(F.FindingsError):
            validated = F.validate_claims(output)
            last_contributed = last_contributed or bool(validated)
            claims = F.add_saved(claims, validated)
    if attempts and len(attempts) == len(folders):
        contributing = [att for att, items in zip(attempts[:-1], replaced_by_folder) if items]
        if last_contributed or not contributing:
            contributing.append(attempts[-1])
        verification.set_claim_attempts(run, contributing)
    unproven = F.unproven(claims)
    if unproven:
        run.warn([f"the {step} step does not say what it ran or how the base behaves for: {'; '.join(unproven)}"])
    (run.dir / file).write_text(yaml.safe_dump({"claims": claims}, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return len(claims)


def _reachable(run: scheme.Run) -> tuple[list[str], dict[str, Any] | None]:
    """What the reviewer can open by itself besides the tracker, and the place where the change runs."""
    review_data, place = run.data["review"], stand_place.running(run, run.data["review"]["head"])
    parsed = wctx.parse_pr_url(str(review_data["pr_info"].get("url") or ""))
    pr = [review_access.pull_request_note(review_data["pr"], parsed[1] if parsed else None)] if review_data["pr"] else []
    return [*pr, *stand_place.note(place)], place


def own_vendor(run: scheme.Run) -> str:
    """The vendor of the chat that started a review: the run's own is the reviewer's."""
    return run.data.get("caller_vendor") or agent_vendors.home_vendor()


def _beside(run: scheme.Run) -> list[str]:
    """The vendors that review the same change now. Each run is asked for its own, since it may have moved; one that has
    not started yet counts for the vendor it was given."""
    given = {**(run.option("beside") or {}), run.option("beside_run") or "": run.option("beside_vendor")}
    vendors = []
    for folder, vendor in given.items():
        file = Path(folder) / scheme.RUN_FILE
        data = wctx.load_yaml_mapping(file) if folder and file.is_file() else {}
        vendors.append((data.get(replacing.MOVED) or {}).get("review") or data.get("vendor") or vendor)
    return [vendor for vendor in vendors if vendor]


TESTS_RUNNING = ("## The tests of the change\n\nThese commands run on a clean copy of this commit beside your review, and "
                 "the run itself claims one that does not pass: {commands}. Do not wait for them, and do not run a test they "
                 "run only to see it pass; run one when a claim needs it. A test the change adds or edits that none of these "
                 "commands runs is yours to run.")


def review(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    folders: list[Path] = []
    attempts: list[str] = []
    note, place = _reachable(run)
    beside, repo = _tests_beside(run), run.data["review"]["repo"]
    if beside and not (run.dir / "tests.md").is_file():
        note = [*note, TESTS_RUNNING.format(commands=_commands(_given_checks(run)))]
    prompt = _prompt(run, job.text, diff=True, criteria=True, extra=note, reader=job.tracker, search_ticket=False)

    def run_review(job: common.Job, name: str) -> dict[str, Any]:
        # A copy made from the checkout links its packages and built libraries, which the tests may be rewriting.
        # develop-task's worktree lies in its closed run, and a linked package may lead back anywhere into it.
        summary = common.dispatch(
            run.dir / JOBS_DIR, job, name, prompt, workspace=repo if beside else str(run.dir / CHECKOUT_DIR),
            ref=run.data["review"]["head"] if beside else None, ephemeral_copy=True, output_schema=REVIEW_SCHEMA,
            read_dirs=[str(run.dir)], claims_dir=_claims_dir(run, name, folders), read_hosts=stand_place.hosts(place),
            open_dirs=[repo] if beside else None)
        attempts.append(verification.save_attempt_probes(run, summary.get("probes_dir"), name))
        return summary

    summary = replacing.dispatch(run, job, "review", "The review", run_review, beside=lambda: _beside(run))
    claims = _claims(run, "review", summary, CLAIM_FILES[0][1], folders, attempts=attempts)
    stand_place.warn_missed(run, place)
    visible = next((output["visible_change"] for output in [summary.get("output"), *reversed(summary.get("checkpoint_outputs") or [])]
                    if isinstance(output, dict) and isinstance(output.get("visible_change"), bool)), None)
    if visible is None:
        run.warn(["the review did not say whether a user can see the change, so nothing was recorded"])
    run.update(visible_change=visible is True)
    return {"jobs": [common.job_record(summary)], "claims": claims, "visible_change": run.data["visible_change"]}


def _known_review_claims(run: scheme.Run, *, repeat: bool = False) -> list[str]:
    review_claims = run.dir / CLAIM_FILES[0][1]
    if not review_claims.is_file():
        return []
    if repeat:
        return [f"## Claims the review already made\n\nThe review's claims are {review_claims}, numbered from R1 in "
                "their order. When a claim is one of them, still return it and set `same_as` to its number."]
    return [f"## Claims the review already made\n\nThe review's claims are {review_claims}. "
            "Skip any difference already covered there; return only what the review did not claim."]


def approach(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    review_data = run.data["review"]
    blind = task_context.dispatch_solution(
        run, job, run.dir / JOBS_DIR, "approach", (run.dir / BLIND_REQUEST_FILE).read_text(encoding="utf-8"),
        workspace=review_data["repo"], ephemeral_copy=True, ref=review_data["base"])
    scheme._check_stopping()
    try:
        text = task_context.solution_text(run, blind)
    except common.StepFailed as error:
        run.mark(f"No independent solution was made, so the change was not compared with one: {error}.")
        return {"jobs": [common.job_record(blind)], "skipped": str(error)}
    (run.dir / APPROACH_FILE).write_text(text, encoding="utf-8")
    return {"jobs": [common.job_record(blind)]}


MODE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["size", "reason"],
               "properties": {"size": {"type": "string", "enum": ["small", "standard", "hard"]}, "reason": {"type": "string"}}}


def mode(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    """The size of a review that was started without one, chosen by what the task is and never by the length of
    its diff. A job that gives no answer leaves the size the run began with."""
    prompt = _prompt(run, job.text, diff=True, criteria=False, reader=job.tracker)
    summary = replacing.dispatch(run, job, "mode", "The choice of the review's size", lambda job, name: common.dispatch(
        run.dir / JOBS_DIR, job, name, prompt, workspace=str(run.dir / CHECKOUT_DIR), output_schema=MODE_SCHEMA,
        read_dirs=[str(run.dir)]))
    answer = summary.get("output") if not common.job_problem(summary) else None
    size = answer.get("size") if isinstance(answer, dict) else None
    if size not in run.scheme.sizes:
        run.warn([f"nobody chose the size of the review ({common.job_problem(summary) or 'no usable answer'}); "
                  f"it stays {run.size}"])
        return {"jobs": [common.job_record(summary)], "size": run.size}
    run.update(size=size)
    launch = run.dir / "launch.md"
    launch.write_text(launch.read_text(encoding="utf-8").replace("- Size: standard;", f"- Size: {size};", 1), encoding="utf-8")
    run.mark(f"The run chose the size `{size}` itself: {str(answer.get('reason') or '').strip() or 'no reason given'} "
             "Start the review with `--size` to set it.")
    return {"jobs": [common.job_record(summary)], "size": size}


def approach_compare(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    text = (run.dir / APPROACH_FILE).read_text(encoding="utf-8").strip()
    prompt = _prompt(run, job.text, diff=True, criteria=True,
                     extra=[f"## The independent approach\n\n{text}", *_known_review_claims(run)], reader=job.tracker)
    folders: list[Path] = []
    compared = replacing.dispatch(run, job, "approach-compare", "The comparison with the independent solution",
                                  lambda job, name: common.dispatch(
        run.dir / JOBS_DIR, job, name, prompt, workspace=str(run.dir / CHECKOUT_DIR), output_schema=F.CLAIMS_SCHEMA,
        read_dirs=[str(run.dir)], claims_dir=_claims_dir(run, name, folders)))
    return {"jobs": [common.job_record(compared)],
            "claims": _claims(run, "approach-compare", compared, CLAIM_FILES[1][1], folders)}


def watch(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    videos, shots = evidence.media_files(run.dir)
    lines, frames = evidence.cut_frames(run, videos)
    if not shots and not frames:
        run.warn(["the recordings could not be split into frames and there are no screenshots; nobody watched them"])
        run.update(unwatched="no frames and no screenshots")
        return {"skipped": run.data["unwatched"]}
    media = "\n".join(["## The recordings", "", *lines, *(f"- Screenshot: {path}" for path in shots), "",
                       f"What each scenario was expected to show, and its Playwright assertions: {run.dir / evidence.EVIDENCE_FILE}. "
                       f"The change is checked out at {run.dir / CHECKOUT_DIR}."])
    folders: list[Path] = []
    prompt = _prompt(run, job.text, diff=True, criteria=False, extra=[media, *_known_review_claims(run, repeat=True)],
                     reader=job.tracker)
    summary = replacing.dispatch(run, job, "watch", "The look at the recordings", lambda job, name: common.dispatch(
        run.dir / JOBS_DIR, job, name, prompt, workspace=str(run.dir / CHECKOUT_DIR), output_schema=F.WATCH_SCHEMA,
        read_dirs=[str(run.dir)], claims_dir=_claims_dir(run, name, folders)))
    try:
        claims = _claims(run, "watch", summary, CLAIM_FILES[2][1], folders)
    except common.StepFailed as error:
        run.warn([f"nobody watched the recordings: {error}"])
        run.update(unwatched=str(error))
        return {"jobs": [common.job_record(summary)], "skipped": str(error)}
    return {"jobs": [common.job_record(summary)], "claims": claims}


def _review_ref(value: Any, count: int) -> int:
    match = re.fullmatch(r"R(\d+)", str(value or ""), re.I)
    number = int(match.group(1)) if match else 0
    return number if 0 < number <= count else 0


def _resolve_same_as(claim: dict[str, Any], reviewed: list[dict[str, Any]]) -> None:
    """A watch claim names a review claim as R<n>, by its place in the review's list; the report knows it by its id.
    Only a claim of its kind is the same finding: a failure on the screen is not a cut or a missing test."""
    number = _review_ref(claim.get(F.SAME_AS), len(reviewed))
    if claim.get("source") == "watch" and number and reviewed[number - 1]["kind"] == claim["kind"]:
        claim[F.SAME_AS] = reviewed[number - 1]["id"]
    else:
        del claim[F.SAME_AS]


def _claim_files(run: scheme.Run) -> tuple[dict[str, Any], str]:
    """The claims the steps wrote down, and the digest the findings built from them carry."""
    sources = {source: F.load(run.dir / file) for source, file in CLAIM_FILES if (run.dir / file).is_file()}
    return sources, hashlib.sha256(json.dumps(sources, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _merged(run: scheme.Run) -> dict[str, Any]:
    sources, digest = _claim_files(run)
    path = run.dir / FINDINGS_FILE
    findings = F.load(path)
    if findings.get("from") != digest:
        findings = {"from": digest, "claims": []}
        reviewed: list[dict[str, Any]] = []
        for source, value in sources.items():
            incoming = value["claims"]
            if source == "approach":
                incoming = [item for item in incoming if not _review_ref(item.get(F.SAME_AS), len(reviewed))]
            added = F.add_claims(findings, incoming, source)
            if source == "review":
                reviewed = added
            for claim in added:
                if F.SAME_AS in claim:
                    _resolve_same_as(claim, reviewed)
        F.save(path, findings)
    return findings


def _verifier_inputs(run: scheme.Run, name: str, claims: list[dict[str, Any]]) -> tuple[Path, list[str]]:
    """The verifier reads only these copies: the run folder also holds the claims with their severity.
    Each verifier gets a folder of its own: parallel sandboxes that mount one folder race on it."""
    inputs = run.dir / VERIFIER_INPUTS_DIR / name
    inputs.mkdir(parents=True, exist_ok=True)
    watched = [claim for claim in claims if claim.get("source") == "watch"]
    for file in ("diff.patch", "launch.md", "tests.md", TICKET_TEXT_FILE, *([evidence.EVIDENCE_FILE] if watched else [])):
        if (run.dir / file).is_file():
            shutil.copyfile(run.dir / file, inputs / file)
    for claim in watched:
        evidence.watch_inputs(run, claim, inputs)
    return inputs, verification.stage_run_probes(run, claims, inputs)


def _verify_prompt(run: scheme.Run, job: common.Job, claims: list[dict[str, Any]], repeats: list[dict[str, Any]],
                   inputs: Path, probe_notes: list[str], place: dict[str, Any] | None) -> str:
    seen: list[str] = []
    if any(claim.get("source") == "watch" for claim in (*claims, *repeats)):
        copies = sorted(str(path) for path in inputs.rglob("*") if path.is_file() and path.suffix != ".patch"
                        and path.name not in ("launch.md", "tests.md", TICKET_TEXT_FILE)
                        and not path.is_relative_to(inputs / verification.PROBES_DIR))
        seen = ["## The recording\n\nA claim seen in the recording names its moment. The run folder's evidence is copied "
                f"here; a path such a claim names under the run folder is the copy at the same path under {inputs}. What "
                f"each scenario expected is in {inputs / evidence.EVIDENCE_FILE}; the frames near each claim's moment are named by "
                "their second.\n\n" + "\n".join(f"- {path}" for path in copies)]
    return _prompt(run, job.text, diff=True, criteria=False,
                   extra=[*(F.verifier_packet(claim, [item for item in repeats if item[F.SAME_AS] == claim["id"]])
                            for claim in claims), *probe_notes, *seen, *stand_place.note(place)],
                   inputs=inputs, reader=job.tracker)


def _verify(run: scheme.Run, job: common.Job, findings: dict[str, Any]) -> list[dict[str, Any]]:
    """Has the claims that have no verdict yet checked; returns the records of the jobs."""
    repeated = F.repeats(findings)
    pending = [claim for claim in findings["claims"]
               if claim["id"] in F.unverified(findings) and claim["id"] not in repeated]
    place = stand_place.running(run, run.data["review"]["head"]) if pending else None
    raiser: str | None = None
    if pending:
        raisers = verification.claim_raisers(run, pending)
        raiser = raisers[0]
        author = ((run.option("main_vendor") or own_vendor(run))
                  if (run.option("for_develop") or (run.data.get("review") or {}).get("local")) else None)
        avoid = set(raisers) | ({author} if author else set())
        lead = ([v for v in vendor_routing.other_vendors(raiser) if v not in avoid]
                or [v for v in vendor_routing.other_vendors(raiser) if v not in set(raisers)])
        vendor, model, effort = run.second_model(verification.WHAT, *job.tier, own=raiser, lead=lead, used=raisers[1:])
        if run.data.get("lower_models") and vendor == run.vendor():
            model, effort = common.lower_job_model(model, job.tier[1])
        job = dataclasses.replace(job, vendor=vendor, model=model, effort=effort)

    def call(name: str, claims: list[dict[str, Any]]) -> dict[str, Any]:
        repeats = [claim for claim in findings["claims"] if repeated.get(claim["id"]) in [item["id"] for item in claims]]
        inputs, probe_notes = _verifier_inputs(run, name, [*claims, *repeats])
        return {"prompt": _verify_prompt(run, job, claims, repeats, inputs, probe_notes, place), "workspace": str(run.dir / CHECKOUT_DIR),
                "read_dirs": [str(inputs)], "read_hosts": stand_place.hosts(place),
                # The copy links its packages and built libraries here, and tests.md names the full output of each command.
                "open_dirs": [str(folder) for folder in (run.dir / CHECKOUT_DIR, run.dir / TESTS_OUTPUT_DIR) if folder.is_dir()]}

    asked = verification.ask(run, job, run.dir / JOBS_DIR, "verify", pending, call, own=raiser)
    stand_place.warn_missed(run, place)
    for claim_id, value in asked.verdicts.items():
        F.record_verdict(findings, claim_id, value)
    F.share_verdicts(findings)
    F.save(run.dir / FINDINGS_FILE, findings)
    if asked.stopped:
        raise common.Stop("not every finding was checked: " + "; ".join(asked.stopped))
    return asked.jobs


def _watch_again(run: scheme.Run, findings: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Has the chat record once more what the confirmed claims about the recording say it lacks, and watches the new
    recording. Returns the findings with the new watch claims in place of the earlier claims about the recording, the
    jobs and the turns."""
    again, first = run.data.get("recorded_again"), run.dir / evidence.FIRST_EVIDENCE_FILE
    if not again:
        evidence.write_missing(run.dir, evidence.gap_lines(F.recording_gaps(findings)))
        again = {"walked": evidence.names(run.dir)}
        run.update(recorded_again=again)
        (run.dir / evidence.EVIDENCE_FILE).replace(first)

    def check(_path: Path) -> None:
        evidence.check_recording(run.dir)
        if evidence.recording(run.dir).get("status") == "done":
            evidence.check_keeps(run.dir, again["walked"])

    turns = scheme.ask_chat(run, run.scheme.root / "steps" / "evidence.md", run.dir / evidence.EVIDENCE_FILE,
                            [*CHAT_FILES["evidence"](run), run.dir / evidence.MISSING_FILE, first], check)
    if reason := evidence.skipped_reason(run.dir):
        # The report and a later review of this diff keep the recording that was made.
        run.mark(f"The recording could not be made again: {reason}")
        first.replace(run.dir / evidence.EVIDENCE_FILE)
        watched = {}
    else:
        step = next(step for step in run.scheme.steps if step.name == "watch")
        watched = watch(run, step, run.job(step))
    # A recording not made or not watched leaves the earlier claims, and with them what is still missing.
    if "claims" in watched:
        # The code is what the first recording showed: only what was said about the recording is replaced.
        kept = [claim for claim in findings["claims"] if not F.of_recording(claim)]
        proven = [claim for claim in kept if claim["source"] == "watch"
                  and claim["result"]["verdict"] in ("confirmed", "needs_a_decision")]
        new = F.add_saved(proven, F.load(run.dir / CLAIM_FILES[2][1])["claims"])[len(proven):]
        # What the first recording could not prove and this one says again is checked on this one.
        doubted = [claim for claim in kept if claim["source"] == "watch" and claim not in proven]
        unsaid = F.add_saved(new, doubted)[len(new):]
        kept = [claim for claim in kept if claim not in doubted or claim in unsaid]
        findings = {"from": _claim_files(run)[1], "claims": kept}
        said = set()
        for claim in F.add_claims(findings, new, "watch"):
            if F.SAME_AS in claim:
                _resolve_same_as(claim, [item for item in kept if item["source"] == "review"])
                if not F.of_recording(claim):
                    said.add(claim.get(F.SAME_AS))
        # A repeat takes the verdict of the claim it repeats, which was given without this recording: where that did
        # not prove the claim, both are checked now.
        for claim in kept:
            if claim["id"] in said and claim.get("result", {}).get("verdict") not in ("confirmed", "needs_a_decision"):
                claim.pop("result", None)
        F.save(run.dir / FINDINGS_FILE, findings)
    run.update(recorded_again={**again, "done": True})
    return findings, watched.get("jobs") or [], turns


def verify_findings(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    findings = _merged(run)
    jobs, turns = _verify(run, job, findings), []
    again = run.data.get("recorded_again") or {}
    # Once for a review; the review of a recording that develop-task starts is repeated by develop-task itself.
    if not run.option("recording") and not again.get("done") and (again or F.recording_gaps(findings)):
        findings, watched, turns = _watch_again(run, findings)
        jobs += watched + _verify(run, job, findings)
    (run.dir / BLOCKS_FILE).write_text(
        F.render(findings, partial=bool(run.data.get("partial_review")) or bool(evidence.skipped_reason(run.dir))),
        encoding="utf-8",
    )
    return {"jobs": jobs, "claims": len(findings["claims"]), **({"turns": turns} if turns else {})}


def _check_stand(run: scheme.Run) -> None:
    stand_place.check(run.dir / stand_place.STAND_FILE, run.data["review"]["head"], checkout=run.dir / CHECKOUT_DIR,
                      pull_request=bool(run.data["review"].get("pr")))


def _check_report(run: scheme.Run) -> None:
    findings = F.load(run.dir / FINDINGS_FILE)
    report = (run.dir / scheme.REPORT_FILE).read_text(encoding="utf-8")
    partial = bool(run.data.get("partial_review"))
    F.check_report(findings, report, partial=partial)
    common.check_no_disposable_links(report, run.dir, (CHECKOUT_DIR,))
    if partial and "partial review" not in report.partition("### Verdict")[2].lower():
        raise ValueError("a job stopped at its context limit: the Verdict must say `partial review: not read <what>`")
    if evidence.skipped_reason(run.dir) and F._written_verdict(report) == "ready":
        raise ValueError(
            "visual evidence was skipped (blocker for Ready): "
            "the Verdict cannot be `ready`; use `cannot tell`, `ready after fixes`, or `not ready`"
        )


def _check_evidence(run: scheme.Run) -> None:
    evidence.check_recording(run.dir, may_be_needless=not run.data.get("visible_change"))
    if skipped := evidence.skipped_reason(run.dir):
        run.mark(f"Visual evidence skipped (blocker for Ready): {skipped}")


STEPS = {"context": context, "checkout": checkout, "tests": tests}
AGENTS = {"mode": mode, "review": review, "approach": approach, "approach-compare": approach_compare, "watch": watch,
          "verify-findings": verify_findings}
WITHOUT = {stand_place.STEP: stand_place.without}
VALIDATORS = {stand_place.STEP: _check_stand, "evidence": _check_evidence, "report": _check_report}
CHAT_FILES = {
    stand_place.STEP: lambda run: [run.dir / "ticket.md", run.dir / "launch.md", run.dir / "diff.patch"],
    "evidence": lambda run: [
        run.dir / scheme.RUN_FILE, run.dir / stand_place.STAND_FILE, run.scheme.root / "steps" / f"{stand_place.STEP}.md",
        run.dir / "ticket.md", run.dir / "launch.md", run.dir / "diff.patch", run.dir / "tests.md",
        run.scheme.root.parent / "visual-evidence" / "SKILL.md",
    ],
    "report": lambda run: [
        run.dir / "ticket.md", run.dir / "launch.md", run.dir / "diff.patch", run.dir / "tests.md", run.dir / APPROACH_FILE,
        run.dir / stand_place.STAND_FILE, run.dir / evidence.EVIDENCE_FILE, run.dir / BLOCKS_FILE, *(run.scheme.root / "criteria" / name for name in CRITERIA),
        run.scheme.root / "SKILL.md",
    ],
}


def stop_report(run: scheme.Run, status: str, text: str) -> str:
    findings_path = run.dir / FINDINGS_FILE
    if status == "completed" and run.option("for_develop") and findings_path.is_file():
        findings = F.load(findings_path)
        partial = bool(run.data.get("partial_review")) or bool(F.recording_gaps(findings))
        # The run's warnings go under Details.
        return f"{F.render(findings, partial=partial)}\n### Details\n\nnone\n\n---\n\n### Verdict\n\n{F.ready_word(findings, partial=partial)}\n"
    question = text if status == "needs_user_input" else "none"
    reason = "" if status == "needs_user_input" else text
    return "\n".join([
        "### Findings", "", "none", "",
        "### Needs from you", "", question, "",
        "---", "",
        "### Not checked", "", "none", "",
        "### Details", "", *([f"**Why it stopped:** {reason}", ""] if reason else []),
        f"**How the review ran:** {scheme.status_text(run)}", "",
        "---", "",
        "### Verdict", "", f"cannot tell: the review run ended as {status} before its report.", "",
    ])


def finish(run: scheme.Run, status: str) -> None:
    common.ticket_release(run.data.get("ticket"), f"review {status}", run.data.get("chat_id") or "")
    folder = run.dir / CHECKOUT_DIR
    if status != "completed":
        # The stand went with the run; a continued one needs it again until its claims are verified.
        if scheme.forget(run, stand_place.STEP, unless_done="verify-findings"):
            stand_place.forget(run.dir / stand_place.STAND_FILE)
    elif (folder / ".git").exists():
        common.remove_checkout(run.data["review"]["repo"], folder)


def _absolute(args: argparse.Namespace) -> None:
    for name in FILE_OPTIONS:
        value = getattr(args, name, None)
        if value:
            setattr(args, name, str(Path(value).expanduser().resolve()))


def _pair(args: argparse.Namespace) -> tuple[Path, list[Path]]:
    parent = common.make_run_dir("review-task", args.target or Path(args.workspace).name, args.run_dir)
    first, moved = agent_vendors.vendor_name(args.vendor) if args.vendor else vendor_routing.normalize_order()[0], None
    if not args.for_develop:
        first, moved = scheme.chat_vendor("review-task", first, args.tier_ceiling)
    options = {name: getattr(args, name, None) for name in FILE_OPTIONS}
    children = []
    for (name, role), vendor, (beside, _role) in zip(PAIR_DIRS, (first, common.other_vendor(first)), reversed(PAIR_DIRS)):
        children.append(scheme.create("review-task", target=args.target, workspace=args.workspace, size=args.size,
                                      vendor=vendor, ceiling=args.tier_ceiling, headless=True,
                                      run_dir=str(parent / name), project=None,
                                      options={**options, "pair_role": role, "beside_run": str(parent / beside),
                                               "beside_vendor": common.other_vendor(first) if role == "primary" else first,
                                               "for_develop": args.for_develop,
                                               "base": args.base, "pr": args.pr,
                                               "main_vendor": first if role == "secondary" else None},
                                      extra={"marks": [moved]} if moved and role == "primary" else None))
    return parent, children


def _reviewer(run: scheme.Run) -> dict[str, Any]:
    """The job whose claims the report of this run holds; empty when no record says."""
    # A reused report keeps it: the run that made it may be removed by now.
    if run.data.get("reused"):
        return run.data.get("reviewer") or {}
    # The run records the attempts that gave its claims; a repeated attempt has a number that its job has not.
    attempt = ((run.data.get("probes") or {}).get("attempts") or ["review"])[-1]
    summary = run.dir / JOBS_DIR / f"{re.sub(r'-[0-9]+$', '', attempt)}.yaml"
    return common.job_record(wctx.load_yaml_mapping(summary)) if summary.is_file() else {}


def reviewed(reviews: list[tuple[Path, str]]) -> tuple[list[str], dict[str, str] | None] | None:
    """What the run that compares reviews is told about them, each given as its run folder and the path of its report,
    and the `repo` and `ref` of the copy it works in. No copy when they read uncommitted local changes; None when a
    folder is not the run of a review."""
    lines, read = [], []
    for folder, report in reviews:
        review = (wctx.load_yaml_mapping(folder / scheme.RUN_FILE).get("review")
                  if (folder / scheme.RUN_FILE).is_file() else None)
        if not review:
            return None
        run = scheme.open_run(folder)
        job = _reviewer(run)
        agent = agent_vendors.label(job.get("vendor") or run.vendor())
        model = agent_models.format_tier(job["model"], job["effort"]) if job.get("model") else "model not recorded"
        lines.append(f"- {agent}, {model}: {report}")
        read.append((agent, review))
    if len({review["head"] for _, review in read}) > 1:
        lines.append("The reviews read different commits: "
                     + ", ".join(f"{agent} read {review['head']}" for agent, review in read) + ".")
    if any(review["local"] for _, review in read):
        return lines, None
    copy = {"repo": read[0][1]["repo"], "ref": read[0][1]["head"]}
    return [*lines, "", f"You work in a disposable copy of {copy['repo']} at commit {copy['ref']}."], copy


def _compare(parent: Path, target: str, runs: list[scheme.Run]) -> str | None:
    folder = parent / COMPARE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    prompt = folder / "prompt.md"
    lines, copy = reviewed([(run.dir, run.data["report_path"]) for run in runs])
    prompt.write_text("\n".join([f"/cross-review analyze {target}", "", "The two independent review reports:", *lines]) + "\n",
                      encoding="utf-8")
    place = ({"workspace": copy["repo"], "ref": copy["ref"], "worktree": f"cross-analysis-{secrets.token_hex(4)}",
              "ephemeral_worktree": True} if copy else {"workspace": runs[0].workspace})
    vendor = runs[0].vendor()
    model, effort = common.model_for(vendor, "T2", "medium", None)
    with contextlib.suppress(Exception):
        _code, output = run_chat.start(**place, model=model, effort=effort, prompt_file=str(prompt),
                                       vendor=vendor, run_dir=str(folder), name=f"cross-analysis:{target}",
                                       access="no_writes", timeout_minutes=30.0, profile="standard",
                                       ignore_reserve=True, extra_env={})
        result = (yaml.safe_load(output) or {}).get("result")
        if result and Path(result).is_file():
            return Path(result).read_text(encoding="utf-8").strip()
    return None


def run_pair(args: argparse.Namespace) -> tuple[int, Path]:
    parent, folders = _pair(args)
    nested_call = scheme._is_nested_stop()
    with scheme._capture_signals():
        try:
            scheme._check_stopping()
            codes = common.dispatch_many([lambda folder=folder: scheme.drive(scheme.open_run(folder)) for folder in folders])
            scheme._check_stopping()
            runs = [scheme.open_run(folder) for folder in folders]
            done = [run for run in runs if run.data.get("status") == "completed"]
            analysis = _compare(parent, args.target or "local", done) if len(done) == 2 and not args.no_analysis else None
            scheme._check_stopping()
        except (scheme._Stopped, KeyboardInterrupt) as stopped:
            reason = str(stopped) or "stopped by KeyboardInterrupt"
            run_dispatch.terminate_active()
            for folder in folders:
                run = scheme.open_run(folder)
                if run.data.get("status") in ("created", "running"):
                    scheme._stop_tree(run, reason)
            if nested_call:
                raise
            return scheme.EXIT_FAILED, parent / scheme.REPORT_FILE
    parts = [analysis] if analysis else []
    if not analysis and not args.no_analysis:
        parts.append("> The two reviews were not compared: " + (
            "the comparing run gave no result." if len(done) == len(runs) else "one of them did not finish."))
    for run in runs:
        body = Path(run.data["report_path"]).read_text(encoding="utf-8").strip() if run.data.get("report_path") else ""
        parts.append(f"## Independent Review: {agent_vendors.label(run.vendor())} ({run.data.get('status')})\n\n{body}")
    report = parent / scheme.REPORT_FILE
    report.write_text("\n\n---\n\n".join(parts) + "\n", encoding="utf-8")
    code = scheme.EXIT_STOP if scheme.EXIT_STOP in codes else scheme.EXIT_DONE if len(done) == len(runs) else scheme.EXIT_FAILED
    wctx.save_yaml_atomic(parent / PAIR_FILE, {"runs": [str(folder) for folder in folders], "codes": codes,
                                               "report_path": str(report), "analysis": bool(analysis)})
    target = wctx.parse_target(args.target)
    common.report_add(args.project, target.get("ticket"), "analysis" if analysis else REPORT_KIND, report,
                      next((pr for run in runs if (pr := (run.data.get("review") or {}).get("pr"))), None))
    return code, report


def _check_pr_option(args: argparse.Namespace) -> None:
    try:
        target = wctx.parse_target(args.target)
    except ValueError as error:
        raise scheme.SchemeError(str(error)) from error
    if not args.pr:
        return
    if target["kind"] != "ticket":
        raise scheme.SchemeError("--pr goes with a ticket target: agent-review start <ticket> --pr <URL>")
    if not wctx.parse_pr_url(args.pr):
        raise scheme.SchemeError(f"--pr needs the full URL of the pull request, got {args.pr!r}")
    args.pr = args.pr.strip()


def launch(args: argparse.Namespace) -> int | None:
    _absolute(args)
    _check_pr_option(args)
    # Without a size a single review chooses it by the task (the `mode` step); the two of a pair stay alike.
    given, fixed = getattr(args, "size", None), args.cross or getattr(args, "pair_role", None) or getattr(args, "for_develop", False)
    args.size_open, args.size = given is None and not fixed, given or "standard"
    if not args.cross:
        return None
    code, report = run_pair(args)
    if report.is_file():
        print(f"review pair finished: {report}")
    return code
