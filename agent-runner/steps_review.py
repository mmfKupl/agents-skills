"""The steps of review-task: the change and its context, a disposable checkout, the tests,
one reviewer and an independent approach, a verifier per claim, then the report chat.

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
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

import agent_vendors
import findings as F
import review_access
import run_chat
import run_dispatch
import scheme
import steps_common as common
import task_context
import vendor_routing
import workflow_context as wctx

PROG = "agent-review"
REPORT_KIND = "review"
CHECKOUT_DIR = "checkout"
VERIFIER_INPUTS_DIR = "verifier-inputs"
JOBS_DIR = "jobs"
PAIR_DIRS = (("first", "primary"), ("second", "secondary"))
COMPARE_DIR = "compare"
PAIR_FILE = "pair.yaml"
FINDINGS_FILE = "findings.yaml"
BLIND_REQUEST_FILE = "approach-request.md"
BLOCKS_FILE = "findings-blocks.md"
REUSED_FILES = (scheme.REPORT_FILE, FINDINGS_FILE, BLOCKS_FILE)
CRITERIA = ("simplicity.md", "tests.md", "cost.md")
CLAIM_FILES = (("review", "claims-review.yaml"), ("approach", "claims-approach.yaml"), ("watch", "claims-watch.yaml"))
EVIDENCE_FILE = "evidence.yaml"
WATCH_FRAMES_DIR = "watch-frames"
WATCH_FRAMES_FILE = "watch-frames.yaml"
# The frames a verifier of a watch claim gets: those this many seconds around the moment the claim names.
WATCH_WINDOW_SECONDS = 3
MEDIA_POINT = re.compile(r"^(?P<video>.*?)\s*@\s*(?P<minutes>\d+):(?P<seconds>\d+(?:\.\d+)?)\s*$")
TEST_NAME = re.compile(r"(^|[/_.-])(tests?|specs?)([/_.-]|$)", re.I)
CHECK_TIMEOUT_SECONDS = 1800
TESTS_OUTPUT_DIR = "tests-output"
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
FILE_OPTIONS = ("request_file", "notes_file", "checks_file", "decisions_file", "scope_file")
OPTIONS: list[tuple[str, dict[str, Any]]] = [
    ("--request-file", {"help": "the requirement the change answers"}),
    ("--notes-file", {"help": "notes from whoever started the review"}),
    ("--checks-file", {"help": "YAML list of {name, cwd, argv}: the commands that test the change"}),
    ("--decisions-file", {"help": "decisions the task's owner already took or accepted as a risk, which the review does not "
                                    "reopen; the author's own explanations go in --notes-file"}),
    ("--scope-file", {"help": "the Scope of the task; by default the newest local Scope of the ticket"}),
    ("--pair-role", {"choices": ("primary", "secondary")}),
    ("--main-vendor", {"choices": agent_vendors.NAMES, "help": "with --pair-role: the vendor the first review runs on, "
                                                               "which this one keeps away from"}),
    ("--cross", {"action": "store_true", "help": "two runs, one per vendor, and a comparing chat"}),
    ("--no-analysis", {"action": "store_true", "help": "with --cross: no comparing chat"}),
    ("--for-develop", {"action": "store_true", "help": "a step of develop-task: findings only, no report chat"}),
    ("--base", {"help": "the base the change is measured from; by default the repository's main branch"}),
    ("--pr", {"help": "with a ticket target: the URL of the ticket's pull request, when the run cannot find it"}),
]


def _evidence(folder: Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load((folder / EVIDENCE_FILE).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return value if isinstance(value, dict) else {}


def _in_folder(folder: Path, value: Any) -> Path | None:
    """A file evidence.yaml names by its path relative to the run folder, or None."""
    if not isinstance(value, str) or not value.strip() or Path(value).is_absolute() or ".." in Path(value).parts:
        return None
    path = folder / value.strip()
    return path if path.is_file() and path.resolve().is_relative_to(folder.resolve()) else None


def _evidence_skipped(folder: Path) -> str:
    evidence = _evidence(folder)
    return str(evidence.get("reason") or "").strip() if evidence.get("status") == "skipped" else ""


def _evidence_media(folder: Path) -> tuple[list[Path], list[Path]]:
    """The videos and the screenshots that evidence.yaml lists, each a file in the run folder."""
    evidence = _evidence(folder)
    scenarios = evidence.get("scenarios") if evidence.get("status") == "done" else None
    videos: list[Path] = []
    shots: list[Path] = []
    for scenario in scenarios if isinstance(scenarios, list) else []:
        if not isinstance(scenario, dict):
            continue
        for value, found in ([scenario.get("video")], videos), (scenario.get("screenshots") or [], shots):
            for item in value if isinstance(value, list) else []:
                path = _in_folder(folder, item)
                if path and path not in found:
                    found.append(path)
    return videos, shots


CONDITIONS = {
    "reused": lambda run: bool(run.data.get("reused")),
    "for_develop": lambda run: bool(run.option("for_develop")),
    "needs_evidence": lambda run: (bool(run.data.get("visible_change")) and not run.option("for_develop")
                                   and run.option("pair_role") != "secondary"),
    "evidence_media": lambda run: any(_evidence_media(run.dir)),
}


def default_vendor() -> str:
    return vendor_routing.normalize_order()[0]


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
    base = _git(repo, "merge-base", snap["base_ref"], "HEAD").strip()
    branch = f"The branch under review: {snap['branch']}." if snap["branch"] not in ("", "HEAD") else None
    return {"pr": None, "pr_info": {}, "head": snap["head_sha"], "base": base, "local": True, "branch": branch,
            "diff": _git(repo, "diff", base)}


def _write_request(run: scheme.Run, ticket: str | None, change: dict[str, Any]) -> None:
    """The request as the jobs read it, and its blind copy for the independent approach."""
    info = change["pr_info"]
    named = (f"## Pull request #{change['pr']}: {info.get('title', '')}\n\nBranch {info.get('headRefName', '')} "
             f"into {info.get('baseRefName', '')}." if info else change["branch"] or "")
    body = "\n\n" + wctx.fence_untrusted(str(info.get("body") or ""), "pull request description") if info else ""
    request, notes, decisions = (task_context.read(run.option(name)) for name in ("request_file", "notes_file", "decisions_file"))
    scope = task_context.scope_text(run.workspace, ticket, run.option("scope_file"))
    (run.dir / "ticket.md").write_text(task_context.request_text(
        ticket=ticket, request=request, scope=scope, decisions=decisions, notes=notes, change=named + body, judging=True,
        ticket_text=task_context.read(run.option("ticket_file"))),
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
    vendor, second = run.vendor(), run.option("pair_role") == "secondary"
    own = run.option("main_vendor") or (common.other_vendor(vendor) if second else agent_vendors.home_vendor())
    if vendor == own and not second:
        return
    effort = _review_step(run).tier(run.size)["effort"]
    seat = run.review_seats(1, own=own, effort=effort, lead=[vendor], used=[own] if second else [],
                            gap=run.chat_gap if run.holds_chat else None)[0]
    if seat.vendor is None:
        raise common.StepFailed(f"no review can run: {seat.moved}")
    if seat.moved:
        run.data.update(vendor=seat.vendor, lower_models=seat.lower)
        run.mark(f"{'Second review of the pair' if second else 'Review'} {vendor_routing.seat_note(seat, own)}")
    run.save()


def _key(run: scheme.Run, change: dict[str, Any], ticket: str | None) -> str:
    texts = [task_context.read(run.option(name)) for name in ("request_file", "notes_file", "decisions_file", "ticket_file")]
    texts.append(task_context.scope_text(run.workspace, ticket, run.option("scope_file")))
    payload = json.dumps([ticket, change.get("base"), change["diff"], texts, run.size, run.vendor(), bool(run.data.get("lower_models")),
                          bool(run.option("for_develop")), run.option("pair_role") == "secondary"])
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
        run.data["reused"] = str(earlier)
        run.mark(f"The same diff was reviewed already; this is that review: {earlier}")
    run.save()
    common.ticket_take(ticket, "review", run.data.get("project"), snap["repo_root"], run.data["chat_id"])
    return {"base": change["base"], "head": change["head"], "key": key}


def _reuse_evidence(run: scheme.Run, earlier: Path) -> None:
    """The earlier review's recordings come with its report; the report names them by the earlier folder."""
    if not (earlier / EVIDENCE_FILE).is_file():
        return
    shutil.copyfile(earlier / EVIDENCE_FILE, run.dir / EVIDENCE_FILE)
    report = run.dir / scheme.REPORT_FILE
    text = report.read_text(encoding="utf-8")
    for media in [path for found in _evidence_media(earlier) for path in found]:
        copy = run.dir / media.relative_to(earlier)
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(media, copy)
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
    if run.option("checks_file"):
        logs = run.dir / TESTS_OUTPUT_DIR
        logs.mkdir(exist_ok=True)
        results = [_run_check(folder, check) for check in _checks(run.option("checks_file"))]
        lines = []
        for number, result in enumerate(results, 1):
            log = logs / f"{number}-{re.sub(r'[^A-Za-z0-9_.-]+', '-', result['name']).strip('-') or 'check'}.log"
            log.write_text(result["output"], encoding="utf-8")
            outcome = "passed" if result["code"] == "0" else "failed"
            lines.append(f"- {result['name']}: {outcome}, exit {result['code']}; {result['command']}; full output: {log}")
        parts.append("## Commands given to the run\n\n" + "\n".join(lines))
        failed = next((result for result in results if result["code"] != "0"), None)
        if failed:
            parts.append(f"## First failure: {failed['name']}\n\n```\n"
                         f"{_first_failure(failed['stdout'], failed['stderr'])}\n```")
    else:
        parts.append("No commands were given to the run. A test of the change that did not pass in CI on the reviewed "
                     "head still needs a run.")
    if review["pr"]:
        parts.append("## Checks of the pull request\n\n" + _pr_checks(review))
    names = _git(folder, "diff", "--name-only", review["base"], check=False).split()
    changed = [name for name in names if TEST_NAME.search(name)]
    parts.append("## Test files the change touches\n\n" + ("\n".join(f"- {name}" for name in changed) or "none"))
    (run.dir / "tests.md").write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    return {"test_files": len(changed)}


