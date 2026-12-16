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
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

import agent_vendors
import findings as F
import run_chat
import run_dispatch
import scheme
import steps_common as common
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
CRITERIA = ("simplicity.md", "tests.md")
CLAIM_FILES = (("review", "claims-review.yaml"), ("approach", "claims-approach.yaml"))
TEST_NAME = re.compile(r"(^|[/_.-])(tests?|specs?)([/_.-]|$)", re.I)
CHECK_TIMEOUT_SECONDS = 1800
TESTS_OUTPUT_DIR = "tests-output"
# Where a failure begins in the output of a test runner (unittest, pytest, jest, go, a plain error), and where the
# next one, or the summary after them, begins.
FAILURE_START = re.compile(r"^\s*(?:FAIL(?:ED)?\b|ERROR\b|Error:|[●✗✕×]\s|_{3,} \S.* _{3,}$|--- FAIL)")
FAILURE_END = re.compile(r"^(?:={10,}|_{3,} \S.* _{3,})\s*$|^\s*●\s|^--- FAIL|^=+ .*(?:short test summary|failed|passed)")
# With no line that starts a failure, the end of the output stands for it.
FAILURE_TAIL_LINES = 80
APPROACH_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["approach"],
    "properties": {"approach": {"type": "string"}},
}
FILE_OPTIONS = ("request_file", "notes_file", "checks_file", "decisions_file")
OPTIONS: list[tuple[str, dict[str, Any]]] = [
    ("--request-file", {"help": "the requirement the change answers"}),
    ("--notes-file", {"help": "notes from whoever started the review"}),
    ("--checks-file", {"help": "YAML list of {name, cwd, argv}: the commands that test the change"}),
    ("--decisions-file", {"help": "decisions the task's owner already took or accepted as a risk, which the review does not "
                                    "reopen; the author's own explanations go in --notes-file"}),
    ("--pair-role", {"choices": ("primary", "secondary")}),
    ("--cross", {"action": "store_true", "help": "two runs, one per vendor, and a comparing chat"}),
    ("--no-analysis", {"action": "store_true", "help": "with --cross: no comparing chat"}),
    ("--for-develop", {"action": "store_true", "help": "a step of develop-task: findings only, no report chat"}),
    ("--base", {"help": "the base the change is measured from; by default the repository's main branch"}),
    ("--pr", {"help": "with a ticket target: the URL of the ticket's pull request, when the run cannot find it"}),
]
CONDITIONS = {"reused": lambda run: bool(run.data.get("reused")), "for_develop": lambda run: bool(run.option("for_develop"))}


def default_vendor() -> str:
    return vendor_routing.normalize_order()[0]


def _git(cwd: str | Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)
    if check and done.returncode != 0:
        raise common.StepFailed(f"git {' '.join(args)}: {(done.stderr or done.stdout).strip()[:300]}")
    return done.stdout


def _read(path: str | None) -> str:
    return Path(path).read_text(encoding="utf-8").strip() if path and Path(path).is_file() else ""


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
    return int(found[0]["number"]), wctx.parse_target(str(found[0].get("url") or "")).get("repo")


