"""The brainstorm-task flow (`agent-brainstorm`): context prefetch, the brainstorm chat, report filing."""

from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

import agent_models
import agent_projects as projects
import agent_vendors
import run_chat
import run_dispatch
import run_manifest as manifest
import vendor_routing
import workflow_context as wctx

INNER_ENV_VAR = "AGENT_WORKFLOW_INNER"
DEFAULT_BRAINSTORM_TIMEOUT_MINUTES = 90.0

REVIEW_DEPTH_MODELS: dict[str, tuple[str, str]] = {
    "standard": ("t2", "high"),
    "deep": ("t3", "high"),
    "audit": ("t3", "xhigh"),
}

DEVELOP_REVIEW_PROFILE_MODELS: dict[str, tuple[str, str]] = {
    "fast": ("t2", "medium"),
    "standard": ("t3", "medium"),
    "deep": ("t3", "high"),
    "critical": ("t3", "xhigh"),
    "exceptional": ("t4", "high"),
}

BRAINSTORM_DEPTH_MODELS: dict[str, tuple[str, str]] = {
    "spike": ("t2", "high"),
    "bounded": ("t2", "high"),
    "architectural": ("t3", "high"),
    "auto": ("t3", "high"),
}


class BlueprintError(ValueError):
    """Raised when a blueprint command cannot proceed."""


def _make_run_dir(workflow: str, slug: str, explicit: str | None = None) -> tuple[str, Path]:
    if explicit:
        path = Path(explicit).expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path.name, path
    stamp = wctx.utc_now()[:10]
    suffix = secrets.token_hex(3)
    run_id = f"{stamp}-{workflow}-{wctx.safe_slug(slug, workflow, 28)}-{suffix}"
    root = projects.home()
    if root.is_dir():
        path = (root / "blueprint-runs" / run_id).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return run_id, path
    path = Path(tempfile.mkdtemp(prefix=f"agent-{workflow}-")).resolve()
    return path.name, path


def _state_path(run_dir: Path) -> Path:
    return run_dir / "state.yaml"


def _load_state(run_dir: str | Path) -> tuple[Path, dict[str, Any]]:
    folder = Path(run_dir).expanduser().resolve()
    path = _state_path(folder)
    if not path.is_file():
        raise BlueprintError(f"no blueprint state.yaml in {folder}")
    data = wctx.load_yaml_mapping(path)
    if data.get("kind") != "agent-blueprint":
        raise BlueprintError(f"{path} is not an agent-blueprint state file")
    return folder, data


def _save_state(run_dir: Path, state: dict[str, Any]) -> None:
    state["updated"] = wctx.utc_now()
    wctx.save_yaml_atomic(_state_path(run_dir), state)


def _project_env_passthrough() -> dict[str, str]:
    env: dict[str, str] = {INNER_ENV_VAR: "1"}
    for key in (projects.EVENT_VARIABLE, projects.PAIR_VARIABLE, "AGENT_PROJECTS_PROJECT"):
        val = os.environ.get(key)
        if val:
            env[key] = val
    return env


def _safe_ticket_take(
    ticket: str | None,
    workflow: str,
    project: str | None,
    title: str | None,
    cwd: str,
    chat_id: str,
) -> dict[str, Any] | None:
    if not ticket or not projects.home().is_dir():
        return None
    with contextlib.suppress(Exception):
        return projects.ticket_take(ticket, workflow, project, title, cwd, chat_id)
    return None


def _safe_ticket_release(
    ticket: str | None,
    result: str | None,
    pr: str | None,
    chat_id: str,
) -> None:
    if not ticket or not projects.home().is_dir():
        return
    with contextlib.suppress(Exception):
        projects.ticket_release(ticket, result, pr, chat_id)


def _safe_report_add(
    project: str | None,
    ticket: str | None,
    kind: str,
    report_path: str | Path | None,
) -> dict[str, Any] | None:
    effective_project = project or os.environ.get("AGENT_PROJECTS_PROJECT")
    if not effective_project or not ticket or not report_path or not projects.home().is_dir():
        return None
    if not Path(report_path).is_file():
        return None
    with contextlib.suppress(Exception):
        return projects.report_add(effective_project, ticket, kind, str(report_path))
    return None


def _dispatch_model_label(parsed: dict[str, Any], role: str) -> str:
    model = str(parsed.get("model") or parsed.get("requested_model") or "").strip()
    effort = str(parsed.get("effort") or "").strip()
    if not model:
        return ""
    return agent_models.format_tier(model, effort, role=role)


def _host_model_warning(
    skill: str,
    *,
    depth: str | None = None,
    policy_mode: str | None = None,
) -> str | None:
    """Return a one-line recommendation when the calling interactive chat runs on an unsuitable model."""
    with contextlib.suppress(Exception):
        chk = vendor_routing.check_main_model_for_skill(skill, depth=depth, policy_mode=policy_mode)
        if chk.get("fit") not in ("ok", "unknown") and chk.get("message"):
            return str(chk["message"])
    return None