# The base of a review is the target branch as it was merged in, and what a resolution lost is not there either.
BEFORE_MERGE = """\
## A second base: the change before its merge

The target branch was merged into this change by hand. {before} is the change before that merge; read it with
`git show {before}:<path>`. Compare with it as well as with the base. What worked at {before} and does not now was
lost in the merge: that is a defect of this change, also when the base never had it, unless the target's own change
replaces it. A problem is older than the change, `on_base`, only when {before} has it too."""


def _prompt(run: scheme.Run, text: Path, *, diff: bool, criteria: bool, extra: list[str] = (),
            inputs: Path | None = None, reader: bool = True) -> str:
    request = (run.dir / "ticket.md").read_text(encoding="utf-8").strip()
    parts = [text.read_text(encoding="utf-8").strip(), request if reader else wctx.without_tracker(request)]
    if scheme.answers_text(run):
        parts.append(scheme.answers_text(run))
    if diff and run.option("before_merge"):
        parts.append(BEFORE_MERGE.format(before=run.option("before_merge")))
    if criteria:
        parts += [(run.scheme.root / "criteria" / name).read_text(encoding="utf-8").strip() for name in CRITERIA]
    if diff:
        where = inputs or run.dir
        parts.append(f"The diff is {where / 'diff.patch'}; the launch, with the changed files, is {where / 'launch.md'}; "
                     f"the test output is {where / 'tests.md'}.")
    return "\n\n".join([*parts, *extra]) + "\n"