def _change(run: scheme.Run, target: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
    repo = snap["repo_root"]
    pr, pr_repo, given = target.get("pr"), target.get("repo"), run.option("pr")
    if given:
        chosen = wctx.parse_target(given)
        pr, pr_repo = chosen["pr"], chosen["repo"]
    elif target["kind"] == "ticket":
        pr, pr_repo = _ticket_pr(repo, target["ticket"])
    if pr:
        fetched = wctx.fetch_github_pr_context(pr, repo=pr_repo, cwd=repo)
        if not fetched.get("available"):
            raise common.StepFailed(f"cannot read pull request #{pr}: {str(fetched.get('error'))[:300]}")
        info = fetched.get("pr") or {}
        if given and str(info.get("state") or "").upper() != "OPEN":
            raise common.StepFailed(f"pull request {given} is {str(info.get('state')).lower()}: pass the URL of an open PR")
        pr_repo = pr_repo or wctx.parse_target(str(info.get("url") or "")).get("repo")
        try:
            head = wctx.fetch_pr_head_ref(repo, pr, pr_repo=pr_repo)
        except ValueError as error:
            raise common.StepFailed(str(error)) from error
        if not head:
            raise common.StepFailed(f"cannot fetch the head of pull request #{pr} from origin of {repo}")
        base_ref = snap["base_ref"]
        if info.get("baseRefName"):
            _git(repo, "fetch", "--quiet", "origin", info["baseRefName"], check=False)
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


def _ticket_text(run: scheme.Run, ticket: str | None, change: dict[str, Any], *, blind: bool = False) -> str:
    """The request as the jobs read it. The blind copy, for the independent approach, keeps only what was
    asked: the author's notes, the decisions and the pull request description would steer it to the change."""
    parts = ["# The request"]
    sources = (("Request", "request_file"),) if blind else (
        ("Request", "request_file"), ("Notes", "notes_file"), ("Decisions already taken", "decisions_file"))
    for title, name in sources:
        text = _read(run.option(name))
        if text:
            parts.append(f"## {title}\n\n{text}")
    info = change["pr_info"]
    if info:
        parts.append(f"## Pull request #{change['pr']}: {info.get('title', '')}\n\nBranch {info.get('headRefName', '')} "
                     f"into {info.get('baseRefName', '')}."
                     + ("" if blind else "\n\n" + wctx.fence_untrusted(str(info.get("body") or ""), "pull request description")))
    elif change["branch"]:
        parts.append(change["branch"])
    if ticket:
        record = wctx.ticket_record_context(ticket)
        # The request file already holds the ticket, so the job need not read it from the tracker.
        reading = "" if run.option("request_file") else f"\n\n{wctx.TICKET_READING}"
        parts.append(f"## Ticket {ticket}{reading}")
        if record.get("available") and record.get("content"):
            parts.append(wctx.fence_untrusted(str(record["content"]), "ticket record"))
    else:
        parts.append(wctx.TICKET_FINDING)
    return "\n\n".join(parts) + "\n"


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
        f"- For: {'develop-task' if run.option('for_develop') else 'the developer'}",
        f"- Base {change['base']}, head {change['head']}" + (" with the uncommitted changes" if change["local"] else ""),
        f"- The diff: {run.dir / 'diff.patch'}; the change checked out: {run.dir / CHECKOUT_DIR}",
        "", "## Changed files", "", *(f"- {name}" for name in names),
    ]
    return "\n".join(lines) + "\n"


def _review_step(run: scheme.Run) -> scheme.Step:
    return next(step for step in run.scheme.steps if step.name == "review")


def _reserve(run: scheme.Run) -> None:
    job = run.job(_review_step(run))
    low = common.below_reserve(job.vendor, job.model)
    if not low:
        return
    if run.option("pair_role") == "secondary":
        run.data.update(vendor=common.other_vendor(job.vendor), lower_models=True)
        run.mark(f"Second review of the pair on {agent_vendors.label(run.vendor())} with a lower model, "
                 f"not on {agent_vendors.label(job.vendor)}: {common.reserve_words(low)}.")
    elif not run.option("pair_role") and job.vendor != agent_vendors.home_vendor():
        run.data["vendor"] = agent_vendors.home_vendor()
        run.mark(f"Review on {agent_vendors.label(run.vendor())} in a clean session, not on "
                 f"{agent_vendors.label(job.vendor)}: {common.reserve_words(low)}.")
    run.save()


def _key(run: scheme.Run, change: dict[str, Any]) -> str:
    texts = [_read(run.option(name)) for name in ("request_file", "notes_file", "decisions_file")]
    payload = json.dumps([change["diff"], texts, run.size, run.vendor(), bool(run.data.get("lower_models")),
                          bool(run.option("for_develop"))])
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
    target = wctx.parse_target(run.data.get("target"))
    try:
        snap = wctx.git_snapshot(run.workspace, run.option("base"))
    except ValueError as error:
        raise common.StepFailed(str(error)) from error
    change = _change(run, target, snap)
    if not change["diff"].strip():
        raise common.StepFailed(f"nothing to review: no difference between {change['base']} and {change['head']}")
    _reserve(run)
    (run.dir / "diff.patch").write_text(change["diff"], encoding="utf-8")
    ticket = target.get("ticket")
    (run.dir / "ticket.md").write_text(_ticket_text(run, run.option("ticket") or ticket, change), encoding="utf-8")
    (run.dir / BLIND_REQUEST_FILE).write_text(_ticket_text(run, run.option("ticket") or ticket, change, blind=True),
                                              encoding="utf-8")
    (run.dir / "launch.md").write_text(_launch_text(run, change), encoding="utf-8")
    key = _key(run, change)
    run.data.update(ticket=ticket, chat_id=f"scheme-{run.dir.name}", review={
        "repo": snap["repo_root"], "base": change["base"], "head": change["head"], "pr": change["pr"],
        "local": change["local"], "key": key})
    earlier = _earlier(run, key)
    if earlier:
        for name in REUSED_FILES:
            (run.dir / name).write_text((earlier / name).read_text(encoding="utf-8"), encoding="utf-8")
        run.data["reused"] = str(earlier)
        run.mark(f"The same diff was reviewed already; this is that review: {earlier}")
    run.save()
    common.ticket_take(ticket, "review", run.data.get("project"), snap["repo_root"], run.data["chat_id"])
    return {"base": change["base"], "head": change["head"], "key": key}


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
        done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=CHECK_TIMEOUT_SECONDS, check=False)
        code, output = str(done.returncode), done.stdout + done.stderr
    except (OSError, subprocess.TimeoutExpired) as error:
        code, output = "not run", str(error)
    return {"name": str(check.get("name") or argv[0]), "command": f"`{shlex.join(argv)}` in `{cwd}`",
            "code": code, "output": output}