def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    with contextlib.suppress(ValueError):
        return datetime.strptime(value.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return None


def _find_recent_brainstorm(
    ticket: str | None,
    base_sha: str | None,
    *,
    max_age_hours: float = 12.0,
) -> dict[str, Any] | None:
    """Return metadata for a recently completed brainstorm of the same ticket at the same Base-SHA."""
    if not ticket or not base_sha:
        return None
    runs_root = projects.home() / "blueprint-runs"
    if not runs_root.is_dir():
        return None
    now = datetime.now(timezone.utc)
    slug = wctx.safe_slug(ticket, "brainstorm", 28)
    best: tuple[datetime, dict[str, Any]] | None = None
    for state_file in runs_root.glob(f"*-brainstorm-{slug}-*/state.yaml"):
        with contextlib.suppress(Exception):
            data = wctx.load_yaml_mapping(state_file)
            status_val = data.get("status")
            if data.get("workflow") != "brainstorm":
                continue
            if status_val == "ready_for_synthesis":
                sp = data.get("scope_path")
                if not (sp and Path(str(sp)).is_file()):
                    continue
            elif status_val != "completed":
                continue
            if str(data.get("ticket") or "").upper() != ticket.upper():
                continue
            if str(data.get("base_sha") or "") != base_sha:
                continue
            ts = _parse_utc(data.get("finished") or data.get("created"))
            if ts is None:
                continue
            age_h = (now - ts).total_seconds() / 3600.0
            if age_h < 0 or age_h > max_age_hours:
                continue
            if best is None or ts > best[0]:
                best = (ts, {
                    "run_id": data.get("run_id"),
                    "run_dir": str(state_file.parent),
                    "report_path": data.get("report_path"),
                    "scope_path": data.get("scope_path"),
                    "age_minutes": round(age_h * 60.0, 1),
                })
    return best[1] if best else None


NON_TICKET_PREFIXES = frozenset({
    "UTF", "SHA", "MD", "ES", "HTTP", "HTTPS", "TLS", "SSL", "RFC", "ISO",
    "NODE", "PR", "MR", "CPU", "RAM", "JDK", "JVM", "PHP", "SQL", "EC",
    "AWS", "GCP", "ARM", "X", "V", "P", "R",
})


def _infer_ticket_id(text: str) -> str | None:
    for match in re.finditer(r"\b([A-Z][A-Z0-9]{1,9})-([0-9]+)\b", text or "", re.IGNORECASE):
        prefix = match.group(1).upper()
        if prefix in NON_TICKET_PREFIXES:
            continue
        return f"{prefix}-{match.group(2)}"
    return None


def _unique_report_path(directory: Path, stem: str, suffix: str = ".md") -> Path:
    candidate = directory / f"{stem}{suffix}"
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        candidate = directory / f"{stem}-{idx}{suffix}"
        if not candidate.exists():
            return candidate
        idx += 1


def _build_linear_sections(
    linear_ctx: dict[str, Any],
    *,
    exclude_doc_ids: set[str] | None = None,
    exclude_scope_docs: bool = False,
    include_pr_urls: bool = True,
    exclude_bot_reports: bool = False,
) -> tuple[list[tuple[str, str, bool]], dict[str, Any]]:
    sections: list[tuple[str, str, bool]] = []
    raw: dict[str, Any] = {}
    if not linear_ctx.get("available"):
        if linear_ctx.get("error"):
            sections.append(("Linear Status", f"Unavailable: {linear_ctx['error']}", False))
        return sections, raw
    issue = linear_ctx["issue"]
    raw["linear-issue.json"] = issue
    meta_lines = [
        f"- **Ticket:** `{issue.get('identifier')}` — {issue.get('title') or ''}",
        f"- **URL:** {issue.get('url') or 'n/a'}",
        f"- **State:** {(issue.get('state') or {}).get('name') or 'unknown'}",
        f"- **Assignee:** {(issue.get('assignee') or {}).get('name') or 'unassigned'}",
        f"- **Project:** {(issue.get('project') or {}).get('name') or 'none'}",
    ]
    labels = [node.get("name") for node in ((issue.get("labels") or {}).get("nodes") or []) if node.get("name")]
    if labels:
        meta_lines.append(f"- **Labels:** {', '.join(labels)}")
    if include_pr_urls and linear_ctx.get("pr_urls"):
        meta_lines.append(f"- **Linked PRs:** {', '.join(linear_ctx['pr_urls'])}")
    sections.append(("Ticket Metadata", "\n".join(meta_lines), False))
    if issue.get("description"):
        sections.append(("Ticket Description", str(issue["description"]), True))
    comments = (issue.get("comments") or {}).get("nodes") or []
    if comments:
        raw["linear-comments.json"] = comments
        comment_lines = []
        for item in comments:
            body = str(item.get("body") or "")
            if exclude_bot_reports and (
                body.lstrip().startswith("$develop-please:")
                or body.lstrip().startswith("/develop-please:")
            ):
                continue
            author = ((item.get("user") or {}).get("name") or (item.get("botActor") or {}).get("name") or "unknown")
            comment_lines.append(f"[{item.get('createdAt', '')}] {author}:\n{body}")
        if comment_lines:
            sections.append(("Ticket Comments", "\n\n---\n\n".join(comment_lines), True))
    scope_doc_id = str((linear_ctx.get("scope_document") or {}).get("id") or "")
    docs = linear_ctx.get("documents") or []
    if docs:
        raw["linear-documents.json"] = docs
        for doc in docs:
            doc_id = str(doc.get("id") or "")
            title = str(doc.get("title") or "Attached Document")
            if exclude_doc_ids and doc_id and doc_id in exclude_doc_ids:
                continue
            if exclude_scope_docs and (
                (scope_doc_id and doc_id == scope_doc_id)
                or "scope" in title.lower()
            ):
                continue
            content = str(doc.get("content") or "")
            if content:
                sections.append((f"Attached Document: {title}", content, True))
    siblings = linear_ctx.get("siblings") or []
    if siblings:
        sib_lines = [
            f"- `{node.get('identifier')}` [{(node.get('state') or {}).get('name') or '?'}]: {node.get('title') or ''}"
            for node in siblings
        ]
        sections.append(("Sibling Tickets in Same Linear Project", "\n".join(sib_lines), True))
    return sections, raw


def _write_blind_goal_bundle(
    folder: Path,
    slug: str,
    ctx: dict[str, Any],
    *,
    raw_input: str = "",
    original_request_text: str = "",
) -> str:
    """Write a stripped goal-only bundle for blind `approach-planner (Mode: fresh)`:
    contains repo snapshot, ticket goal/comments/siblings, and developer notes — NEVER prior Scope or PR diffs."""
    snap = ctx["git"]
    sections: list[tuple[str, str, bool]] = [
        (
            "Repository & Base Snapshot (Blind Goal-Only Packet)",
            "\n".join([
                f"- **Repo:** `{snap['repo_root']}`",
                f"- **Base:** `{snap['base_ref']}` (`{snap['base_sha'][:12]}`)",
                "- **Isolation:** Existing Scope, Technical approach, and PR diffs are intentionally excluded so you derive the cleanest solution from the Goal and repository code alone.",
            ]),
            False,
        )
    ]
    if original_request_text.strip():
        sections.append(("Original User Request (Verbatim)", original_request_text.strip(), True))
    if raw_input.strip() and raw_input.strip() != original_request_text.strip():
        sections.append(("Developer Notes / Spec Input", raw_input.strip(), True))
    lin_secs, _ = _build_linear_sections(
        ctx["linear"],
        exclude_scope_docs=True,
        include_pr_urls=False,
        exclude_bot_reports=True,
    )
    sections.extend(lin_secs)
    blind_dir = folder / "blind"
    blind_dir.mkdir(parents=True, exist_ok=True)
    info = wctx.write_context_bundle(
        blind_dir,
        "blind-goal-bundle.md",
        f"Blind Goal Context: {slug}",
        sections,
        {},
    )
    return info["bundle_path"]


def _build_pr_sections(pr_ctx: dict[str, Any]) -> tuple[list[tuple[str, str, bool]], dict[str, Any]]:
    sections: list[tuple[str, str, bool]] = []
    raw: dict[str, Any] = {}
    if not pr_ctx.get("available"):
        if pr_ctx.get("error"):
            sections.append(("GitHub PR Status", f"Unavailable: {pr_ctx['error']}", False))
        return sections, raw
    pr = pr_ctx["pr"]
    raw["github-pr.json"] = pr
    meta_lines = [
        f"- **PR:** #{pr.get('number')} — {pr.get('title') or ''}",
        f"- **URL:** {pr.get('url') or ''}",
        f"- **State:** {pr.get('state')} (draft={pr.get('isDraft')})",
        f"- **Branches:** `{pr.get('headRefName')}` -> `{pr.get('baseRefName')}` (head `{str(pr.get('headRefOid') or '')[:12]}`)",
        f"- **Size:** +{pr.get('additions', 0)}/-{pr.get('deletions', 0)} across {pr.get('changedFiles', 0)} files",
    ]
    sections.append(("Pull Request Metadata", "\n".join(meta_lines), False))
    if pr.get("body"):
        sections.append(("Pull Request Description", str(pr["body"]), True))
    if pr_ctx.get("check_runs"):
        raw["github-check-runs.json"] = pr_ctx["check_runs"]
        runs = pr_ctx["check_runs"].get("check_runs") or []
        if runs:
            lines = [f"- `{r.get('name')}`: {r.get('status')} / {r.get('conclusion')}" for r in runs[:40]]
            sections.append(("CI Check Runs", "\n".join(lines), False))
    if pr_ctx.get("review_threads"):
        raw["github-review-threads.json"] = pr_ctx["review_threads"]
        nodes = (((pr_ctx["review_threads"].get("pull_request") or {}).get("reviewThreads") or {}).get("nodes") or [])
        unresolved = [t for t in nodes if not t.get("isResolved")]
        if unresolved:
            lines = []
            for t in unresolved[:20]:
                first = ((t.get("comments") or {}).get("nodes") or [{}])[0]
                lines.append(f"- `{t.get('path')}:{t.get('line')}`: {str(first.get('body') or '')[:300]}")
            sections.append((f"Unresolved Review Threads ({len(unresolved)})", "\n".join(lines), True))
    if pr_ctx.get("comments"):
        raw["github-comments.json"] = pr_ctx["comments"]
    receipt = pr_ctx.get("validation_receipt") or {}
    if receipt.get("found"):
        raw["validation-receipt.json"] = receipt
        lines = []
        for c in (receipt.get("checks") or []):
            if isinstance(c, dict):
                cmd = c.get("command") or c.get("name") or ""
                summary = c.get("summary") or c.get("status") or ""
                recorded = c.get("recorded_at")
                suffix = f" ({recorded})" if recorded else ""
                lines.append(f"- `{cmd}` — {summary}{suffix}" if cmd else f"- {summary}{suffix}")
            elif c is not None and str(c).strip():
                lines.append(f"- {c}")
        sections.append((f"Clean-HEAD Validation Receipt ({str(receipt.get('head_sha') or '')[:12]})", "\n".join(lines), False))
    return sections, raw


def _select_pr_for_workspace(
    pr_urls: list[str],
    workspace_root: str,
) -> tuple[int | None, str | None, dict[str, Any]]:
    """Select the PR linked from Linear that belongs to `workspace_root`'s origin repo.

    When multiple PRs belong to the same repo, prefer the first open PR; when no linked PR
    belongs to `workspace_root`'s repo, fall back to the first parsed PR so downstream fetch
    fails closed with a clear repo-mismatch error rather than silently reviewing local HEAD.
    """
    parsed: list[dict[str, Any]] = []
    for raw_url in pr_urls:
        info = wctx.parse_target(raw_url)
        if info.get("pr") is not None:
            parsed.append(info)
    if not parsed:
        return None, None, {"available": False}

    workspace_repo: str | None = None
    try:
        owner, name = projects._infer_github_repo(None, workspace_root)
        workspace_repo = f"{owner}/{name}".lower()
    except projects.ProjectsError:
        workspace_repo = None

    same_repo = (
        [item for item in parsed if (item.get("repo") or "").lower() == workspace_repo]
        if workspace_repo
        else []
    )
    if len(same_repo) == 1:
        chosen = same_repo[0]
        return chosen["pr"], chosen.get("repo"), wctx.fetch_github_pr_context(
            chosen["pr"], repo=chosen.get("repo"), cwd=workspace_root
        )
    if len(same_repo) > 1:
        first_ctx: dict[str, Any] = {"available": False}
        for idx, candidate in enumerate(same_repo):
            ctx = wctx.fetch_github_pr_context(candidate["pr"], repo=candidate.get("repo"), cwd=workspace_root)
            if idx == 0:
                first_ctx = ctx
            if ctx.get("available") and str((ctx.get("pr") or {}).get("state") or "").upper() == "OPEN":
                return candidate["pr"], candidate.get("repo"), ctx
        return same_repo[0]["pr"], same_repo[0].get("repo"), first_ctx

    fallback = parsed[0]
    return fallback["pr"], fallback.get("repo"), wctx.fetch_github_pr_context(
        fallback["pr"], repo=fallback.get("repo"), cwd=workspace_root
    )


def _collect_shared_context(
    *,
    target_info: dict[str, Any],
    workspace: Path,
    base: str | None,
    include_siblings: bool,
) -> dict[str, Any]:
    snap = wctx.git_snapshot(workspace, base=base)
    ticket = target_info.get("ticket")
    pr_num = target_info.get("pr")
    pr_repo = target_info.get("repo")

    if not ticket and snap["branch"]:
        ticket = _infer_ticket_id(snap["branch"])

    linear_ctx: dict[str, Any] = {"available": False}
    pr_ctx: dict[str, Any] = {"available": False}
    pr_fetched = False
    if ticket:
        linear_ctx = wctx.fetch_linear_context(ticket, include_siblings=include_siblings)
        if pr_num is None and linear_ctx.get("pr_urls"):
            pr_num, pr_repo, pr_ctx = _select_pr_for_workspace(linear_ctx["pr_urls"], snap["repo_root"])
            pr_fetched = pr_num is not None

    if pr_num is not None and not pr_fetched:
        pr_ctx = wctx.fetch_github_pr_context(pr_num, repo=pr_repo, cwd=snap["repo_root"])
    if pr_num is not None and not ticket and pr_ctx.get("available"):
        pr_obj = pr_ctx["pr"]
        for text_src in (pr_obj.get("title") or "", pr_obj.get("headRefName") or "", pr_obj.get("body") or ""):
            found_id = _infer_ticket_id(text_src)
            if found_id:
                ticket = found_id
                linear_ctx = wctx.fetch_linear_context(ticket, include_siblings=include_siblings)
                break

    local_scope = wctx.find_local_scope_file(snap["repo_root"], ticket)
    scope_text = ""
    scope_source = None
    if linear_ctx.get("scope_document") and linear_ctx["scope_document"].get("content"):
        scope_text = str(linear_ctx["scope_document"]["content"])
        scope_source = f"linear:{linear_ctx['scope_document'].get('title') or 'Scope'}"
    elif local_scope is not None:
        with contextlib.suppress(OSError):
            scope_text = local_scope.read_text(encoding="utf-8")
            scope_source = str(local_scope)

    fresh_scope = (
        wctx.check_fresh_scope(snap["repo_root"], scope_text, snap["base_ref"])
        if scope_text
        else {"fresh": False, "reason": "no Scope document found", "base_sha": "", "owning_modules": [], "changed_files": []}
    )
    ticket_rec = wctx.ticket_record_context(ticket)
    uib = wctx.detect_uibakery(snap["repo_root"])

    return {
        "git": snap,
        "ticket": ticket,
        "pr_number": pr_num,
        "pr_repo": pr_repo,
        "linear": linear_ctx,
        "pr": pr_ctx,
        "scope_source": scope_source,
        "scope_text": scope_text,
        "fresh_scope": fresh_scope,
        "ticket_record": ticket_rec,
        "uibakery": uib,
    }


# ---------------------------------------------------------------------------
# 1. agent-review
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 2. agent-brainstorm
# ---------------------------------------------------------------------------


def run_brainstorm(
    *,
    target: str | None = None,
    input_file: str | None = None,
    workspace: str | None = None,
    depth: str = "auto",
    mode: str = "autopilot",
    headless: bool = False,
    with_planner: bool = False,
    with_cost_check: bool = False,
    with_test_review: bool = False,
    vendor: str = "auto",
    vendors: str | list[str] | None = None,
    model: str | None = None,
    effort: str | None = None,
    notes_file: str | None = None,
    cross: bool = False,
    base: str | None = None,
    run_dir: str | None = None,
    project: str | None = None,
    timeout_minutes: float = DEFAULT_BRAINSTORM_TIMEOUT_MINUTES,
    strict_reserve: bool = False,
    force: bool = False,
) -> tuple[int, str, dict[str, Any]]:
    raw_input = ""
    if input_file:
        raw_input = Path(input_file).expanduser().read_text(encoding="utf-8")
    if notes_file and Path(notes_file).expanduser().is_file():
        extra_notes = Path(notes_file).expanduser().read_text(encoding="utf-8").strip()
        if extra_notes:
            raw_input = f"{raw_input.rstrip()}\n\n{extra_notes}".strip() if raw_input.strip() else extra_notes
    target_info = wctx.parse_target(target) if target else {"kind": "local", "raw": "brainstorm", "ticket": None, "pr": None, "repo": None, "ref": None}
    work_path = Path(workspace or os.getcwd()).expanduser().resolve()
    ctx = _collect_shared_context(
        target_info=target_info, workspace=work_path, base=base, include_siblings=True
    )
    snap = ctx["git"]
    ticket = ctx["ticket"]
    slug = ticket or wctx.safe_slug(target_info["raw"], "brainstorm")

    # Duplicate-brainstorm guard: prevent accidental re-runs on the same ticket + Base-SHA within 12h.
    if ticket and not force:
        recent = _find_recent_brainstorm(ticket, snap.get("base_sha"))
        if recent:
            model_warn = _host_model_warning("brainstorm-task", depth=depth)
            dup_lines = [
                f"### Brainstorm skipped: recent run already completed for `{ticket}` ({recent['age_minutes']} min ago at same Base-SHA `{snap['base_sha'][:12]}`)",
                f"- **Existing run:** `{recent['run_dir']}`",
            ]
            if model_warn:
                dup_lines.insert(0, f"> ⚠️ {model_warn}")
            if recent.get("scope_path"):
                dup_lines.append(f"- **Existing scope:** `{recent['scope_path']}`")
            if recent.get("report_path"):
                dup_lines.append(f"- **Existing report:** `{recent['report_path']}`")
            dup_lines.append("- Pass `--force` to run a fresh brainstorm anyway.")
            dup_state = {
                "kind": "agent-blueprint",
                "schema_version": 1,
                "workflow": "brainstorm",
                "run_id": recent.get("run_id"),
                "status": "duplicate_skipped",
                "phase": "done",
                "target": target_info["raw"],
                "ticket": ticket,
                "base_sha": snap["base_sha"],
                "scope_path": recent.get("scope_path"),
                "report_path": recent.get("report_path"),
                "existing_run_dir": recent.get("run_dir"),
            }
            dup_dirs = [
                f"existing_run_dir: {recent['run_dir']}",
                "reuse the existing brainstorm report/scope above, or re-run with `--force` if requirements changed or this ticket was intentional",
            ]
            if model_warn:
                dup_dirs.append(f"show the one-line model recommendation above to the developer once: {model_warn}")
            return 0, wctx.format_for_chat("\n".join(dup_lines), dup_dirs), dup_state

    run_id, folder = _make_run_dir("brainstorm", slug, explicit=run_dir)
    chat_id = f"blueprint-{run_id}"

    # Ensure scope target lives in main checkout when invoked inside a linked worktree!
    scope_dir = wctx.ensure_reports_dir(snap["repo_root"], prefer_main_checkout=True)
    target_scope_path = scope_dir / f"{wctx.utc_now()[:10]}-{wctx.safe_slug(slug, 'scope')}-scope.md"

    default_model, default_effort = BRAINSTORM_DEPTH_MODELS.get(depth, ("t3", "high"))
    req_model = model or default_model
    req_effort = effort or default_effort
    primary_sel = vendor_routing.select_vendor(
        req_model, preferred=vendor, order=vendors, strict_reserve=strict_reserve
    )
    if not primary_sel["vendor"]:
        state = {
            "kind": "agent-blueprint",
            "schema_version": 1,
            "workflow": "brainstorm",
            "run_id": run_id,
            "status": "blocked",
            "phase": "vendor_select",
            "target": target_info["raw"],
            "ticket": ticket,
            "workspace": snap["repo_root"],
            "error": primary_sel["reason"],
            "created": wctx.utc_now(),
            "finished": wctx.utc_now(),
            "turns": [],
        }
        _save_state(folder, state)
        return 1, wctx.format_for_chat(f"Brainstorm blocked: {primary_sel['reason']}", [f"state: {folder / 'state.yaml'}"]), state

    primary_vendor = primary_sel["vendor"]
    primary_model = primary_sel["model"]

    sections: list[tuple[str, str, bool]] = [
        (
            "Repository & Base Snapshot",
            "\n".join([
                f"- **Repo:** `{snap['repo_root']}` (main checkout: `{snap['main_checkout']}`)",
                f"- **Branch:** `{snap['branch']}` (`{snap['head_sha'][:12]}`)",
                f"- **Base:** `{snap['base_ref']}` (`Base-SHA: {snap['base_sha']}`, behind={snap['base_behind']} by {snap['base_behind_count']})",
                f"- **Target scope file path:** `{target_scope_path}`",
            ]),
            False,
        )
    ]
    raw_artifacts: dict[str, Any] = {"git-snapshot.json": snap}
    if raw_input.strip():
        sections.append(("Developer Notes / Spec Input", raw_input, True))
        raw_artifacts["developer-input.md"] = raw_input
    scope_doc_id = (
        str((ctx["linear"].get("scope_document") or {}).get("id") or "")
        if (ctx["scope_source"] or "").startswith("linear:")
        else ""
    )
    lin_secs, lin_raw = _build_linear_sections(
        ctx["linear"],
        exclude_doc_ids={scope_doc_id} if scope_doc_id else None,
    )
    sections.extend(lin_secs)
    raw_artifacts.update(lin_raw)
    if ctx["pr"].get("available"):
        pr_secs, pr_raw = _build_pr_sections(ctx["pr"])
        sections.extend(pr_secs)
        raw_artifacts.update(pr_raw)
        pr_obj = ctx["pr"].get("pr") or {}
        pr_head_sha = str(pr_obj.get("headRefOid") or "")
        if pr_head_sha:
            stat_proc = wctx._git(Path(snap["repo_root"]), "diff", "--stat", f"{snap['base_ref']}...{pr_head_sha}")
            if stat_proc.returncode == 0 and stat_proc.stdout.strip():
                sections.append((f"Linked PR Diff Stat (`{snap['base_ref']}...{pr_head_sha[:12]}`)", stat_proc.stdout.strip(), False))
    if ctx["scope_source"] and ctx["scope_text"]:
        sections.append((f"Existing Baseline Scope ({ctx['scope_source']})", ctx["scope_text"], True))
    if ctx["ticket_record"].get("available"):
        raw_artifacts["ticket-record.json"] = ctx["ticket_record"]

    bundle_info = wctx.write_context_bundle(
        folder,
        "discovery-bundle.md",
        f"Brainstorm Discovery Bundle: {slug}",
        sections,
        raw_artifacts,
    )
    blind_bundle_path = _write_blind_goal_bundle(folder, slug, ctx, raw_input=raw_input)

    state: dict[str, Any] = {
        "kind": "agent-blueprint",
        "schema_version": 1,
        "workflow": "brainstorm",
        "run_id": run_id,
        "chat_id": chat_id,
        "status": "running",
        "phase": "discovery",
        "target": target_info["raw"],
        "ticket": ticket,
        "base_sha": snap["base_sha"],
        "workspace": snap["repo_root"],
        "worktree": None,
        "depth": depth,
        "mode": mode,
        "headless": headless,
        "vendor": primary_vendor,
        "model": primary_model,
        "effort": req_effort,
        "bundle_path": bundle_info["bundle_path"],
        "blind_bundle_path": blind_bundle_path,
        "scope_path": str(target_scope_path),
        "report_path": None,
        "planner_report_path": None,
        "planner_model": None,
        "cost_check_path": None,
        "cost_check_model": None,
        "test_review_path": None,
        "test_review_model": None,
        "created": wctx.utc_now(),
        "finished": None,
        "turns": [],
        "error": None,
    }
    _save_state(folder, state)

    title_hint = (ctx["linear"].get("issue") or {}).get("title") if ctx["linear"].get("available") else None
    _safe_ticket_take(ticket, "brainstorm", project, title_hint, snap["repo_root"], chat_id)

    try:
        # Optional read-only approach-planner blind challenger
        run_planner = with_planner or depth == "architectural"
        if run_planner:
            planner_vendor = primary_vendor
            if cross:
                c_sel = vendor_routing.select_cross_vendor(primary_vendor, "t3", order=vendors)
                if c_sel["vendor"]:
                    planner_vendor = c_sel["vendor"]
            blind_dir = Path(blind_bundle_path).parent
            planner_prompt = blind_dir / "approach-planner-prompt.md"
            planner_prompt.write_text(
                "\n".join([
                    "Mode: fresh",
                    f"Read the blind goal-only context at: {blind_bundle_path}",
                    "Inspect the relevant repository modules and propose the minimal, cleanest technical approach from the Goal alone (no prior Scope or PR diff).",
                    "Find the closest existing repo analog first (code, UI, and test layer), name every affected UI/API surface, propose a minimal alternative if any requirement prescribes a heavy mechanism, and cite repo-root-relative paths.",
                ]) + "\n",
                encoding="utf-8",
            )
            p_code, p_yaml = run_dispatch.dispatch(
                role="approach-planner",
                profile="deep" if depth in ("architectural", "auto") else "standard",
                prompt_file=str(planner_prompt),
                workspace=snap["repo_root"],
                vendor=planner_vendor,
                read_dirs=[str(blind_dir)],
            )
            p_parsed = yaml.safe_load(p_yaml) or {}
            p_status = p_parsed.get("execution_status") or ("completed" if p_code == 0 else "failed")
            p_label = _dispatch_model_label(p_parsed, "approach-planner")
            if p_code == 0 and p_status == "completed":
                state["planner_report_path"] = p_parsed.get("report_path")
                state["planner_model"] = p_label or None
            state["turns"].append({
                "number": len(state["turns"]) + 1,
                "phase": "approach-planner",
                "status": p_status,
                "model": p_parsed.get("model") or p_parsed.get("requested_model"),
                "effort": p_parsed.get("effort"),
                "model_label": p_label or None,
                "result": p_parsed.get("report_path"),
                "usage": p_parsed.get("usage"),
                "error": (p_parsed.get("error") or {}).get("message") if isinstance(p_parsed.get("error"), dict) else None,
            })
            _save_state(folder, state)

        if with_cost_check:
            cost_prompt = folder / "cost-check-prompt.md"
            cost_prompt.write_text(
                "\n".join([
                    f"Audit the brainstorm scope/problem in {bundle_info['bundle_path']}"
                    + (f" and approach plan {state['planner_report_path']}" if state["planner_report_path"] else "")
                    + ".",
                    "Identify requirements that prescribe a mechanism instead of an outcome, have no reachable failure, or add disproportionate complexity, with simpler alternatives.",
                ]) + "\n",
                encoding="utf-8",
            )
            c_code, c_yaml = run_dispatch.dispatch(
                role="code-simplicity-review",
                profile="standard",
                prompt_file=str(cost_prompt),
                workspace=snap["repo_root"],
                vendor=primary_vendor,
                attach_reports=[str(state["planner_report_path"])] if state.get("planner_report_path") else None,
                read_dirs=[str(folder)],
            )
            c_parsed = yaml.safe_load(c_yaml) or {}
            c_label = _dispatch_model_label(c_parsed, "code-simplicity-review")
            state["cost_check_path"] = c_parsed.get("report_path")
            state["cost_check_model"] = c_label or None
            state["turns"].append({
                "number": len(state["turns"]) + 1,
                "phase": "cost-check",
                "status": c_parsed.get("execution_status") or ("completed" if c_code == 0 else "failed"),
                "model": c_parsed.get("model") or c_parsed.get("requested_model"),
                "effort": c_parsed.get("effort"),
                "model_label": c_label or None,
                "result": c_parsed.get("report_path"),
                "usage": c_parsed.get("usage"),
            })
            _save_state(folder, state)

        if with_test_review:
            tr_prompt = folder / "test-review-prompt.md"
            tr_prompt.write_text(
                f"Review validation coverage and smallest sufficient test plan for the task described in {bundle_info['bundle_path']}.\n",
                encoding="utf-8",
            )
            t_code, t_yaml = run_dispatch.dispatch(
                role="test-review",
                profile="standard",
                prompt_file=str(tr_prompt),
                workspace=snap["repo_root"],
                vendor=primary_vendor,
                read_dirs=[str(folder)],
            )
            t_parsed = yaml.safe_load(t_yaml) or {}
            t_label = _dispatch_model_label(t_parsed, "test-review")
            state["test_review_path"] = t_parsed.get("report_path")
            state["test_review_model"] = t_label or None
            state["turns"].append({
                "number": len(state["turns"]) + 1,
                "phase": "test-review",
                "status": t_parsed.get("execution_status") or ("completed" if t_code == 0 else "failed"),
                "model": t_parsed.get("model") or t_parsed.get("requested_model"),
                "effort": t_parsed.get("effort"),
                "model_label": t_label or None,
                "result": t_parsed.get("report_path"),
                "usage": t_parsed.get("usage"),
            })
            _save_state(folder, state)

        if not headless:
            state["status"] = "ready_for_synthesis"
            state["phase"] = "ready_for_synthesis"
            state["finished"] = wctx.utc_now()
            _save_state(folder, state)
            lines = [
                f"### Brainstorm discovery ready ({slug})",
                f"- **Base-SHA:** `{snap['base_sha']}` (`{snap['base_ref']}`)",
                f"- **Selected vendor:** `{primary_vendor}` (`{primary_model}`, {req_effort})",
                f"- **Discovery bundle:** `{bundle_info['bundle_path']}`",
                f"- **Target scope file:** `{target_scope_path}`",
            ]
            model_warn = _host_model_warning("brainstorm-task", depth=depth)
            if model_warn:
                lines.insert(0, f"> ⚠️ {model_warn}")
            if state["planner_report_path"]:
                m_suffix = f" — `{state['planner_model']}`" if state.get("planner_model") else ""
                lines.append(f"- **approach-planner report:** `{state['planner_report_path']}`{m_suffix}")
            if state["cost_check_path"]:
                m_suffix = f" — `{state['cost_check_model']}`" if state.get("cost_check_model") else ""
                lines.append(f"- **cost check (code-simplicity-review) report:** `{state['cost_check_path']}`{m_suffix}")
            if state["test_review_path"]:
                m_suffix = f" — `{state['test_review_model']}`" if state.get("test_review_model") else ""
                lines.append(f"- **test-review report:** `{state['test_review_path']}`{m_suffix}")
            directives = [
                f"run_dir: {folder}",
                f"read {bundle_info['bundle_path']}" + (f" and {state['planner_report_path']}" if state["planner_report_path"] else ""),
                f"write canonical scope to {target_scope_path} (include Base-SHA: {snap['base_sha']}, Owning-modules, Fresh-plan-checked)",
                "present the 6-section brainstorm-task report in chat (or ask interactive questions if mode=interactive)",
            ]
            if model_warn:
                directives.append(f"show the one-line model recommendation above to the developer once: {model_warn}")
            return 0, wctx.format_for_chat("\n".join(lines), directives), state

        # Headless synthesis chat (for shell / project_watch triggers)
        synth_dir = folder / "synthesis"
        synth_dir.mkdir(parents=True, exist_ok=True)
        synth_prompt = synth_dir / "brainstorm-prompt.md"
        prompt_lines = [
            f"/brainstorm-task {ticket or target_info['raw']}",
            "",
            f"Mode: {mode} (headless — do not wait for replies; put open decisions in `Needs from you`).",
            f"Pre-fetched discovery bundle (read first, do not repeat Linear fetches): {bundle_info['bundle_path']}",
            f"Write the canonical scope file to: {target_scope_path}",
            f"Record `Base-SHA: {snap['base_sha']}` in the scope header.",
        ]
        if state["planner_report_path"]:
            m_tag = f" [{state['planner_model']}]" if state.get("planner_model") else ""
            prompt_lines.append(
                f"Blind approach-planner output already completed{m_tag}: {state['planner_report_path']} (set `Fresh-plan-checked: yes`)."
            )
        if state["cost_check_path"]:
            m_tag = f" [{state['cost_check_model']}]" if state.get("cost_check_model") else ""
            prompt_lines.append(f"Cost check (code-simplicity-review) output{m_tag}: {state['cost_check_path']}")
        if state["test_review_path"]:
            m_tag = f" [{state['test_review_model']}]" if state.get("test_review_model") else ""
            prompt_lines.append(f"Validation test-review output{m_tag}: {state['test_review_path']}")
        synth_prompt.write_text("\n".join(prompt_lines) + "\n", encoding="utf-8")

        scode, syaml = run_chat.start(
            workspace=snap["repo_root"],
            model=primary_model,
            effort=req_effort,
            prompt_file=str(synth_prompt),
            vendor=primary_vendor,
            run_dir=str(synth_dir),
            name=f"brainstorm:{slug}",
            access="no_writes",
            timeout_minutes=timeout_minutes,
            profile="deep",
            ignore_reserve=True,
            extra_env=_project_env_passthrough(),
        )
        sparsed = yaml.safe_load(syaml) or {}
        result_file = sparsed.get("result")
        run_report_path: Path | None = None
        report_dest: Path | None = None
        if result_file and Path(str(result_file)).is_file():
            content = Path(str(result_file)).read_text(encoding="utf-8", errors="replace")
            run_report_path = folder / "report.md"
            run_report_path.write_text(content, encoding="utf-8")
            rep_dir = wctx.ensure_reports_dir(snap["repo_root"], prefer_main_checkout=True)
            report_dest = _unique_report_path(rep_dir, f"{wctx.utc_now()[:10]}-{wctx.safe_slug(slug, 'brainstorm')}-brainstorm")
            report_dest.write_text(content, encoding="utf-8")

        ok = scode == 0 and sparsed.get("status") == "completed"
        state["status"] = "completed" if ok else "failed"
        state["phase"] = "done"
        state["finished"] = wctx.utc_now()
        state["report_path"] = str(report_dest) if report_dest else (str(run_report_path) if run_report_path else result_file)
        state["run_report_path"] = str(run_report_path) if run_report_path else None
        state["synthesis_chat_dir"] = str(synth_dir)
        state["error"] = sparsed.get("error")
        state["turns"].append({
            "number": len(state["turns"]) + 1,
            "phase": "synthesis",
            "status": sparsed.get("status") or ("completed" if ok else "failed"),
            "result": result_file,
            "usage": sparsed.get("usage"),
            "cost_usd": sparsed.get("cost_usd"),
            "error": sparsed.get("error"),
        })
        _save_state(folder, state)
        if run_report_path:
            _safe_report_add(project, ticket, "brainstorm", run_report_path)

        visible = [
            f"### Brainstorm {state['status']} ({slug})",
            f"- **Vendor:** `{primary_vendor}` (`{primary_model}`, {req_effort})",
            f"- **Scope:** `{target_scope_path}` ({'exists' if target_scope_path.is_file() else 'not written'})",
        ]
        if state["report_path"]:
            visible.append(f"- **Report:** `{state['report_path']}`")
        if state.get("error"):
            visible.append(f"- **Error:** {state['error']}")
        return (0 if ok else 1), wctx.format_for_chat("\n".join(visible), [f"run_dir: {folder}", f"state: {folder / 'state.yaml'}"]), state
    except Exception as exc:  # noqa: BLE001
        state["status"] = "failed"
        state["phase"] = "failed"
        state["finished"] = wctx.utc_now()
        state["error"] = str(exc)
        _save_state(folder, state)
        raise
    finally:
        # Interactive discovery hands synthesis back to the active chat; keep the lease
        # until that synthesis finishes (only release on failure or headless completion).
        if headless or state.get("status") != "ready_for_synthesis":
            _safe_ticket_release(ticket, f"brainstorm {state['status']}", None, chat_id)


def resume_brainstorm(
    *,
    run_dir: str,
    answer: str | None = None,
    answer_file: str | None = None,
    timeout_minutes: float = DEFAULT_BRAINSTORM_TIMEOUT_MINUTES,
) -> tuple[int, str, dict[str, Any]]:
    folder, state = _load_state(run_dir)
    if state.get("workflow") != "brainstorm":
        raise BlueprintError(f"{folder} is a {state.get('workflow')} run, not brainstorm")
    synth_dir = state.get("synthesis_chat_dir")
    if not synth_dir or not (Path(synth_dir) / "chat.yaml").is_file():
        raise BlueprintError("this brainstorm run has no headless synthesis chat to resume")
    text = Path(answer_file).expanduser().read_text(encoding="utf-8") if answer_file else (answer or "")
    if not text.strip():
        raise BlueprintError("provide --answer or --answer-file")
    prompt_file = folder / f"resume-answer-{len(state.get('turns') or []) + 1}.md"
    prompt_file.write_text(text.strip() + "\n", encoding="utf-8")
    code, out_yaml = run_chat.resume(
        run_dir=synth_dir,
        prompt_file=str(prompt_file),
        timeout_minutes=timeout_minutes,
        extra_env=_project_env_passthrough(),
    )
    parsed = yaml.safe_load(out_yaml) or {}
    ok = code == 0 and parsed.get("status") == "completed"
    state["status"] = "completed" if ok else "failed"
    state["finished"] = wctx.utc_now()
    state["report_path"] = parsed.get("result") or state.get("report_path")
    state["error"] = parsed.get("error")
    state.setdefault("turns", []).append({
        "number": len(state.get("turns") or []) + 1,
        "phase": "resume",
        "status": parsed.get("status") or ("completed" if ok else "failed"),
        "result": parsed.get("result"),
        "usage": parsed.get("usage"),
        "cost_usd": parsed.get("cost_usd"),
        "error": parsed.get("error"),
    })
    _save_state(folder, state)
    return (0 if ok else 1), wctx.format_for_chat(
        f"Brainstorm resumed ({state['status']}): {state.get('report_path')}",
        [f"run_dir: {folder}", f"state: {folder / 'state.yaml'}"],
    ), state


def format_status(run_dir: str) -> str:
    folder, state = _load_state(run_dir)
    summary = {
        "run_dir": str(folder),
        "workflow": state.get("workflow"),
        "run_id": state.get("run_id"),
        "status": state.get("status"),
        "phase": state.get("phase"),
        "ticket": state.get("ticket"),
        "vendor": state.get("vendor"),
        "model": state.get("model"),
        "effort": state.get("effort"),
        "bundle_path": state.get("bundle_path"),
        "original_request_path": state.get("original_request_path"),
        "report_path": state.get("report_path"),
        "scope_path": state.get("scope_path"),
        "run_manifest": state.get("run_manifest"),
        "last_worker_job_id": state.get("last_worker_job_id"),
        "pr_url": state.get("pr_url"),
        "turns_count": len(state.get("turns") or []),
        "error": state.get("error"),
    }
    return yaml.safe_dump({k: v for k, v in summary.items() if v is not None}, sort_keys=False, allow_unicode=True)


def format_attach(run_dir: str) -> str:
    folder, state = _load_state(run_dir)
    lines = [
        f"### Blueprint Run Attach ({state.get('workflow')}: {state.get('ticket') or state.get('target')})",
        f"- **Status:** `{state.get('status')}` (phase: `{state.get('phase')}`)",
        f"- **Vendor / Model:** `{state.get('vendor')}` / `{state.get('model')}` ({state.get('effort')})",
        f"- **Workspace:** `{state.get('workspace')}`",
        f"- **Run folder:** `{folder}`",
    ]
    for label, key in (
        ("Report", "report_path"),
        ("Scope", "scope_path"),
        ("Discovery bundle", "bundle_path"),
        ("Original request", "original_request_path"),
        ("Run manifest", "run_manifest"),
    ):
        if state.get(key):
            lines.append(f"- **{label}:** `{state[key]}`")
    if state.get("synthesis_chat_dir"):
        lines.append(f"- **Resume brainstorm:** `agent-brainstorm resume {folder} --answer \"...\"`")
    if state.get("orchestrator_chat_dir"):
        lines.append(f"- **Continue orchestrator chat:** `agent-run-manifest chat-resume {state['orchestrator_chat_dir']} --prompt-file <file>`")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CLI Entry Points
# ---------------------------------------------------------------------------


def _record_early_failure(
    run_dir: str | None,
    *,
    workflow: str,
    target: str | None,
    vendor: str | None,
    error: Exception,
) -> None:
    if not run_dir:
        return
    folder = Path(run_dir).expanduser().resolve()
    state_file = _state_path(folder)
    if state_file.is_file():
        with contextlib.suppress(Exception):
            existing = wctx.load_yaml_mapping(state_file)
            if existing.get("status") not in (None, "running"):
                return
    with contextlib.suppress(Exception):
        folder.mkdir(parents=True, exist_ok=True)
        resolved_vendor = None
        if vendor and vendor not in ("auto", "home"):
            resolved_vendor = agent_vendors.vendor_name(vendor)
        _save_state(
            folder,
            {
                "kind": "agent-blueprint",
                "schema_version": 1,
                "workflow": workflow,
                "run_id": folder.name,
                "status": "failed",
                "phase": "failed",
                "target": str(target or ""),
                "vendor": resolved_vendor,
                "error": str(error),
                "created": wctx.utc_now(),
                "finished": wctx.utc_now(),
                "turns": [],
            },
        )


def _brainstorm_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent-brainstorm", description="Vendor-agnostic Blueprint CLI for engineering brainstorm & scope")
    sub = parser.add_subparsers(dest="subcommand")

    for name in ("run", "prefetch"):
        p = sub.add_parser(name, help="prefetch context and optionally run blind planner / headless synthesis")
        p.add_argument("target", nargs="?", default="", help="ticket ID or short topic")
        p.add_argument("--input-file", help="optional notes/spec file")
        p.add_argument("--workspace", help="repository checkout path (default: cwd)")
        p.add_argument("--depth", default="auto", choices=("auto", "spike", "bounded", "architectural"))
        p.add_argument("--mode", default="autopilot", choices=("autopilot", "interactive"))
        p.add_argument("--headless", action="store_true", help="run synthesis chat headlessly (for shell/triggers)")
        p.add_argument("--with-planner", action="store_true", help="run blind approach-planner job")
        p.add_argument("--with-cost-check", action="store_true", help="run code-simplicity-review cost check")
        p.add_argument("--with-test-review", action="store_true", help="run test-review validation check")
        p.add_argument("--vendor", default="auto")
        p.add_argument("--vendors", help="comma-separated vendor priority order")
        p.add_argument("--model", help="override model or tier (t1-t4)")
        p.add_argument("--effort", choices=agent_models.EFFORTS)
        p.add_argument("--notes-file", help="optional developer notes file")
        p.add_argument("--cross", action="store_true", help="run approach-planner on cross vendor")
        p.add_argument("--base", help="base git ref")
        p.add_argument("--run-dir", help="explicit output directory")
        p.add_argument("--project", help="project name for report filing")
        p.add_argument("--timeout-minutes", type=float, default=DEFAULT_BRAINSTORM_TIMEOUT_MINUTES)
        p.add_argument("--strict-reserve", action="store_true")
        p.add_argument("--force", action="store_true", help="bypass 12h same-ticket same-Base-SHA duplicate guard")

    res_p = sub.add_parser("resume", help="resume a headless brainstorm chat with developer answers")
    res_p.add_argument("run_dir")
    res_p.add_argument("--answer")
    res_p.add_argument("--answer-file")
    res_p.add_argument("--timeout-minutes", type=float, default=DEFAULT_BRAINSTORM_TIMEOUT_MINUTES)

    st_p = sub.add_parser("status", help="show brainstorm state")
    st_p.add_argument("run_dir")
    at_p = sub.add_parser("attach", help="print vendor-agnostic context & resume instructions")
    at_p.add_argument("run_dir")
    return parser


def main_brainstorm(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw or (raw[0] not in ("run", "prefetch", "resume", "status", "attach", "-h", "--help")):
        raw = ["run", *raw]
    args = _brainstorm_parser().parse_args(raw)
    try:
        if args.subcommand == "status":
            print(format_status(args.run_dir), end="")
            return 0
        if args.subcommand == "attach":
            print(format_attach(args.run_dir), end="")
            return 0
        if args.subcommand == "resume":
            code, output, _ = resume_brainstorm(
                run_dir=args.run_dir, answer=args.answer, answer_file=args.answer_file,
                timeout_minutes=args.timeout_minutes,
            )
            print(output, end="")
            return code
        headless = False if args.subcommand == "prefetch" else args.headless
        code, output, _ = run_brainstorm(
            target=args.target, input_file=args.input_file, workspace=args.workspace,
            depth=args.depth, mode=args.mode, headless=headless,
            with_planner=args.with_planner, with_cost_check=args.with_cost_check,
            with_test_review=args.with_test_review, vendor=args.vendor, vendors=args.vendors,
            model=args.model, effort=args.effort, notes_file=args.notes_file,
            cross=args.cross, base=args.base, run_dir=args.run_dir, project=args.project,
            timeout_minutes=args.timeout_minutes, strict_reserve=args.strict_reserve,
            force=args.force,
        )
        print(output, end="")
        return code
    except (BlueprintError, ValueError, agent_models.RunnerError, OSError) as exc:
        if args.subcommand in ("run", "prefetch"):
            _record_early_failure(args.run_dir, workflow="brainstorm", target=args.target, vendor=args.vendor, error=exc)
        print(f"agent-brainstorm: {exc}", file=sys.stderr)
        return 2