_output = task_context.job_output


def _claims_dir(run: scheme.Run, name: str) -> Path:
    """Where a reader job keeps each claim as it finds it: a fresh folder per job."""
    folder = run.dir / JOBS_DIR / f"{name}.claims"
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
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


def _claims(run: scheme.Run, step: str, summary: dict[str, Any], file: str, folder: Path | None = None) -> int:
    partial = bool(summary.get("stopped_at_limit")) or summary.get("execution_status") == "context_exhausted"
    unread = list(summary.get("warnings") or []) if partial else []
    if partial:
        # What a job stopped at its limit lists is what it did not read, not a problem of the harness.
        summary = {**summary, "warnings": []}
    problem = common.job_problem(summary)
    kept = (_kept_claims(folder)
            if folder and (problem or partial) and summary.get("execution_status") != "interrupted" and not run_dispatch.is_stopping()
            else [])
    if problem and kept:
        # A reader that stopped at its limit, or whose last answer broke, still hands on
        # what it found up to then.
        run.warn(common.warnings_of([summary]))
        if not partial:
            run.mark(f"Partial review: the {step} step stopped early; its claims are the ones up to that point ({len(kept)}): {problem}.")
        claims = kept
    else:
        try:
            claims = F.validate_claims(_output(run, summary))
        except F.FindingsError as error:
            raise common.StepFailed(f"{summary.get('job')}: {error}") from error
    if partial or kept:
        if partial:
            run.mark(f"Partial review: the {step} step stopped at its context limit"
                     + (f" ({len(kept)} claims kept)" if problem and kept else "") + "; not read: "
                     + ("; ".join(unread) or "the job did not list what it skipped") + ".")
        run.data["partial_review"] = True
        run.save()
    # What a job stopped at its limit wrote down, or handed on in a checkpoint, its last answer may not repeat.
    claims = F.add_saved(claims, kept)
    for output in summary.get("checkpoint_outputs") or []:
        with contextlib.suppress(F.FindingsError):
            claims = F.add_saved(claims, F.validate_claims(output))
    unproven = F.unproven(claims)
    if unproven:
        run.warn([f"the {step} step does not say what it ran or how the base behaves for: {'; '.join(unproven)}"])
    (run.dir / file).write_text(yaml.safe_dump({"claims": claims}, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return len(claims)


def _reachable(run: scheme.Run) -> tuple[list[str], list[str]]:
    """What the reviewer can open by itself besides the tracker, and the hosts its sandbox opens for that."""
    review_data = run.data["review"]
    if not review_data["pr"]:
        return [], []
    parsed = wctx.parse_pr_url(str(review_data["pr_info"].get("url") or ""))
    repo = parsed[1] if parsed else None
    state, url = "missing", ""
    if repo:
        with contextlib.suppress(OSError, subprocess.SubprocessError, AttributeError, TypeError):
            state, url = _deployment_state(review_data["repo"], repo, review_data["head"])
    preview = url if state == "ready" else None
    return ([review_access.pull_request_note(review_data["pr"], repo, preview)],
            review_access.preview_hosts(preview))


def review(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    folder = _claims_dir(run, "review")
    note, hosts = _reachable(run)
    prompt = _prompt(run, job.text, diff=True, criteria=True, extra=note, reader=job.tracker)
    summary = common.dispatch(run.dir / JOBS_DIR, job, "review", prompt, workspace=str(run.dir / CHECKOUT_DIR),
                              ephemeral_copy=True, output_schema=REVIEW_SCHEMA, read_dirs=[str(run.dir)],
                              claims_dir=folder, read_hosts=hosts)
    claims = _claims(run, "review", summary, CLAIM_FILES[0][1], folder)
    visible = next((output["visible_change"] for output in [summary.get("output"), *reversed(summary.get("checkpoint_outputs") or [])]
                    if isinstance(output, dict) and isinstance(output.get("visible_change"), bool)), None)
    if visible is None:
        run.warn(["the review did not say whether a user can see the change, so nothing was recorded"])
    run.data["visible_change"] = visible is True
    run.save()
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
        run.warn([f"the independent approach gave nothing: {error}"])
        return {"jobs": [common.job_record(blind)], "skipped": str(error)}
    (run.dir / "approach.md").write_text(text, encoding="utf-8")
    compare_job = dataclasses.replace(job, text=run.scheme.root / "steps" / "approach-compare.md")
    prompt = _prompt(run, compare_job.text, diff=True, criteria=True,
                     extra=[f"## The independent approach\n\n{text.strip()}", *_known_review_claims(run)],
                     reader=compare_job.tracker)
    folder = _claims_dir(run, "approach-compare")
    compared = common.dispatch(run.dir / JOBS_DIR, compare_job, "approach-compare", prompt,
                               workspace=str(run.dir / CHECKOUT_DIR), output_schema=F.CLAIMS_SCHEMA, read_dirs=[str(run.dir)],
                               claims_dir=folder)
    return {"jobs": [common.job_record(blind), common.job_record(compared)],
            "claims": _claims(run, "approach-compare", compared, CLAIM_FILES[1][1], folder)}


def _clock(seconds: float) -> str:
    return f"{int(seconds // 60):02d}:{seconds % 60:04.1f}"


def _cut_frames(run: scheme.Run, videos: list[Path]) -> tuple[list[str], int]:
    """Cuts each recording into frames and keeps their list for the verifiers; returns the lines that show them
    and how many there are."""
    lines: list[str] = []
    listed: dict[str, list[dict[str, Any]]] = {}
    for number, video in enumerate(videos, 1):
        frames, reason = common.video_frames(video, run.dir / WATCH_FRAMES_DIR / f"{number}-{video.stem}")
        listed[str(video.relative_to(run.dir))] = [{"path": str(path), "seconds": seconds} for path, seconds in frames]
        if frames:
            lines += [f"- {video}, as frames:", *(f"  - {path} ({_clock(seconds)})" for path, seconds in frames)]
        else:
            lines.append(f"- {video}: the video could not be split into frames ({reason})")
    wctx.save_yaml_atomic(run.dir / WATCH_FRAMES_FILE, listed)
    return lines, sum(len(frames) for frames in listed.values())


def watch(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    videos, shots = _evidence_media(run.dir)
    lines, frames = _cut_frames(run, videos)
    if not shots and not frames:
        run.warn(["the recordings could not be split into frames and there are no screenshots; nobody watched them"])
        return {"skipped": "no frames and no screenshots"}
    media = "\n".join(["## The recordings", "", *lines, *(f"- Screenshot: {path}" for path in shots), "",
                       f"What each scenario was expected to show, and its Playwright assertions: {run.dir / EVIDENCE_FILE}. "
                       f"The change is checked out at {run.dir / CHECKOUT_DIR}."])
    folder = _claims_dir(run, "watch")
    summary = common.dispatch(run.dir / JOBS_DIR, job, "watch",
                              _prompt(run, job.text, diff=True, criteria=False,
                                      extra=[media, *_known_review_claims(run, repeat=True)],
                                      reader=job.tracker),
                              workspace=str(run.dir / CHECKOUT_DIR), output_schema=F.WATCH_SCHEMA, read_dirs=[str(run.dir)],
                              claims_dir=folder)
    scheme._check_stopping()
    try:
        claims = _claims(run, "watch", summary, CLAIM_FILES[2][1], folder)
    except common.StepFailed as error:
        run.warn([f"nobody watched the recordings: {error}"])
        return {"jobs": [common.job_record(summary)], "skipped": str(error)}
    return {"jobs": [common.job_record(summary)], "claims": claims}


def _review_ref(value: Any, count: int) -> int:
    match = re.fullmatch(r"R(\d+)", str(value or ""), re.I)
    number = int(match.group(1)) if match else 0
    return number if 0 < number <= count else 0


def _resolve_same_as(claim: dict[str, Any], review_ids: list[str]) -> None:
    """A watch claim names a review claim as R<n>, by its place in the review's list; the report knows it by its id."""
    number = _review_ref(claim.get(F.SAME_AS), len(review_ids))
    if claim.get("source") == "watch" and number:
        claim[F.SAME_AS] = review_ids[number - 1]
    else:
        del claim[F.SAME_AS]


def _merged(run: scheme.Run) -> dict[str, Any]:
    sources = {source: F.load(run.dir / file) for source, file in CLAIM_FILES if (run.dir / file).is_file()}
    digest = hashlib.sha256(json.dumps(sources, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    path = run.dir / FINDINGS_FILE
    findings = F.load(path)
    if findings.get("from") != digest:
        findings = {"from": digest, "claims": []}
        review_ids: list[str] = []
        for source, value in sources.items():
            incoming = value["claims"]
            if source == "approach":
                incoming = [item for item in incoming if not _review_ref(item.get(F.SAME_AS), len(review_ids))]
            added = F.add_claims(findings, incoming, source)
            if source == "review":
                review_ids = [claim["id"] for claim in added]
            for claim in added:
                if F.SAME_AS in claim:
                    _resolve_same_as(claim, review_ids)
        F.save(path, findings)
    return findings


def _verifier_inputs(run: scheme.Run, claim: dict[str, Any]) -> Path:
    """The verifier reads only these copies: the run folder also holds the claims with their severity.
    Each verifier gets a folder of its own: parallel sandboxes that mount one folder race on it."""
    inputs = run.dir / VERIFIER_INPUTS_DIR / claim["id"]
    inputs.mkdir(parents=True, exist_ok=True)
    for name in ("diff.patch", "launch.md", "tests.md", *([EVIDENCE_FILE] if claim.get("source") == "watch" else [])):
        if (run.dir / name).is_file():
            shutil.copyfile(run.dir / name, inputs / name)
    if claim.get("source") == "watch":
        _watch_inputs(run, claim, inputs)
    return inputs


def _watch_inputs(run: scheme.Run, claim: dict[str, Any], inputs: Path) -> None:
    """A claim seen in the recording is checked on copies, not on a stand: the screenshots and evidence.yaml at
    their paths relative to the run folder, and the frames of the video it names around its moment."""
    for shot in _evidence_media(run.dir)[1]:
        copy = inputs / shot.relative_to(run.dir)
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(shot, copy)
    point = MEDIA_POINT.match(claim.get(F.MEDIA) or "")
    if not point:
        return
    named, moment = point.group("video").strip(), int(point.group("minutes")) * 60 + float(point.group("seconds"))
    frames = wctx.load_yaml_mapping(run.dir / WATCH_FRAMES_FILE) if (run.dir / WATCH_FRAMES_FILE).is_file() else {}
    videos = [video for video in frames if video == named] or [video for video in frames if Path(video).name == Path(named).name]
    for video in videos:
        items = sorted(frames[video], key=lambda item: abs(float(item["seconds"]) - moment))
        near = [item for item in items if abs(float(item["seconds"]) - moment) <= WATCH_WINDOW_SECONDS] or items[:2]
        for item in near:
            (inputs / "frames").mkdir(parents=True, exist_ok=True)
            name = "-".join(Path(video).with_suffix("").parts)
            shutil.copyfile(item["path"], inputs / "frames" / f"{name}-{Path(item['path']).name}")


def _verify_prompt(run: scheme.Run, job: common.Job, claim: dict[str, Any], inputs: Path) -> str:
    seen: list[str] = []
    if claim.get("source") == "watch":
        copies = sorted(str(path) for path in inputs.rglob("*") if path.is_file() and path.suffix != ".patch"
                        and path.name not in ("launch.md", "tests.md"))
        seen = ["## The recording this claim was seen in\n\nThe run folder's evidence is copied here; a path the claim "
                f"names under the run folder is the copy at the same path under {inputs}. What each scenario expected "
                f"is in {inputs / EVIDENCE_FILE}; the frames near the claim's moment are named by their second.\n\n"
                + "\n".join(f"- {path}" for path in copies)]
    return _prompt(run, job.text, diff=True, criteria=False, extra=[F.verifier_packet(claim), *seen], inputs=inputs,
                   reader=False)


def verify_findings(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    findings = _merged(run)
    pending = [claim for claim in findings["claims"] if claim["id"] in F.unverified(findings)]
    inputs = {claim["id"]: _verifier_inputs(run, claim) for claim in pending}
    summaries = common.dispatch_many([
        lambda claim=claim: common.dispatch(
            run.dir / JOBS_DIR, job, f"verify-{claim['id']}", _verify_prompt(run, job, claim, inputs[claim["id"]]),
            workspace=str(run.dir / CHECKOUT_DIR), ephemeral_copy=True, output_schema=F.VERDICT_SCHEMA,
            read_dirs=[str(inputs[claim["id"]])],
            # The copy links its packages and built libraries here, and tests.md names the full output of each command.
            open_dirs=[str(folder) for folder in (run.dir / CHECKOUT_DIR, run.dir / TESTS_OUTPUT_DIR) if folder.is_dir()])
        for claim in pending])
    scheme._check_stopping()
    stopped: list[str] = []
    run.warn(common.warnings_of(summaries))
    for claim, summary in zip(pending, summaries):
        problem = common.job_problem(summary)
        if problem and common.stops_run(summary):
            stopped.append(problem)
            continue
        try:
            if problem:
                raise F.FindingsError(problem)
            F.record_verdict(findings, claim["id"], summary["output"])
        except F.FindingsError as error:
            F.record_verdict(findings, claim["id"], {"verdict": "could_not_check", "on_base": False, "check": "",
                                                     "evidence": f"the verifier gave no usable verdict: {error}"})
    F.save(run.dir / FINDINGS_FILE, findings)
    if stopped:
        raise common.Stop("the verifier stopped on " + "; ".join(stopped))
    (run.dir / BLOCKS_FILE).write_text(
        F.render(findings, partial=bool(run.data.get("partial_review")) or bool(_evidence_skipped(run.dir))),
        encoding="utf-8",
    )
    return {"jobs": [common.job_record(summary) for summary in summaries], "claims": len(findings["claims"])}


def _check_report(run: scheme.Run) -> None:
    findings = F.load(run.dir / FINDINGS_FILE)
    report = (run.dir / scheme.REPORT_FILE).read_text(encoding="utf-8")
    partial = bool(run.data.get("partial_review"))
    F.check_report(findings, report, partial=partial)
    common.check_no_disposable_links(report, run.dir, (CHECKOUT_DIR,))
    if partial and "partial review" not in report.partition("### Verdict")[2].lower():
        raise ValueError("a job stopped at its context limit: the Verdict must say `partial review: not read <what>`")
    if _evidence_skipped(run.dir) and F._written_verdict(report) == "ready":
        raise ValueError(
            "visual evidence was skipped on a visible change (blocker for Ready): "
            "the Verdict cannot be `ready`; use `cannot tell`, `ready after fixes`, or `not ready`"
        )


def _recorded(run: scheme.Run, value: Any, what: str) -> None:
    path = _in_folder(run.dir, value)
    if not path:
        raise ValueError(f"{what} {value!r} is not a file at a path relative to the run folder")
    if path.resolve().is_relative_to((run.dir / CHECKOUT_DIR).resolve()):
        raise ValueError(f"{what} {value} must be saved in the run folder, outside {CHECKOUT_DIR}/, which is removed")


def _check_evidence(run: scheme.Run) -> None:
    try:
        evidence = yaml.safe_load((run.dir / EVIDENCE_FILE).read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"{EVIDENCE_FILE} is not valid YAML, quote a value that holds ': ' or '#': "
                         f"{str(error).splitlines()[0]}") from error
    if not isinstance(evidence, dict) or evidence.get("status") not in ("done", "skipped"):
        raise ValueError(f"{EVIDENCE_FILE}: status must be done or skipped")
    if evidence["status"] == "skipped":
        if not str(evidence.get("reason") or "").strip():
            raise ValueError(f"{EVIDENCE_FILE}: a skipped recording needs its reason")
        run.mark(f"Visual evidence skipped (blocker for Ready): {str(evidence['reason']).strip()}")
        common.release_stands([str(run.dir / CHECKOUT_DIR)])
        return
    scenarios = evidence.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError(f"{EVIDENCE_FILE}: done needs its scenarios")
    for number, scenario in enumerate(scenarios, 1):
        what = f"{EVIDENCE_FILE}: scenario {number}"
        if not isinstance(scenario, dict) or not str(scenario.get("name") or "").strip():
            raise ValueError(f"{what} needs a name")
        expected = scenario.get("expected")
        if not isinstance(expected, list) or not expected or not all(isinstance(item, str) and item.strip() for item in expected):
            raise ValueError(f"{what} needs the states it expected, a list of texts")
        if scenario.get("video"):
            _recorded(run, scenario["video"], f"{what}: video")
        screenshots = scenario.get("screenshots") or []
        if not isinstance(screenshots, list):
            raise ValueError(f"{what}: screenshots must be a list")
        for shot in screenshots:
            _recorded(run, shot, f"{what}: screenshot")
        assertions = scenario.get("assertions")
        if not isinstance(assertions, list) or not assertions or not all(
                isinstance(item, dict) and str(item.get("check") or "").strip() and item.get("result") in ("passed", "failed")
                for item in assertions):
            raise ValueError(f"{what} needs its Playwright assertions, each {{check, result: passed|failed}}")
    if not any(_evidence_media(run.dir)):
        raise ValueError(f"{EVIDENCE_FILE}: done needs a video or a screenshot; with none, the recording is skipped")
    # The watch job and the verifiers need no stand; it would hold the machine's memory until the run ends.
    common.release_stands([str(run.dir / CHECKOUT_DIR)])


STEPS = {"context": context, "checkout": checkout, "tests": tests}
AGENTS = {"review": review, "approach": approach, "watch": watch, "verify-findings": verify_findings}
VALIDATORS = {"evidence": _check_evidence, "report": _check_report}
CHAT_FILES = {
    "evidence": lambda run: [
        run.dir / "ticket.md", run.dir / "launch.md", run.dir / "diff.patch", run.dir / "tests.md",
        run.scheme.root.parent / "visual-evidence" / "SKILL.md",
    ],
    "report": lambda run: [
        run.dir / "ticket.md", run.dir / "launch.md", run.dir / "diff.patch", run.dir / "tests.md", run.dir / "approach.md",
        run.dir / EVIDENCE_FILE, run.dir / BLOCKS_FILE, *(run.scheme.root / "criteria" / name for name in CRITERIA),
        run.scheme.root / "SKILL.md",
    ],
}


def stop_report(run: scheme.Run, status: str, text: str) -> str:
    findings_path = run.dir / FINDINGS_FILE
    if status == "completed" and run.option("for_develop") and findings_path.is_file():
        findings = F.load(findings_path)
        partial = bool(run.data.get("partial_review"))
        return f"{F.render(findings, partial=partial)}\n---\n\n### Verdict\n\n{F.ready_word(findings, partial=partial)}\n"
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
    if status == "completed" and (folder / ".git").exists():
        _git(run.data["review"]["repo"], "worktree", "remove", "--force", str(folder), check=False)


def _absolute(args: argparse.Namespace) -> None:
    for name in FILE_OPTIONS:
        value = getattr(args, name, None)
        if value:
            setattr(args, name, str(Path(value).expanduser().resolve()))


def _pair(args: argparse.Namespace) -> tuple[Path, list[Path]]:
    parent = common.make_run_dir("review-task", args.target or Path(args.workspace).name, args.run_dir)
    first, moved = agent_vendors.vendor_name(args.vendor) if args.vendor else default_vendor(), None
    if not args.for_develop:
        first, moved = scheme.chat_vendor("review-task", first, args.tier_ceiling)
    options = {name: getattr(args, name) for name in FILE_OPTIONS}
    children = []
    for (name, role), vendor in zip(PAIR_DIRS, (first, common.other_vendor(first))):
        children.append(scheme.create("review-task", target=args.target, workspace=args.workspace, size=args.size,
                                      vendor=vendor, ceiling=args.tier_ceiling, headless=True,
                                      run_dir=str(parent / name), project=None,
                                      options={**options, "pair_role": role, "for_develop": args.for_develop,
                                               "base": args.base, "pr": args.pr,
                                               "main_vendor": first if role == "secondary" else None},
                                      extra={"marks": [moved]} if moved and role == "primary" else None))
    return parent, children


def _compare(parent: Path, target: str, runs: list[scheme.Run]) -> str | None:
    folder = parent / COMPARE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    prompt = folder / "prompt.md"
    prompt.write_text("\n".join([f"/cross-review analyze {target}", "", "The two independent review reports:",
                                 *(f"- {agent_vendors.label(run.vendor())}: {run.data['report_path']}" for run in runs)]) + "\n",
                      encoding="utf-8")
    vendor = runs[0].vendor()
    model, effort = common.model_for(vendor, "T2", "medium", None)
    with contextlib.suppress(Exception):
        _code, output = run_chat.start(workspace=runs[0].workspace, model=model, effort=effort, prompt_file=str(prompt),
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
    common.report_add(args.project, target.get("ticket"), "analysis" if analysis else REPORT_KIND, report)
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


PREVIEW_TIMEOUT, PREVIEW_POLL, PREVIEW_GRACE = 35.0, 30.0, 180.0
_ACTIVE_STATES = frozenset({"queued", "in_progress", "waiting", "pending", "requested", "building", "deploying"})
_FAILED_STATES = frozenset({"failed", "failure", "timed_out", "cancelled", "startup_failure", "error", "untrusted", "invalid", "mismatch"})
_preview_sleep = time.sleep


def _gh_run(cwd: str | Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["gh", *args], cwd=str(cwd), stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, check=False, timeout=60)


def _gh_json(cwd: str | Path, *args: str) -> Any:
    done = _gh_run(cwd, *args)
    with contextlib.suppress(ValueError):
        return json.loads(done.stdout) if done.returncode == 0 and done.stdout.strip() else None
    return None


def _run_preview_cmd(cwd: str | Path, cmd: str, repo: str, pr: int, head: str, token: str) -> tuple[str, str, str]:
    with tempfile.TemporaryDirectory() as tmp:
        out_path = Path(tmp) / "out"
        out_path.write_text("", encoding="utf-8")
        env = {**os.environ, "GITHUB_REPOSITORY": repo, "PR_NUMBER": str(pr),
               "TARGET_HEAD_SHA": head, "GITHUB_OUTPUT": str(out_path), **({"GH_TOKEN": token} if token else {})}
        try:
            done = subprocess.run(shlex.split(cmd), cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, check=False, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as err:
            return "failed", "", str(err)
        if done.returncode != 0:
            return "failed", "", (done.stderr or done.stdout).strip()[:300] or f"check-cmd exit {done.returncode}"
        kv = dict(line.split("=", 1) for line in out_path.read_text(encoding="utf-8").splitlines() if "=" in line)
        if not kv and done.stdout.strip().startswith("{"):
            with contextlib.suppress(ValueError):
                kv = json.loads(done.stdout)
        reported_head = str(kv.get("head_sha") or "").strip()
        if reported_head and head and reported_head != head:
            return "failed", "", f"PR #{pr} head moved from {head[:12]} to {reported_head[:12]}"
        state = str(kv.get("preview_state") or kv.get("status") or kv.get("state") or "missing").strip().lower()
        url = str(kv.get("preview_url") or kv.get("url") or "").strip()
        if state == "ready" and url:
            return "ready", url, ""
        return ("pending" if state in _ACTIVE_STATES else "failed" if state in _FAILED_STATES else "missing"), "", done.stdout.strip()[:300]


def _workflow_state(cwd: str | Path, repo: str, pr: int, title: str, head: str, workflow: str,
                    known_ids: set[str] | None) -> tuple[str, str, set[str]]:
    runs = (_gh_json(cwd, "api", f"repos/{repo}/actions/workflows/{workflow}/runs?per_page=30") or {}).get("workflow_runs")
    if not isinstance(runs, list):
        return "missing", "", set()
    all_ids = {str(r["id"]) for r in runs if isinstance(r, dict) and r.get("id")}
    for r in runs:
        if not isinstance(r, dict) or (known_ids is not None and str(r.get("id")) in known_ids):
            continue
        status, concl = str(r.get("status") or "").lower(), str(r.get("conclusion") or "").lower()
        if (status == "completed" and concl == "skipped") or (
            r.get("head_sha") != head if r.get("event") == "pull_request"
            else str(r.get("display_title") or "") != title and f"PR #{pr}" not in str(r.get("display_title") or "")
        ):
            continue
        url = str(r.get("html_url") or "")
        if status in _ACTIVE_STATES:
            return "pending", url, all_ids
        if concl == "success" or concl in _FAILED_STATES:
            return ("success" if concl == "success" else "failed"), url, all_ids
    return "missing", "", all_ids


def _deployment_state(cwd: str | Path, repo: str, head: str) -> tuple[str, str]:
    for dep in _gh_json(cwd, "api", f"repos/{repo}/deployments?sha={head}&per_page=10") or []:
        if not isinstance(dep, dict) or not dep.get("id"):
            continue
        statuses = _gh_json(cwd, "api", f"repos/{repo}/deployments/{dep['id']}/statuses?per_page=5")
        latest = statuses[0] if isinstance(statuses, list) and statuses and isinstance(statuses[0], dict) else {}
        state, url = str(latest.get("state") or "").lower(), str(latest.get("environment_url") or latest.get("target_url") or "").strip()
        if state == "success" and url:
            return "ready", url
        if state in _ACTIVE_STATES or state in _FAILED_STATES:
            return ("pending" if state in _ACTIVE_STATES else "failed"), ""
    return "missing", ""


def wait_for_preview(
    cwd: str | Path, pr: int, *, repo: str | None = None, head: str | None = None,
    check_cmd: str | None = None, workflow: str | None = None, trigger_comment: str | None = None,
    timeout_minutes: float = PREVIEW_TIMEOUT, poll_seconds: float = PREVIEW_POLL,
) -> dict[str, Any]:
    pr_doc = _gh_json(cwd, "pr", "view", str(pr), *(["--repo", repo] if repo else []), "--json", "state,title,headRefOid,url")
    parsed = wctx.parse_pr_url(str(pr_doc.get("url") or "")) if isinstance(pr_doc, dict) else None
    repo = repo or (parsed[1] if parsed else None)
    if not isinstance(pr_doc, dict) or not repo:
        return {"status": "failed", "pr": pr, "fallback": "stand", "reason": f"could not read PR #{pr} via gh pr view"}
    pr_state, pr_head, title = str(pr_doc.get("state") or "").upper(), str(pr_doc.get("headRefOid") or ""), str(pr_doc.get("title") or "")
    mismatch = (f"PR #{pr} is {pr_state.lower() or 'not open'}" if pr_state != "OPEN"
                else f"PR #{pr} head moved from {head[:12]} to {pr_head[:12]}" if head and pr_head and head != pr_head else "")
    if mismatch:
        return {"pr": pr, **({"head": head or pr_head} if (head or pr_head) else {}), "repo": repo,
                "reason": mismatch, "status": "failed", "triggered": False, "fallback": "stand"}
    head = head or pr_head
    token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or _gh_run(cwd, "auth", "token").stdout.strip()) if check_cmd else ""
    deadline, triggered, triggered_ts, known_ids = time.monotonic() + max(0.0, timeout_minutes) * 60.0, False, 0.0, None
    while True:
        url, run_url, reason, all_ids = "", "", "", set()
        if check_cmd:
            state, url, reason = _run_preview_cmd(cwd, check_cmd, repo, pr, head, token)
            if state not in ("ready", "failed") and workflow:
                wf_state, run_url, all_ids = _workflow_state(cwd, repo, pr, title, head, workflow, known_ids)
                state = "pending" if wf_state == "pending" else ("failed" if state == "missing" and triggered and wf_state == "failed" else state)
        else:
            dep_state, url = _deployment_state(cwd, repo, head) if head else ("missing", "")
            wf_state, run_url, all_ids = _workflow_state(cwd, repo, pr, title, head, workflow, known_ids) if (dep_state != "ready" and workflow) else ("missing", "", set())
            state = "ready" if dep_state == "ready" else ("pending" if "pending" in (dep_state, wf_state) else "failed" if "failed" in (dep_state, wf_state) else "missing")
        base = {k: v for k, v in (("pr", pr), ("head", head), ("repo", repo), ("url", url), ("run_url", run_url), ("reason", reason)) if v}
        if state in ("ready", "failed"):
            return {**base, "status": state, "triggered": triggered, **({"fallback": "stand"} if state == "failed" else {})}
        if state == "missing":
            if trigger_comment and not triggered:
                known_ids = all_ids
                posted = _gh_run(cwd, "pr", "comment", str(pr), *(["--repo", repo] if repo else []), "--body", trigger_comment)
                if posted.returncode != 0:
                    return {**base, "status": "failed", "triggered": False, "fallback": "stand",
                            "reason": f"failed to post {trigger_comment!r}: {(posted.stderr or posted.stdout).strip()[:300]}"}
                triggered, triggered_ts = True, time.time()
            elif not (triggered and time.time() - triggered_ts < PREVIEW_GRACE):
                return {**base, "status": "missing", "triggered": triggered, "fallback": "stand"}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {**base, "status": "timeout", "triggered": triggered, "fallback": "stand",
                    "reason": f"preview did not become ready within {timeout_minutes:g} minutes"}
        _preview_sleep(min(poll_seconds, remaining))


def add_commands(commands: Any) -> None:
    wait = commands.add_parser("wait-preview", help="wait for (or trigger) a pull request preview in Python")
    wait.add_argument("run_dir", nargs="?")
    for flag in ("--repo", "--cwd", "--head", "--check-cmd", "--workflow", "--trigger-comment"):
        wait.add_argument(flag)
    wait.add_argument("--pr", type=int)
    wait.add_argument("--timeout", type=float, default=PREVIEW_TIMEOUT)
    wait.add_argument("--poll-seconds", type=float, default=PREVIEW_POLL)


def handle_command(args: argparse.Namespace) -> int | None:
    if args.command != "wait-preview":
        return None
    pr, repo, head, cwd = args.pr, args.repo, args.head, args.cwd
    if args.run_dir:
        run = scheme.open_run(Path(args.run_dir).expanduser().resolve())
        review_data = run.data.get("review") or {}
        pr, head = pr or review_data.get("pr"), head or review_data.get("head")
        checkout = run.dir / CHECKOUT_DIR
        cwd = cwd or (str(checkout) if checkout.is_dir() else review_data.get("repo") or run.workspace)
        if not repo:
            parsed = wctx.parse_pr_url(str((review_data.get("pr_info") or {}).get("url") or ""))
            repo = parsed[1] if parsed else None
    if not pr:
        result = {"status": "no_pr", "fallback": "stand", "reason": "no pull request for this review; use a local stand"}
    else:
        result = wait_for_preview(
            cwd or ".", int(pr), repo=repo, head=head, check_cmd=args.check_cmd, workflow=args.workflow,
            trigger_comment=args.trigger_comment, timeout_minutes=args.timeout, poll_seconds=args.poll_seconds,
        )
    print(yaml.safe_dump(result, sort_keys=False, allow_unicode=True).rstrip())
    return scheme.EXIT_DONE if result.get("status") == "ready" else scheme.EXIT_FAILED


def launch(args: argparse.Namespace) -> int | None:
    _absolute(args)
    _check_pr_option(args)
    if not args.cross:
        return None
    code, report = run_pair(args)
    if report.is_file():
        print(f"review pair finished: {report}")
    return code