def _first_failure(output: str) -> str:
    """The first failure in a runner's output, whole: from the line that starts it to the line that starts the next."""
    lines = output.splitlines()
    start = next((index for index, line in enumerate(lines) if FAILURE_START.match(line)), None)
    if start is None:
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
            parts.append(f"## First failure: {failed['name']}\n\n```\n{_first_failure(failed['output'])}\n```")
    else:
        parts.append("No commands were given to the run; the report step runs the tests the change needs, "
                     "except those that passed in CI on the reviewed head.")
    if review["pr"]:
        parts.append("## Checks of the pull request\n\n" + _pr_checks(review))
    names = _git(folder, "diff", "--name-only", review["base"], check=False).split()
    changed = [name for name in names if TEST_NAME.search(name)]
    parts.append("## Test files the change touches\n\n" + ("\n".join(f"- {name}" for name in changed) or "none"))
    (run.dir / "tests.md").write_text("\n\n".join(parts) + "\n", encoding="utf-8")
    return {"test_files": len(changed)}


def _prompt(run: scheme.Run, text: Path, *, diff: bool, criteria: bool, extra: list[str] = (),
            inputs: Path | None = None, reader: bool = True, request_file: str = "ticket.md") -> str:
    request = (run.dir / request_file).read_text(encoding="utf-8").strip()
    parts = [text.read_text(encoding="utf-8").strip(), request if reader else wctx.without_tracker(request)]
    if scheme.answers_text(run):
        parts.append(scheme.answers_text(run))
    if criteria:
        parts += [(run.scheme.root / "criteria" / name).read_text(encoding="utf-8").strip() for name in CRITERIA]
    if diff:
        where = inputs or run.dir
        parts.append(f"The diff is {where / 'diff.patch'}; the launch, with the changed files, is {where / 'launch.md'}; "
                     f"the test output is {where / 'tests.md'}.")
    return "\n\n".join([*parts, *extra]) + "\n"


def _output(run: scheme.Run, summary: dict[str, Any]) -> Any:
    run.warn(common.warnings_of([summary]))
    problem = common.job_problem(summary)
    if problem and common.stops_run(summary):
        raise common.Stop(f"the {summary.get('job')} job stopped: {problem}")
    if problem:
        raise common.StepFailed(problem)
    return summary["output"]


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


