"""`agent-review wait-preview`: waits for a pull request's preview at zero tokens, and asks for one once.

A preview that says it is ready may serve another change by now; the stand step checks what the address serves.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

import review_access
import scheme
import workflow_context as wctx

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
    """`failed` is a build that failed, `error` a command that could not say or a head that moved."""
    with tempfile.TemporaryDirectory() as tmp:
        out_path = Path(tmp) / "out"
        out_path.write_text("", encoding="utf-8")
        env = {**os.environ, "GITHUB_REPOSITORY": repo, "PR_NUMBER": str(pr),
               "TARGET_HEAD_SHA": head, "GITHUB_OUTPUT": str(out_path), **({"GH_TOKEN": token} if token else {})}
        try:
            done = subprocess.run(shlex.split(cmd), cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, check=False, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as err:
            return "error", "", str(err)
        if done.returncode != 0:
            return "error", "", (done.stderr or done.stdout).strip()[:300] or f"check-cmd exit {done.returncode}"
        kv = dict(line.split("=", 1) for line in out_path.read_text(encoding="utf-8").splitlines() if "=" in line)
        if not kv and done.stdout.strip().startswith("{"):
            with contextlib.suppress(ValueError):
                kv = json.loads(done.stdout)
        reported_head = str(kv.get("head_sha") or "").strip()
        if reported_head and head and reported_head != head:
            return "error", "", f"PR #{pr} head moved from {head[:12]} to {reported_head[:12]}"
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
    timeout_minutes: float = PREVIEW_TIMEOUT, poll_seconds: float = PREVIEW_POLL, serves_another: bool = False,
) -> dict[str, Any]:
    """`serves_another`: the address that is ready now shows another change, so only a new build counts. A build that failed
    before this call is asked for once more in the same way, when the comment and the workflow to follow are given."""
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
    seconds = max(0.0, timeout_minutes) * 60.0
    deadline, triggered, triggered_ts, known_ids = time.monotonic() + seconds, False, 0.0, None
    only_new, building, behind = serves_another, False, 0.0
    while True:
        reason = ""
        # The build is read first: a preview's state read after its build ended is not from before that build.
        wf_state, run_url, all_ids = _workflow_state(cwd, repo, pr, title, head, workflow, known_ids) if workflow else ("missing", "", set())
        building = building or triggered or wf_state == "pending"
        if check_cmd:
            state, url, reason = _run_preview_cmd(cwd, check_cmd, repo, pr, head, token)
            if state in ("pending", "missing"):
                state = "pending" if wf_state == "pending" else ("failed" if state == "missing" and triggered and wf_state == "failed" else state)
        else:
            state, url = _deployment_state(cwd, repo, head) if head else ("missing", "")
            if state != "ready":
                state = "pending" if "pending" in (state, wf_state) else "failed" if "failed" in (state, wf_state) else "missing"
        only_new = only_new or bool(state == "failed" and trigger_comment and workflow and not triggered)
        if only_new and state in ("ready", "failed") and not (building and wf_state == "success"):
            reason = reason or ("the ready preview serves another change" if state == "ready" else "the preview's build failed")
            state, url = wf_state if building else "missing", ""
        if building and wf_state == "success" and (state == "missing" or only_new and state == "failed"):
            # The preview says what the build made a little later than the build ends.
            behind += poll_seconds
            state = "pending" if behind < PREVIEW_GRACE else "failed"
            reason = reason or "the build ended well, and no preview came of it"
        base = {k: v for k, v in (("pr", pr), ("head", head), ("repo", repo), ("url", url), ("run_url", run_url), ("reason", reason)) if v}
        if state == "ready":
            return {**base, "status": state, "triggered": triggered}
        if state in ("failed", "error"):
            return {**base, "status": "failed", "triggered": triggered, "fallback": "stand"}
        if state == "missing":
            if trigger_comment and not triggered:
                known_ids = all_ids
                posted = _gh_run(cwd, "pr", "comment", str(pr), *(["--repo", repo] if repo else []), "--body", trigger_comment)
                if posted.returncode != 0:
                    return {**base, "status": "failed", "triggered": False, "fallback": "stand",
                            "reason": f"failed to post {trigger_comment!r}: {(posted.stderr or posted.stdout).strip()[:300]}"}
                # The new build gets the whole time, however long the old one was waited for.
                triggered, triggered_ts, deadline = True, time.time(), time.monotonic() + seconds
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
    wait.add_argument("--serves-another", action="store_true",
                      help="the preview that is ready shows another change: ask for a new one (needs --workflow and --trigger-comment)")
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
        checkout = run.dir / review_access.CHECKOUT_DIR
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
            serves_another=args.serves_another,
        )
    print(yaml.safe_dump(result, sort_keys=False, allow_unicode=True).rstrip())
    return scheme.EXIT_DONE if result.get("status") == "ready" else scheme.EXIT_FAILED
