"""Universal Python waiter for pull request preview deployments.

Inspects GitHub deployments, workflow runs, check runs, and PR text/comments in a
deterministic polling loop so review chats spend zero model tokens waiting for a preview.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import workflow_context as wctx

DEFAULT_TIMEOUT_MINUTES = 35
DEFAULT_POLL_SECONDS = 30
TRIGGER_GRACE_SECONDS = 180
ACTIVE_STATUSES = frozenset({"queued", "in_progress", "waiting", "pending", "requested"})
FAILED_CONCLUSIONS = frozenset({"failure", "timed_out", "cancelled", "startup_failure", "error"})
PENDING_BODY_RE = re.compile(
    r"(?im)^(?:status|state|preview)[^\n]*:\s*[^\n]*\b(deploying|pending|building|queued|in[ _-]?progress)\b"
)
INACTIVE_BODY_RE = re.compile(
    r"(?im)^(?:status|state|preview)[^\n]*:\s*[^\n]*\b(deleted|destroyed|removed|stale)\b"
)
FAILED_BODY_RE = re.compile(r"(?im)^(?:status|state|preview)[^\n]*:\s*[^\n]*\b(failed|error|cancelled)\b")
COMMIT_LINE_RE = re.compile(r"(?im)^commit\s*:\s*`?([0-9a-f]{7,40})`?")

sleep = time.sleep


def _parse_iso(value: str | None) -> float | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _gh(cwd: str | Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args], cwd=str(cwd), stdin=subprocess.DEVNULL,
        capture_output=True, text=True, check=False, timeout=timeout,
    )


def _gh_json(cwd: str | Path, *args: str) -> Any:
    done = _gh(cwd, *args)
    if done.returncode != 0 or not done.stdout.strip():
        return None
    try:
        return json.loads(done.stdout)
    except ValueError:
        return None


def _repo_args(repo: str | None) -> list[str]:
    return ["--repo", repo] if repo else []


def _extract_body_preview(body: str, head: str, pattern: re.Pattern[str]) -> tuple[str, str]:
    match = pattern.search(body or "")
    commit_match = COMMIT_LINE_RE.search(body or "")
    body_commit = commit_match.group(1).lower() if commit_match else ""
    stale_commit = bool(body_commit and head and not head.lower().startswith(body_commit) and not body_commit.startswith(head.lower()[:7]))
    if stale_commit:
        return "", "missing"
    if PENDING_BODY_RE.search(body or ""):
        return "", "pending"
    if FAILED_BODY_RE.search(body or ""):
        return "", "failed"
    if INACTIVE_BODY_RE.search(body or ""):
        return "", "missing"
    if match:
        return match.group(0).rstrip(".,;)"), "ready"
    return "", "missing"


def _extract_comment_url(comments: list[dict[str, Any]], head_ts: float | None, pattern: re.Pattern[str]) -> str:
    for item in reversed(comments):
        if not isinstance(item, dict):
            continue
        created = _parse_iso(item.get("createdAt"))
        if head_ts is not None and created is not None and created < head_ts - 60:
            continue
        text = str(item.get("body") or "")
        if INACTIVE_BODY_RE.search(text) or FAILED_BODY_RE.search(text):
            continue
        match = pattern.search(text)
        if match:
            return match.group(0).rstrip(".,;)")
    return ""


def _comment_recently_posted(comments: list[dict[str, Any]], trigger: str | None, head_ts: float | None, now_ts: float) -> bool:
    if not trigger:
        return False
    want = trigger.strip()
    for item in reversed(comments):
        if not isinstance(item, dict):
            continue
        if str(item.get("body") or "").strip() != want:
            continue
        created = _parse_iso(item.get("createdAt"))
        if created is None:
            continue
        if head_ts is not None and created < head_ts - 60:
            continue
        if now_ts - created <= TRIGGER_GRACE_SECONDS:
            return True
    return False


def _inspect_deployments(cwd: str | Path, repo: str, head: str, pattern: re.Pattern[str] | None) -> tuple[str, str]:
    deps = _gh_json(cwd, "api", f"repos/{repo}/deployments?sha={head}&per_page=10")
    if not isinstance(deps, list):
        return "missing", ""
    for dep in deps:
        if not isinstance(dep, dict) or not dep.get("id"):
            continue
        statuses = _gh_json(cwd, "api", f"repos/{repo}/deployments/{dep['id']}/statuses?per_page=5")
        if not isinstance(statuses, list) or not statuses:
            continue
        latest = statuses[0] if isinstance(statuses[0], dict) else {}
        state = str(latest.get("state") or "").lower()
        env_url = str(latest.get("environment_url") or latest.get("target_url") or "").strip()
        if state == "success" and env_url and (pattern is None or pattern.search(env_url)):
            return "ready", env_url
        if state in ACTIVE_STATUSES:
            return "pending", ""
        if state in FAILED_CONCLUSIONS:
            return "failed", ""
    return "missing", ""


def _inspect_workflow(
    cwd: str | Path, repo: str, pr: int, pr_title: str, head: str, workflow: str,
    head_ts: float | None, triggered_ts: float | None, known_run_ids: set[str] | None,
) -> tuple[str, str, set[str]]:
    payload = _gh_json(cwd, "api", f"repos/{repo}/actions/workflows/{workflow}/runs?per_page=30")
    runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
    if not isinstance(runs, list):
        return "missing", "", set()
    all_ids = {str(r.get("id")) for r in runs if isinstance(r, dict) and r.get("id")}
    pr_tag = f"PR #{pr}"
    matched: list[dict[str, Any]] = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        event = str(run.get("event") or "")
        status = str(run.get("status") or "").lower()
        conclusion = str(run.get("conclusion") or "").lower()
        if event == "issue_comment" and status == "completed" and conclusion == "skipped":
            continue
        if event == "pull_request":
            if run.get("head_sha") != head:
                continue
        else:
            title = str(run.get("display_title") or "")
            if title != pr_title and pr_tag not in title:
                continue
            created = _parse_iso(run.get("created_at"))
            if triggered_ts is not None:
                is_new = known_run_ids is not None and str(run.get("id")) not in known_run_ids
                if not is_new and (created is None or created < triggered_ts - 10):
                    continue
            elif head_ts is not None and created is not None and created < head_ts - 60:
                continue
        matched.append(run)
    for run in matched:
        if str(run.get("status") or "").lower() in ACTIVE_STATUSES:
            return "pending", str(run.get("html_url") or ""), all_ids
    for run in matched:
        conclusion = str(run.get("conclusion") or "").lower()
        if conclusion in FAILED_CONCLUSIONS:
            return "failed", str(run.get("html_url") or ""), all_ids
        if conclusion == "success":
            if str(run.get("event") or "") == "issue_comment" and triggered_ts is None:
                continue
            return "success", str(run.get("html_url") or ""), all_ids
    return "missing", "", all_ids


def _inspect_preview_checks(cwd: str | Path, repo: str, head: str) -> tuple[str, str]:
    payload = _gh_json(cwd, "api", f"repos/{repo}/commits/{head}/check-runs?per_page=100")
    checks = payload.get("check_runs") if isinstance(payload, dict) else None
    if not isinstance(checks, list):
        return "missing", ""
    preview_checks = [c for c in checks if isinstance(c, dict) and "preview" in str(c.get("name") or "").lower()]
    for item in preview_checks:
        if str(item.get("status") or "").lower() in ACTIVE_STATUSES:
            return "pending", str(item.get("html_url") or item.get("details_url") or "")
    for item in preview_checks:
        if str(item.get("conclusion") or "").lower() in FAILED_CONCLUSIONS:
            return "failed", str(item.get("html_url") or item.get("details_url") or "")
    for item in preview_checks:
        if str(item.get("conclusion") or "").lower() == "success":
            return "success", str(item.get("html_url") or item.get("details_url") or "")
    return "missing", ""


def inspect_preview(
    cwd: str | Path,
    pr: int,
    *,
    repo: str | None = None,
    head: str | None = None,
    workflow: str | None = None,
    url_pattern: str | None = None,
    trigger_comment: str | None = None,
    triggered_ts: float | None = None,
    known_run_ids: set[str] | None = None,
) -> dict[str, Any]:
    pr_doc = _gh_json(cwd, "pr", "view", str(pr), *_repo_args(repo), "--json",
                      "number,title,body,headRefOid,state,url,comments,commits")
    if not isinstance(pr_doc, dict):
        return {"status": "failed", "pr": pr, "reason": f"could not read PR #{pr} via gh pr view"}
    if not repo:
        parsed = wctx.parse_pr_url(str(pr_doc.get("url") or ""))
        repo = parsed[1] if parsed else None
    pr_head = head or str(pr_doc.get("headRefOid") or "")
    pr_title = str(pr_doc.get("title") or "")
    commits = pr_doc.get("commits") or []
    head_ts = _parse_iso(commits[-1].get("committedDate")) if commits and isinstance(commits[-1], dict) else None
    comments = pr_doc.get("comments") if isinstance(pr_doc.get("comments"), list) else []
    pattern = re.compile(url_pattern) if url_pattern else None

    dep_state, dep_url = _inspect_deployments(cwd, repo, pr_head, pattern) if (repo and pr_head) else ("missing", "")
    all_run_ids: set[str] = set()
    if repo and workflow:
        wf_state, run_url, all_run_ids = _inspect_workflow(
            cwd, repo, pr, pr_title, pr_head, workflow, head_ts, triggered_ts, known_run_ids,
        )
    elif repo and pr_head:
        wf_state, run_url = _inspect_preview_checks(cwd, repo, pr_head)
    else:
        wf_state, run_url = "missing", ""

    body_url, body_state = _extract_body_preview(str(pr_doc.get("body") or ""), pr_head, pattern) if pattern else ("", "missing")
    comment_url = _extract_comment_url(comments, head_ts, pattern) if (pattern and not body_url and not dep_url) else ""
    url = dep_url or body_url or comment_url
    recent_trigger = _comment_recently_posted(comments, trigger_comment, head_ts, time.time())

    base = {"pr": pr, "head": pr_head, "repo": repo, "all_run_ids": all_run_ids, "recent_trigger": recent_trigger}
    if wf_state == "pending" or dep_state == "pending" or body_state == "pending":
        return {**base, "status": "pending", **({"run_url": run_url} if run_url else {})}
    if url and wf_state != "failed" and dep_state != "failed" and body_state != "failed":
        if dep_state == "ready" or wf_state == "success" or body_state == "ready" or comment_url:
            return {**base, "status": "ready", "url": url, **({"run_url": run_url} if run_url else {})}
    if wf_state == "failed" or dep_state == "failed" or body_state == "failed":
        return {**base, "status": "failed", "reason": "preview build failed on this head",
                **({"run_url": run_url} if run_url else {})}
    return {**base, "status": "missing", "reason": "no preview deployment or active build found for this head"}


def wait_for_preview(
    cwd: str | Path,
    pr: int,
    *,
    repo: str | None = None,
    head: str | None = None,
    workflow: str | None = None,
    trigger_comment: str | None = None,
    url_pattern: str | None = None,
    timeout_minutes: float = DEFAULT_TIMEOUT_MINUTES,
    poll_seconds: float = DEFAULT_POLL_SECONDS,
) -> dict[str, Any]:
    deadline = time.monotonic() + max(0.0, timeout_minutes) * 60.0
    triggered = False
    triggered_ts: float | None = None
    known_run_ids: set[str] | None = None

    while True:
        info = inspect_preview(
            cwd, pr, repo=repo, head=head, workflow=workflow, url_pattern=url_pattern,
            trigger_comment=trigger_comment, triggered_ts=triggered_ts, known_run_ids=known_run_ids,
        )
        status = info["status"]
        clean = {k: v for k, v in info.items() if k not in ("all_run_ids", "recent_trigger") and v not in (None, "")}
        if status == "ready":
            return {**clean, "triggered": triggered}
        if status == "failed":
            return {**clean, "triggered": triggered, "fallback": "stand"}
        if status == "missing":
            if trigger_comment and not triggered and not info.get("recent_trigger"):
                known_run_ids = set(info.get("all_run_ids") or ())
                posted = _gh(cwd, "pr", "comment", str(pr), *_repo_args(info.get("repo") or repo),
                             "--body", trigger_comment)
                if posted.returncode != 0:
                    return {
                        **clean, "status": "failed", "triggered": False, "fallback": "stand",
                        "reason": f"failed to post {trigger_comment!r}: {(posted.stderr or posted.stdout).strip()[:300]}",
                    }
                triggered = True
                triggered_ts = time.time()
                print(f"[preview] posted {trigger_comment!r} on PR #{pr}; waiting for build", file=sys.stderr, flush=True)
            elif not (
                (triggered and triggered_ts is not None and time.time() - triggered_ts < TRIGGER_GRACE_SECONDS)
                or info.get("recent_trigger")
            ):
                return {**clean, "triggered": triggered, "fallback": "stand"}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {
                **clean, "status": "timeout", "triggered": triggered, "fallback": "stand",
                "reason": f"preview did not become ready within {timeout_minutes:g} minutes",
            }
        print(f"[preview] PR #{pr}: {status}; polling again in {min(poll_seconds, remaining):.0f}s",
              file=sys.stderr, flush=True)
        sleep(min(poll_seconds, remaining))