def _claims(run: scheme.Run, summary: dict[str, Any], file: str, folder: Path | None = None) -> int:
    problem = common.job_problem(summary)
    kept = _kept_claims(folder) if folder and problem else []
    if kept:
        # A reader that stopped at its limit, or whose last answer broke, still hands on
        # what it found up to then.
        run.warn(common.warnings_of([summary]))
        run.mark(f"The {summary.get('job')} job stopped at the limit; its claims are the ones up to that point "
                 f"({len(kept)}): {problem}.")
        claims = kept
    else:
        try:
            claims = F.validate_claims(_output(run, summary))
        except F.FindingsError as error:
            raise common.StepFailed(f"{summary.get('job')}: {error}") from error
    # A session stopped for context hands its claims on in a checkpoint; the last session may not repeat them.
    seen = {(claim["kind"], claim["where"], claim["title"]) for claim in claims}
    for output in summary.get("checkpoint_outputs") or []:
        with contextlib.suppress(F.FindingsError):
            for claim in F.validate_claims(output):
                key = (claim["kind"], claim["where"], claim["title"])
                if key not in seen:
                    seen.add(key)
                    claims.append(claim)
    (run.dir / file).write_text(yaml.safe_dump({"claims": claims}, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return len(claims)


def review(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    folder = _claims_dir(run, "review")
    summary = common.dispatch(run.dir / JOBS_DIR, job, "review", _prompt(run, job.text, diff=True, criteria=True, reader=job.tracker),
                              workspace=str(run.dir / CHECKOUT_DIR), output_schema=F.CLAIMS_SCHEMA, read_dirs=[str(run.dir)],
                              claims_dir=folder)
    return {"jobs": [common.job_record(summary)], "claims": _claims(run, summary, CLAIM_FILES[0][1], folder)}


def approach(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    review_data = run.data["review"]
    blind = common.dispatch(run.dir / JOBS_DIR, job, "approach",
                            _prompt(run, job.text, diff=False, criteria=False, reader=job.tracker, request_file=BLIND_REQUEST_FILE),
                            workspace=review_data["repo"], ephemeral_copy=True, ref=review_data["base"],
                            output_schema=APPROACH_SCHEMA)
    try:
        text = str(_output(run, blind)["approach"])
    except common.StepFailed as error:
        run.warn([f"the independent approach gave nothing: {error}"])
        return {"jobs": [common.job_record(blind)], "skipped": str(error)}
    (run.dir / "approach.md").write_text(text.strip() + "\n", encoding="utf-8")
    compare_job = dataclasses.replace(job, text=run.scheme.root / "steps" / "approach-compare.md")
    review_claims = run.dir / CLAIM_FILES[0][1]
    known = (f"## Claims the review already made\n\nThe review's claims are {review_claims}, numbered from R1 in "
             "their order. When a difference is one of them, still return it and set `same_as` to its number.")
    prompt = _prompt(run, compare_job.text, diff=True, criteria=True,
                     extra=[f"## The independent approach\n\n{text.strip()}", *([known] if review_claims.is_file() else [])],
                     reader=compare_job.tracker)
    folder = _claims_dir(run, "approach-compare")
    compared = common.dispatch(run.dir / JOBS_DIR, compare_job, "approach-compare", prompt,
                               workspace=str(run.dir / CHECKOUT_DIR), output_schema=F.CLAIMS_SCHEMA, read_dirs=[str(run.dir)],
                               claims_dir=folder)
    return {"jobs": [common.job_record(blind), common.job_record(compared)],
            "claims": _claims(run, compared, CLAIM_FILES[1][1], folder)}


def _resolve_same_as(claim: dict[str, Any], review_ids: list[str]) -> None:
    """The compare job names a review claim as R<n>, by its place in the review's list; the report knows it by its id."""
    match = re.fullmatch(r"R(\d+)", claim[F.SAME_AS], re.I)
    number = int(match.group(1)) if match else 0
    if claim.get("source") == "approach" and 0 < number <= len(review_ids):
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
            added = F.add_claims(findings, value["claims"], source)
            if source == "review":
                review_ids = [claim["id"] for claim in added]
            for claim in added:
                if F.SAME_AS in claim:
                    _resolve_same_as(claim, review_ids)
        F.save(path, findings)
    return findings


def _verifier_inputs(run: scheme.Run, claim_id: str) -> Path:
    """The verifier reads only these copies: the run folder also holds the claims with their severity.
    Each verifier gets a folder of its own: parallel sandboxes that mount one folder race on it."""
    inputs = run.dir / VERIFIER_INPUTS_DIR / claim_id
    inputs.mkdir(parents=True, exist_ok=True)
    for name in ("diff.patch", "launch.md", "tests.md"):
        if (run.dir / name).is_file():
            shutil.copyfile(run.dir / name, inputs / name)
    return inputs


def _verify_prompt(run: scheme.Run, job: common.Job, claim: dict[str, Any], inputs: Path) -> str:
    return _prompt(run, job.text, diff=True, criteria=False, extra=[F.verifier_packet(claim)], inputs=inputs,
                   reader=False)


def verify_findings(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    findings = _merged(run)
    pending = [claim for claim in findings["claims"] if claim["id"] in F.unverified(findings)]
    inputs = {claim["id"]: _verifier_inputs(run, claim["id"]) for claim in pending}
    summaries = common.dispatch_many([
        lambda claim=claim: common.dispatch(
            run.dir / JOBS_DIR, job, f"verify-{claim['id']}", _verify_prompt(run, job, claim, inputs[claim["id"]]),
            workspace=str(run.dir / CHECKOUT_DIR), ephemeral_copy=True, output_schema=F.VERDICT_SCHEMA,
            read_dirs=[str(inputs[claim["id"]])])
        for claim in pending])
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
    (run.dir / BLOCKS_FILE).write_text(F.render(findings), encoding="utf-8")
    return {"jobs": [common.job_record(summary) for summary in summaries], "claims": len(findings["claims"])}


def _check_report(run: scheme.Run) -> None:
    findings = F.load(run.dir / FINDINGS_FILE)
    F.check_report(findings, (run.dir / scheme.REPORT_FILE).read_text(encoding="utf-8"))


STEPS = {"context": context, "checkout": checkout, "tests": tests}
AGENTS = {"review": review, "approach": approach, "verify-findings": verify_findings}
VALIDATORS = {"report": _check_report}
CHAT_FILES = {"report": lambda run: [
    run.dir / "ticket.md", run.dir / "launch.md", run.dir / "diff.patch", run.dir / "tests.md", run.dir / "approach.md",
    run.dir / BLOCKS_FILE, *(run.scheme.root / "criteria" / name for name in CRITERIA), run.scheme.root / "SKILL.md",
]}


def stop_report(run: scheme.Run, status: str, text: str) -> str:
    findings_path = run.dir / FINDINGS_FILE
    if status == "completed" and run.option("for_develop") and findings_path.is_file():
        findings = F.load(findings_path)
        return f"{F.render(findings)}\n---\n\n### Verdict\n\n{F.ready_word(findings)}\n"
    question = text if status == "needs_user_input" else "none"
    reason = "" if status == "needs_user_input" else text
    return "\n".join([
        "### Findings", "", "none", "",
        "### Needs from you", "", question, "",
        "---", "",
        "### Checked and not checked", "", f"**Not checked:** the review did not finish. {reason}".rstrip(), "",
        "### Details", "", f"**How the review ran:** {scheme.status_text(run)}", "",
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
    first = agent_vendors.vendor_name(args.vendor) if args.vendor else default_vendor()
    options = {name: getattr(args, name) for name in FILE_OPTIONS}
    children = []
    for (name, role), vendor in zip(PAIR_DIRS, (first, common.other_vendor(first))):
        children.append(scheme.create("review-task", target=args.target, workspace=args.workspace, size=args.size,
                                      vendor=vendor, ceiling=args.tier_ceiling, headless=True,
                                      run_dir=str(parent / name), project=None,
                                      options={**options, "pair_role": role, "for_develop": args.for_develop,
                                               "base": args.base, "pr": args.pr}))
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
    codes = common.dispatch_many([lambda folder=folder: scheme.drive(scheme.open_run(folder)) for folder in folders])
    runs = [scheme.open_run(folder) for folder in folders]
    done = [run for run in runs if run.data.get("status") == "completed"]
    analysis = _compare(parent, args.target or "local", done) if len(done) == 2 and not args.no_analysis else None
    parts = [analysis] if analysis else []
    for run in runs:
        body = Path(run.data["report_path"]).read_text(encoding="utf-8").strip() if run.data.get("report_path") else ""
        parts.append(f"## Independent Review: {agent_vendors.label(run.vendor())} ({run.data.get('status')})\n\n{body}")
    report = parent / scheme.REPORT_FILE
    report.write_text("\n\n---\n\n".join(parts) + "\n", encoding="utf-8")
    code = scheme.EXIT_STOP if scheme.EXIT_STOP in codes else scheme.EXIT_DONE if done else scheme.EXIT_FAILED
    wctx.save_yaml_atomic(parent / PAIR_FILE, {"runs": [str(folder) for folder in folders], "codes": codes,
                                               "report_path": str(report), "analysis": bool(analysis)})
    target = wctx.parse_target(args.target)
    common.report_add(args.project, target.get("ticket"), "analysis" if analysis else REPORT_KIND, report)
    return code, report


def _check_pr_option(args: argparse.Namespace) -> None:
    if not args.pr:
        return
    if wctx.parse_target(args.target)["kind"] != "ticket":
        raise scheme.SchemeError("--pr goes with a ticket target: agent-review start <ticket> --pr <URL>")
    if not wctx.PR_URL_RE.fullmatch(args.pr.strip()):
        raise scheme.SchemeError(f"--pr needs the full URL of the pull request, got {args.pr!r}")
    args.pr = args.pr.strip()


def launch(args: argparse.Namespace) -> int | None:
    _absolute(args)
    _check_pr_option(args)
    if not args.cross:
        return None
    code, report = run_pair(args)
    print(f"review pair finished: {report}")
    return code
