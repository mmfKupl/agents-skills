"""Route, build, register, run, and reconcile one develop-task job, and report usage."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

import run_manifest as manifest

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None

PROFILES = ("fast", "standard", "deep", "critical", "exceptional")
ROLES = (
    "implementation-worker",
    "code-simplicity-review",
    "finding-verifier",
    "approach-planner",
    "test-review",
    "diagnosis-review",
    "project-check",
)
SLUGS = {
    "implementation-worker": "implementation",
    "code-simplicity-review": "simplicity",
    "finding-verifier": "verifier",
    "approach-planner": "approach",
    "test-review": "test-review",
    "diagnosis-review": "diagnosis",
    "project-check": "check",
}
# The default matrix in Claude names; a job on Codex or Antigravity takes that agent's peer.
HAIKU, SONNET, OPUS, FABLE = manifest.CLAUDE_MODEL_PEERS
PLANNING = {
    "fast": (OPUS, "medium"),
    "standard": (OPUS, "medium"),
    "deep": (OPUS, "high"),
    "critical": (OPUS, "xhigh"),
    "exceptional": (FABLE, "high"),
}
REVIEW = {
    "fast": (OPUS, "low"),
    "standard": (OPUS, "medium"),
    "deep": (OPUS, "high"),
    "critical": (OPUS, "xhigh"),
    "exceptional": (FABLE, "high"),
}
# Keep legacy aliases for tests/callers inspecting module constants.
PREFLIGHT = PLANNING
POSTFLIGHT = REVIEW
WORKER_RESUME_MAX_CONTEXT = 200_000
WRITER = {
    "fast": (SONNET, "medium"),
    "standard": (SONNET, "high"),
    "deep": (OPUS, "high"),
    "critical": (OPUS, "high"),
    "exceptional": (OPUS, "high"),
}
SLICES = {
    "visual": (SONNET, "high", ("deep", "critical", "exceptional")),
    "prose": (SONNET, "high", ("deep", "critical", "exceptional")),
    "critical-combined": (OPUS, "xhigh", ("critical",)),
    "exceptional": (FABLE, "high", ("exceptional",)),
}
BUDGETS = {
    "fast": (155000, 180000, 20, 2),
    "standard": (155000, 180000, 30, 3),
    "deep": (210000, 240000, 45, 4),
    "critical": (350000, 400000, 60, 5),
    "exceptional": (220000, 250000, 60, 5),
}
# Headless Antigravity (`agy`) starts with ~35k-50k higher base prompt/tool context,
# receives no mid-turn CHECKPOINT_STEER warning before hard kill, and runs on 1M-window
# Gemini 4 models; 180k/240k guillotined legitimate UI Bakery Bounded/Deep jobs at 181k-252k.
GEMINI_BUDGETS = {
    "fast": (225000, 260000, 20, 2),
    "standard": (225000, 260000, 30, 3),
    "deep": (295000, 340000, 45, 4),
    "critical": (390000, 450000, 60, 5),
    "exceptional": (390000, 450000, 60, 5),
}
# Full orchestrator chats on Gemini (`agent-run-manifest chat`, e.g. `review-task` Final Review)
# coordinate Linear + PR diffs + 3-4 specialist reports in one 1M-window session; 450k caused
# premature rotation (`os.killpg` killing child `dispatch` jobs and doubling review cost).
GEMINI_CHAT_BUDGETS = {
    "fast": (350000, 400000, 20, 2),
    "standard": (350000, 400000, 30, 3),
    "deep": (480000, 550000, 45, 4),
    "critical": (560000, 650000, 60, 5),
    "exceptional": (560000, 650000, 60, 5),
}


def budget_for(profile: str, model_or_vendor: str = "") -> tuple[int, int, int, int]:
    key = model_or_vendor.strip().lower()
    if key == "gemini" or key.startswith("gemini-"):
        return GEMINI_BUDGETS[profile]
    return BUDGETS[profile]


def chat_budget_for(profile: str, vendor: str = "") -> tuple[int, int, int, int]:
    if vendor.strip().lower() == "gemini":
        return GEMINI_CHAT_BUDGETS[profile]
    return BUDGETS[profile]
GPT_PEER = {gpt: claude for claude, gpt in manifest.CLAUDE_MODEL_PEERS.items()}
GPT_PEER.update({"gpt-6-sol": "claude-opus-5-5", "gpt-6.1-sol": "claude-opus-5-5", "gpt-6-astra": "claude-fable-5-2"})
# The agent that cross review goes to from Claude. AGENT_RUNNER_CROSS_VENDOR=codex
# switches it back to Codex.
CROSS_VENDOR = "gemini"
# On Claude, Fable high replaces Opus xhigh: it scores higher at about the same cost per
# task. Its safeguards refuse much security work, so a routed Fable job that a safety
# refusal stops reruns on the strongest Opus route.
CLAUDE_UPGRADES = {(OPUS, "xhigh"): (FABLE, "high")}
REFUSAL_ROUTE = (OPUS, "xhigh")
# Fable has a usage limit of its own, while Opus still runs: "You've hit your Fable
# limit · resets Nov 29, 6am (UTC)". A job stopped by it reruns on the same Opus route.
FABLE_LIMIT = re.compile(r"hit your Fable limit", re.IGNORECASE)
RETRY = """\
A previous job for this packet ran on Claude Fable and stopped on {why}.
This is the rerun on Claude Opus. The worktree may hold that job's partial edits:
check `git status` before you start.

"""
ADAPTER = """\
The runner requires one universal structured output object. Perform the role
contract exactly, but place its complete required role response inside the
universal `report` string. Use `summary` for a short semantic summary and the
remaining universal fields for evidence, validation, warnings, and questions.
The universal status describes job execution, not the role decision:
- use `completed` when the role produced its decision/report, including
  review findings or non-empty cut lists;
- use `blocked` only when the role itself could not execute;
- use `checkpoint` only when instructed by the runner for context rotation.
Do not create subagents or delegate.
"""
WORKER_ADAPTER = """\
Encode role status `implemented` as universal `completed`. Encode role status
`replan_required` or `blocked` as universal `blocked`, and keep the exact role
status and explanation in `report`.
"""


SPECIALISTS = ("test-review", "code-simplicity-review")
SPECIALIST = {
    "fast": (SONNET, "medium"),
    "standard": (SONNET, "high"),
    "deep": (SONNET, "high"),
    "critical": (OPUS, "xhigh"),
    "exceptional": (FABLE, "high"),
}
DIAGNOSIS = {
    "fast": (OPUS, "high"),
    "standard": (OPUS, "high"),
    "deep": (OPUS, "high"),
    "critical": (OPUS, "xhigh"),
    "exceptional": (FABLE, "high"),
}


def route(
    role: str, profile: str, *, slice_kind: str | None = None, gate: str = "preflight",
    lookup: str | None = None,
) -> tuple[str, str, str]:
    """Return the Claude-named model, effort, and the rule that chose them.

    For diagnosis-review, `profile` is the profile of the unresolved cause.
    """
    if role not in ROLES:
        raise manifest.ManifestError(f"unsupported role: {role!r}")
    if profile not in PROFILES:
        raise manifest.ManifestError(f"unsupported profile: {profile!r}")
    if gate != "preflight" and role not in SPECIALISTS:
        raise manifest.ManifestError(f"--for applies only to specialists, not {role}")
    if lookup is not None:
        if role not in SPECIALISTS:
            raise manifest.ManifestError(f"--lookup applies only to specialists, not {role}")
        if lookup not in ("low", "medium", "high"):
            raise manifest.ManifestError(f"unsupported lookup effort: {lookup!r}")
        return HAIKU, lookup, "bounded factual lookup"
    if slice_kind is not None:
        if slice_kind not in SLICES:
            raise manifest.ManifestError(f"unsupported slice: {slice_kind!r}")
        if role != "implementation-worker":
            raise manifest.ManifestError(f"--slice {slice_kind} does not apply to {role}")
        model, effort, profiles = SLICES[slice_kind]
        if profile not in profiles:
            raise manifest.ManifestError(
                f"--slice {slice_kind} applies only to profiles: {', '.join(profiles)}"
            )
        return model, effort, f"{slice_kind} slice in a {profile} task"
    if role == "approach-planner":
        return (*PLANNING[profile], f"{profile} technical approach plan")
    if role == "project-check":
        # It only picks one outcome for a trigger, so the profile does not raise its
        # model; a trigger that wants another one passes --model.
        return HAIKU, "low", "trigger check"
    if role == "finding-verifier":
        # It decides whether a reported defect is real, so it takes the review tier.
        return (*REVIEW[profile], f"{profile} finding verification")
    if role == "implementation-worker":
        return (*WRITER[profile], f"{profile} writer")
    if role == "diagnosis-review":
        return (*DIAGNOSIS[profile], f"diagnosis of a {profile} cause")
    table = DIAGNOSIS if gate == "diagnosis" else SPECIALIST
    return (*table[profile], f"specialist for the {profile} {gate} phase")


def home_vendor() -> str:
    if os.environ.get("CODEX_THREAD_ID"):
        return "codex"
    # Antigravity sets ANTIGRAVITY_AGENT=1 in shell tools and ANTIGRAVITY_CONVERSATION_ID in child workflows.
    if os.environ.get("ANTIGRAVITY_AGENT") == "1" or os.environ.get("ANTIGRAVITY_CONVERSATION_ID"):
        return "gemini"
    return "claude" if os.environ.get("CLAUDECODE") == "1" else "codex"


def cross_vendor() -> str:
    """The agent that reviews Claude's work in cross review."""
    vendor = manifest.vendor_name(os.environ.get("AGENT_RUNNER_CROSS_VENDOR") or CROSS_VENDOR)
    if vendor not in ("codex", "gemini"):
        raise manifest.ManifestError(f"AGENT_RUNNER_CROSS_VENDOR must be codex or gemini, not {vendor!r}")
    return vendor


def target_vendor(role: str, gate: str, vendor: str) -> str:
    """Run every job on the host vendor unless the user named a vendor or cross review."""
    home = home_vendor()
    vendor = manifest.vendor_name(vendor)
    if vendor == "home":
        return home
    if vendor in ("codex", "claude", "gemini"):
        return vendor
    cross = role in ("diagnosis-review", "finding-verifier") or gate in (
        "review", "postflight", "diagnosis"
    )
    if vendor == "cross" and cross:
        return cross_vendor() if home == "claude" else "claude"
    return home


def vendor_model(model: str, vendor: str) -> str:
    """Return the vendor's own model for a model named in any vendor's ids."""
    claude = GPT_PEER.get(model) or manifest.GEMINI_MODELS.get(model) or model
    if vendor == "claude":
        return claude
    if vendor == "gemini":
        own, peers = manifest.GEMINI_MODELS, manifest.GEMINI_MODEL_PEERS
    else:
        own, peers = manifest.MODEL_ORDER, manifest.CLAUDE_MODEL_PEERS
    # A model the vendor already has stays as named, such as an earlier Sol.
    return model if model in own else peers.get(claude, model)


CLAUDE_MODEL_TIERS = {model: tier.upper() for tier, model in manifest.TIER_MODELS.items()}
CLAUDE_MODEL_TIERS.update({model: "T4" for model in manifest.PREVIOUS_CLAUDE_MODELS})


def model_tier(model: str, effort: str = "", *, role: str | None = None) -> str | None:
    """Return T1..T4 for a concrete model ID on any vendor, or None if unknown."""
    if model == "gemini-4-neon":
        return "T4" if effort == "xhigh" else "T3"
    if model == "gemini-4-hydrogen":
        return "T1" if role == "project-check" else "T2"
    if model == "gemini-4-carbon":
        return "T2"
    claude = GPT_PEER.get(model, model)
    return CLAUDE_MODEL_TIERS.get(claude)


def format_model_tier(model: str, effort: str = "", *, role: str | None = None) -> str:
    """Format a concrete model ID as '<tier> <effort> (<model>)' for user-facing output."""
    tier = model_tier(model, effort, role=role)
    if not tier:
        return f"{model} {effort}".strip()
    if effort:
        return f"{tier} {effort} ({model})"
    return f"{tier} ({model})"


def ceiling_policy(ceiling: str | None) -> dict[str, Any]:
    if not ceiling:
        return {"mode": "adaptive", "maximum_model": None}
    return {"mode": "explicit_ceiling", "maximum_model": manifest._model_id(ceiling)}


def claude_upgrade(model: str, effort: str, vendor: str, policy: dict[str, Any]) -> tuple[str, str] | None:
    """Return the Claude route that replaces a matrix route, unless the ceiling is below it."""
    upgrade = CLAUDE_UPGRADES.get((GPT_PEER.get(model, model), effort)) if vendor == "claude" else None
    if upgrade is None or manifest._select_model(upgrade[0], policy)[1] is not None:
        return None
    return upgrade


def resolve(
    model: str, effort: str, rule: str, vendor: str, policy: dict[str, Any]
) -> tuple[str, str, str]:
    """Return the vendor's model, effort, and rule for a matrix route."""
    upgrade = claude_upgrade(model, effort, vendor, policy)
    if upgrade:
        return *upgrade, f"{rule}; Fable in place of Opus {effort}"
    return vendor_model(model, vendor), effort, rule


def role_instructions(role: str) -> str:
    if tomllib is None:
        raise manifest.ManifestError("reading role files needs Python 3.11 or newer")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    path = home / "agents" / f"{role}.toml"
    try:
        contract = tomllib.loads(path.read_text(encoding="utf-8"))["developer_instructions"]
    except (OSError, KeyError, ValueError) as exc:
        raise manifest.ManifestError(f"cannot read role contract {path}: {exc}") from exc
    extra = WORKER_ADAPTER if role == "implementation-worker" else ""
    return f"{contract.rstrip()}\n\n{ADAPTER}{extra}"


def build_task(
    *, job_id: str, role: str, profile: str, model: str, effort: str, prompt: str,
    workspace: str, unrestricted: bool, read_dirs: list[str] | None = None,
    persist_session: bool = False, resume_session: str | None = None,
) -> dict[str, Any]:
    if role == "implementation-worker":
        sandbox = "danger_full_access" if unrestricted else "workspace_write"
    elif unrestricted:
        raise manifest.ManifestError("--unrestricted applies only to implementation-worker")
    elif role == "finding-verifier":
        # It adds temporary tests and probes, and its workspace is a disposable copy.
        sandbox = "workspace_write"
    else:
        sandbox = "read_only"
    soft, hard, grace, attempts = budget_for(profile, model)
    workspace_value: dict[str, Any] = {"cwd": workspace}
    if read_dirs:
        workspace_value["read_dirs"] = [str(Path(item).resolve()) for item in read_dirs]
    job_block: dict[str, Any] = {"id": job_id, "prompt": prompt}
    if persist_session:
        job_block["persist_session"] = True
    if resume_session:
        job_block["resume_session"] = resume_session
    return {
        "kind": "agent-task",
        "schema_version": 2,
        "job": job_block,
        "workspace": workspace_value,
        "agent": {
            "model": model,
            "reasoning_effort": effort,
            "developer_instructions": role_instructions(role),
        },
        "permissions": {
            "sandbox_mode": sandbox,
            "approval_policy": "never",
            "network_access": sandbox == "danger_full_access",
        },
        "supervision": {
            "context": {
                "soft_limit_tokens": soft,
                "hard_limit_tokens": hard,
                "checkpoint_grace_seconds": grace,
            },
            "max_attempts": attempts,
        },
    }


def check_outcome(report: str | None) -> str | None:
    """Return the outcome a project-check report names on its `outcome:` line."""
    for line in (report or "").splitlines():
        key, separator, value = line.partition(":")
        # A model may dress the line as markdown: **Outcome:** `name`.
        if separator and key.strip(" *`\t").lower() == "outcome":
            return value.strip(" *`\t") or None
    return None


def _next_job_id(jobs: list[dict[str, Any]], role: str) -> str:
    taken = {job["id"] for job in jobs}
    number = len(jobs) + 1
    while True:
        job_id = f"{number:03d}-{SLUGS[role]}"
        if job_id not in taken:
            return job_id
        number += 1


def _runner_path(explicit: str | None) -> str:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    for candidate in (
        explicit,
        os.environ.get("CODEX_AGENT_RUNNER"),
        str(Path(sys.argv[0]).resolve().parent / "agent-runner"),
        str(home / "tools" / "agent-runner" / "bin" / "agent-runner"),
        shutil.which("agent-runner"),
    ):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise manifest.ManifestError("cannot find an executable agent-runner")


REPORT_STDOUT_LIMIT = 1200
DIFF_INLINE_LIMIT = 60_000
DIFF_EXCLUDES = (
    ":(exclude)*package-lock.json",
    ":(exclude)*pnpm-lock.yaml",
    ":(exclude)*yarn.lock",
    ":(exclude)*.snap",
    ":(exclude)*.min.js",
)
DECISION_KEYS = {
    "decision": "decision",
    "routing status": "routing_status",
    "profile": "profile",
    "approval": "approval",
    "next change class": "next_change_class",
    "verdict": "verdict",
    "outcome": "outcome",
    "escalation": "escalation",
}


def extract_decisions(report: str | None) -> dict[str, str]:
    """Extract top-level gate decision fields from a role report so main need not read 30 KB."""
    found: dict[str, str] = {}
    for line in (report or "").splitlines():
        key, sep, val = line.partition(":")
        if not sep:
            continue
        cleaned_key = key.strip(" *`#-\t").lower()
        canonical = DECISION_KEYS.get(cleaned_key)
        cleaned_val = val.strip(" *`\t")
        if canonical and cleaned_val and canonical not in found:
            found[canonical] = cleaned_val
    return found


def _resolve_attached_report(spec: str, run_manifest_path: Path | None) -> tuple[str, str]:
    candidate = Path(spec).expanduser()
    if candidate.is_file():
        if candidate.suffix in (".yaml", ".yml"):
            doc = manifest._load_yaml(candidate, "attached result")
            return candidate.name, str((doc.get("outcome") or {}).get("report") or "")
        return candidate.name, candidate.read_text(encoding="utf-8")
    if run_manifest_path is not None and run_manifest_path.is_file():
        document = manifest._load_yaml(run_manifest_path, "run manifest")
        for job in document.get("jobs") or []:
            if job.get("id") == spec:
                result_path = job.get("result_path")
                if not result_path:
                    results = sorted((Path(job["task_path"]).parent / "results").glob("*.yaml"))
                    result_path = str(results[0]) if results else None
                if result_path:
                    report_md = Path(result_path).with_suffix(".report.md")
                    if report_md.is_file():
                        return spec, report_md.read_text(encoding="utf-8")
                    doc = manifest._load_yaml(Path(result_path), "attached job result")
                    return spec, str((doc.get("outcome") or {}).get("report") or "")
    raise manifest.ManifestError(f"cannot find report to attach for {spec!r}")


def _is_test_path(rel_path: str) -> bool:
    norm = f"/{rel_path.strip('/')}"
    if re.search(r"/(?:tests?|__tests__|e2e|evals|specs?)/", norm):
        return True
    name = Path(rel_path).name
    if name.startswith("test_") and name.endswith(".py"):
        return True
    return name.endswith((
        ".spec.ts", ".spec.tsx", ".spec.js", ".spec.jsx",
        ".test.ts", ".test.tsx", ".test.js", ".test.jsx",
        "_test.py", "_test.go",
        "Test.java", "Tests.java", "IT.java",
        ".stories.ts", ".stories.tsx",
    ))


def _chunk_file_path(chunk: str) -> str:
    first = chunk.splitlines()[0] if chunk else ""
    m = re.match(r"diff --git a/(.+?) b/(.+)$", first)
    if m:
        return m.group(2).strip('"')
    for line in chunk.splitlines()[:6]:
        if line.startswith("+++ b/"):
            return line[6:].strip('"')
    return ""


def _build_diff_attachment(workspace_dir: Path, spec: str, store_dir: Path) -> tuple[str, str | None]:
    """Build a bounded git diff for `spec`, splitting Production vs Test hunks so large test
    suites do not evict production code from the inline prompt."""
    stat_cmd = ["git", "-C", str(workspace_dir), "diff", "--stat", spec]
    diff_cmd = ["git", "-C", str(workspace_dir), "diff", spec, "--", ".", *DIFF_EXCLUDES]
    stat = subprocess.run(stat_cmd, capture_output=True, text=True, errors="replace")
    if stat.returncode != 0:
        raise manifest.ManifestError(
            f"--include-diff {spec!r} failed: {(stat.stderr or stat.stdout).strip() or 'git diff failed'}"
        )
    patch = subprocess.run(diff_cmd, capture_output=True, text=True, errors="replace")
    stat_lines = [stat.stdout.rstrip()] if stat.stdout.strip() else []
    prod_chunks: list[str] = []
    test_chunks: list[str] = []
    if patch.stdout.strip():
        for raw_chunk in re.split(r"(?m)^(?=diff --git )", patch.stdout.strip()):
            chunk = raw_chunk.rstrip()
            if not chunk:
                continue
            target_Bucket = test_chunks if _is_test_path(_chunk_file_path(chunk)) else prod_chunks
            target_Bucket.append(chunk)
    if ".." not in spec:
        untracked = subprocess.run(
            ["git", "-C", str(workspace_dir), "ls-files", "-z", "--others", "--exclude-standard"],
            capture_output=True, text=True, errors="replace",
        )
        skip_suffixes = ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", ".snap", ".min.js")
        for rel in untracked.stdout.split("\0"):
            if not rel or rel.endswith(skip_suffixes):
                continue
            full = workspace_dir / rel
            if not full.is_file():
                continue
            stat_lines.append(f" {rel} (untracked new file, {full.stat().st_size} bytes)")
            no_index = subprocess.run(
                ["git", "-C", str(workspace_dir), "diff", "--no-index", "--", "/dev/null", rel],
                capture_output=True, text=True, errors="replace",
            )
            if no_index.stdout.strip():
                bucket = test_chunks if _is_test_path(rel) else prod_chunks
                bucket.append(no_index.stdout.rstrip())
    stat_text = "\n".join(stat_lines) or "(no changes)"
    prod_text = "\n\n".join(prod_chunks)
    test_text = "\n\n".join(test_chunks)
    combined_text = "\n\n".join(part for part in (prod_text, test_text) if part)
    prod_bytes = len(prod_text.encode("utf-8"))
    test_bytes = len(test_text.encode("utf-8"))
    if prod_bytes + test_bytes <= DIFF_INLINE_LIMIT:
        sections = [f"### Diff Stat (`{spec}`)\n```\n{stat_text}\n```"]
        if prod_text:
            sections.append(f"### Production Diff\n```diff\n{prod_text}\n```")
        if test_text:
            sections.append(f"### Test Diff\n```diff\n{test_text}\n```")
        if not prod_text and not test_text:
            sections.append("### Diff Patch\n```diff\n\n```")
        return "\n\n".join(sections), None
    store_dir.mkdir(parents=True, exist_ok=True)
    full_file = store_dir / "diff.patch"
    full_file.write_text(combined_text + "\n", encoding="utf-8")
    prod_file = store_dir / "prod-diff.patch"
    test_file = store_dir / "test-diff.patch"
    if prod_text:
        prod_file.write_text(prod_text + "\n", encoding="utf-8")
    if test_text:
        test_file.write_text(test_text + "\n", encoding="utf-8")
    if prod_bytes <= DIFF_INLINE_LIMIT:
        sections = [f"### Diff Stat (`{spec}`)\n```\n{stat_text}\n```"]
        if prod_text:
            sections.append(f"### Production Diff (inline, {prod_bytes:,} bytes)\n```diff\n{prod_text}\n```")
        sections.append(
            f"### Test Diff (spilled, {test_bytes:,} bytes)\n"
            f"Test diff is saved separately at `{test_file}` (full combined diff at `{full_file}`).\n"
            "Inspect targeted test hunks there instead of reading whole spec files."
        )
        return "\n\n".join(sections), str(store_dir.resolve())
    saved_lines = [f"- Production diff ({prod_bytes:,} bytes): `{prod_file}`"]
    if test_text:
        saved_lines.append(f"- Test diff ({test_bytes:,} bytes): `{test_file}`")
    saved_lines.append(f"- Combined diff ({len(combined_text.encode('utf-8')):,} bytes): `{full_file}`")
    body = (
        f"### Diff Stat (`{spec}`)\n```\n{stat_text}\n```\n\n"
        "Diff exceeds inline threshold (lockfiles/snapshots excluded) and is split into:\n"
        + "\n".join(saved_lines)
        + "\nRead `prod-diff.patch` first and inspect targeted hunks of `test-diff.patch`."
    )
    return body, str(store_dir.resolve())


def dependency_donors(repo_root: Path) -> list[Path]:
    """Return candidate checkouts (closest first, then persistent sibling worktrees) that may hold dependencies."""
    resolved = repo_root.resolve()
    candidates: list[Path] = [resolved]
    text = str(resolved)
    if "/.claude/worktrees/" in text:
        candidates.append(Path(text.split("/.claude/worktrees/", 1)[0]))
    common = subprocess.run(
        ["git", "-C", str(resolved), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, text=True,
    )
    if common.returncode == 0 and common.stdout.strip():
        git_common = Path(common.stdout.strip()).resolve()
        if git_common.name == ".git":
            candidates.append(git_common.parent)
    wt_list = subprocess.run(
        ["git", "-C", str(resolved), "worktree", "list", "--porcelain"],
        capture_output=True, text=True,
    )
    if wt_list.returncode == 0:
        for line in wt_list.stdout.splitlines():
            if not line.startswith("worktree "):
                continue
            wt_path = Path(line.split(" ", 1)[1].strip()).resolve()
            wt_str = str(wt_path)
            # Never symlink into another active ephemeral worktree that may be deleted mid-run.
            if wt_path != resolved and (
                "/.claude/worktrees/" in wt_str
                or "/agent-ephemeral-copy-" in wt_str
            ):
                continue
            candidates.append(wt_path)
    donors: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        if candidate not in seen and candidate.is_dir():
            seen.add(candidate)
            donors.append(candidate)
    return donors


def _node_modules_matches_lockfile(donor_nm: Path, target_lock: Path) -> bool | None:
    """Return True if `donor_nm/.package-lock.json` matches all non-optional package versions in
    `target_lock`, False if provably stale/mismatched, or None when lockfile metadata is absent/unreadable."""
    if not target_lock.is_file():
        return None
    nm_lock = donor_nm / ".package-lock.json"
    if not nm_lock.is_file():
        return None
    try:
        target_doc = json.loads(target_lock.read_text(encoding="utf-8"))
        installed_doc = json.loads(nm_lock.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    target_pkgs = target_doc.get("packages")
    installed_pkgs = installed_doc.get("packages")
    if not isinstance(target_pkgs, dict) or not isinstance(installed_pkgs, dict):
        return None
    for pkg_path, meta in target_pkgs.items():
        if not pkg_path.startswith("node_modules/") or not isinstance(meta, dict) or meta.get("inBundle"):
            continue
        inst_meta = installed_pkgs.get(pkg_path)
        if inst_meta is None:
            if not meta.get("optional") and not meta.get("extraneous") and not meta.get("devOptional"):
                return False
        elif isinstance(inst_meta, dict) and meta.get("version") != inst_meta.get("version"):
            return False
    return True


FRONT_DIST_EXCLUDED_CHILDREN = frozenset({"test-out", "out-tsc"})


def populate_worktree_dependencies(source_root: Path, target_root: Path, *, hardlink: bool = False) -> None:
    """Populate untracked node_modules, front/dist, and front/version.json from donor checkouts.

    `hardlink=True` uses `cp -al` (falling back to symlinks if unsupported or cross-device) so that
    `chat --ephemeral-worktree` works both on the host (Karma/Jest/tsc) and inside Docker bind mounts
    (`/workspace`) where symlinks pointing outside the worktree would dangle.

    `front/dist` is always created as a real writable directory inside `target_root` (with donor
    children populated inside, excluding ephemeral test/build scratch dirs `test-out` and `out-tsc`)
    so Karma and tsc write inside the worktree rather than into a read-only donor symlink.
    """
    donors = dependency_donors(source_root)
    subproject_nms: set[str] = set()
    for donor in donors:
        for sub_nm in donor.glob("front/projects/*/node_modules"):
            if sub_nm.is_dir():
                subproject_nms.add(str(sub_nm.relative_to(donor)))
    for nm_rel in ("node_modules", "front/node_modules", "front/dist", *sorted(subproject_nms)):
        dst_nm = target_root / nm_rel
        if dst_nm.exists() or dst_nm.is_symlink() or not dst_nm.parent.is_dir():
            continue
        target_lock = dst_nm.parent / "package-lock.json" if nm_rel.endswith("node_modules") else None
        donor_src: Path | None = None
        donor_root: Path | None = None
        unverified_fallback: tuple[Path, Path] | None = None
        for donor in donors:
            candidate = donor / nm_rel
            if not candidate.is_dir():
                continue
            resolved_cand = candidate.resolve()
            if target_lock is not None and target_lock.is_file():
                lock_ok = _node_modules_matches_lockfile(resolved_cand, target_lock)
                if lock_ok is True:
                    donor_src, donor_root = resolved_cand, donor
                    break
                if lock_ok is None and unverified_fallback is None:
                    unverified_fallback = (resolved_cand, donor)
                # lock_ok is False -> provably stale node_modules; skip so Karma/tsc don't fail on wrong versions.
                continue
            donor_src, donor_root = resolved_cand, donor
            break
        if donor_src is None and unverified_fallback is not None:
            donor_src, donor_root = unverified_fallback
        if donor_src is None or donor_root is None:
            continue
        # Host-built datasource native addons (e.g. oracledb GLIBC mismatch) break Docker stands
        # unless the donor's dependencies were installed inside the toolchain container.
        if (
            hardlink
            and nm_rel == "front/projects/datasource/node_modules"
            and not (donor_root / "front/node_modules/.uibakery-dev-docker-dependencies").is_file()
        ):
            continue
        if nm_rel == "front/dist":
            with contextlib.suppress(OSError):
                dst_nm.mkdir(parents=True, exist_ok=True)
                for child in donor_src.iterdir():
                    if child.name in FRONT_DIST_EXCLUDED_CHILDREN:
                        continue
                    child_dst = dst_nm / child.name
                    if child_dst.exists() or child_dst.is_symlink():
                        continue
                    if hardlink:
                        copied = subprocess.run(
                            ["cp", "-al", str(child), str(child_dst)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        )
                        if copied.returncode == 0 and child_dst.exists():
                            continue
                    with contextlib.suppress(OSError):
                        child_dst.symlink_to(child)
            continue
        if hardlink:
            copied = subprocess.run(
                ["cp", "-al", str(donor_src), str(dst_nm)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if copied.returncode == 0 and dst_nm.exists():
                continue
        with contextlib.suppress(OSError):
            dst_nm.symlink_to(donor_src)
    version_dst = target_root / "front" / "version.json"
    if not version_dst.exists() and version_dst.parent.is_dir():
        for donor in donors:
            version_src = donor / "front" / "version.json"
            if version_src.is_file():
                with contextlib.suppress(OSError):
                    shutil.copy2(version_src, version_dst)
                break


@contextlib.contextmanager
def _ephemeral_worktree_copy(source_workspace: Path, preserve_to: Path, ref: str | None = None):
    """Create a disposable detached git worktree with uncommitted edits and node_modules links."""
    top = subprocess.run(
        ["git", "-C", str(source_workspace), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True,
    )
    if top.returncode != 0:
        raise manifest.ManifestError(f"--ephemeral-copy requires a git worktree: {source_workspace}")
    repo_root = Path(top.stdout.strip()).resolve()
    temp_parent = Path(tempfile.mkdtemp(prefix="agent-ephemeral-copy-")).resolve()
    copy_dir = temp_parent / "repo"
    target_ref = ref or "HEAD"
    added = subprocess.run(
        ["git", "-C", str(repo_root), "worktree", "add", "--detach", str(copy_dir), target_ref],
        capture_output=True, text=True,
    )
    if added.returncode != 0:
        shutil.rmtree(temp_parent, ignore_errors=True)
        raise manifest.ManifestError(
            f"cannot create ephemeral worktree copy at {target_ref!r}: {(added.stderr or added.stdout).strip()}"
        )
    try:
        if ref is None:
            tracked_diff = subprocess.run(
                ["git", "-C", str(repo_root), "diff", "HEAD", "--binary"],
                capture_output=True,
            )
            if tracked_diff.returncode != 0:
                raise manifest.ManifestError(
                    f"cannot read working-tree diff for --ephemeral-copy: "
                    f"{tracked_diff.stderr.decode('utf-8', errors='replace').strip()}"
                )
            if tracked_diff.stdout:
                applied = subprocess.run(
                    ["git", "-C", str(copy_dir), "apply", "--binary", "--whitespace=nowarn"],
                    input=tracked_diff.stdout, capture_output=True,
                )
                if applied.returncode != 0:
                    raise manifest.ManifestError(
                        f"cannot apply uncommitted changes to --ephemeral-copy: "
                        f"{applied.stderr.decode('utf-8', errors='replace').strip()}"
                    )
            untracked = subprocess.run(
                ["git", "-C", str(repo_root), "ls-files", "-z", "--others", "--exclude-standard"],
                capture_output=True, text=True, errors="replace",
            )
            for rel in untracked.stdout.split("\0"):
                if not rel:
                    continue
                src = repo_root / rel
                dst = copy_dir / rel
                if src.is_symlink() or src.is_file():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst, follow_symlinks=False)
        populate_worktree_dependencies(repo_root, copy_dir, hardlink=False)
        yield copy_dir
    finally:
        probe_targets = (
            ("probes", preserve_to),
            (".probes", preserve_to / "dot-probes"),
            ("tmp/probes", preserve_to / "tmp-probes"),
            ("front/tmp/probes", preserve_to / "front-tmp-probes"),
        )
        for probe_dir_name, dest_dir in probe_targets:
            candidate = copy_dir / probe_dir_name
            if candidate.is_dir():
                with contextlib.suppress(Exception):
                    dest_dir.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(
                        candidate, dest_dir, symlinks=True, ignore_dangling_symlinks=True, dirs_exist_ok=True
                    )
        subprocess.run(
            ["git", "-C", str(repo_root), "worktree", "remove", "--force", str(copy_dir)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        shutil.rmtree(temp_parent, ignore_errors=True)
        subprocess.run(
            ["git", "-C", str(repo_root), "worktree", "prune"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )


def capped(model: str, ceiling: str | None) -> str:
    if not ceiling:
        return model
    return manifest._select_model(model, ceiling_policy(ceiling))[0]


def _resolve_worker_resume(
    document: dict[str, Any],
    resume_job_id: str,
    *,
    contract_revision: int,
    selected_model: str,
) -> tuple[str | None, int | None, str | None]:
    """Return `(session_id, prior_context_tokens, fallback_reason)` for `--resume-job`."""
    target = next((j for j in (document.get("jobs") or []) if j.get("id") == resume_job_id), None)
    if target is None:
        return None, None, f"prior job {resume_job_id!r} not found in run manifest"
    if target.get("role") != "implementation-worker":
        return None, None, f"prior job {resume_job_id!r} has role {target.get('role')!r}, not implementation-worker"
    if target.get("contract_revision") != contract_revision:
        return None, None, (
            f"contract revision changed ({target.get('contract_revision')} -> {contract_revision}); started fresh"
        )
    if target.get("model") != selected_model:
        return None, None, f"model changed ({target.get('model')} -> {selected_model}); started fresh"
    result_path = target.get("result_path")
    if not result_path or not Path(result_path).is_file():
        return None, None, f"prior job {resume_job_id!r} has no result file"
    prior = manifest._load_yaml(Path(result_path), "prior worker result")
    attempts = prior.get("attempts") or []
    if not attempts:
        return None, None, f"prior job {resume_job_id!r} recorded no attempts"
    last = attempts[-1]
    thread_id = last.get("thread_id")
    if not isinstance(thread_id, str) or not thread_id.strip():
        return None, None, f"prior job {resume_job_id!r} recorded no resumable session id"
    peak = last.get("context_peak_tokens")
    peak_tokens = peak if isinstance(peak, int) and not isinstance(peak, bool) else 0
    if peak_tokens >= WORKER_RESUME_MAX_CONTEXT:
        return None, peak_tokens, (
            f"prior context {peak_tokens:,} >= {WORKER_RESUME_MAX_CONTEXT:,} threshold; started fresh"
        )
    return thread_id.strip(), peak_tokens, None


def dispatch(
    *, role: str, profile: str, prompt_file: str, run_manifest: str | None = None,
    workspace: str | None = None, ceiling: str | None = None,
    contract_revision: int | None = None, approved_by_preflight: str | None = None,
    slice_kind: str | None = None, gate: str = "preflight", lookup: str | None = None,
    vendor: str = "auto", model: str | None = None, effort: str | None = None,
    reason: str | None = None, job_id: str | None = None, unrestricted: bool = False,
    runner: str | None = None, read_dirs: list[str] | None = None,
    include_diff: str | None = None, requirements_file: str | None = None,
    attach_reports: list[str] | None = None, ephemeral_copy: bool = False,
    ref: str | None = None, resume_job: str | None = None,
    print_report: bool = False, respect_reserve: bool = False,
) -> tuple[int, str]:
    base_prompt = Path(prompt_file).read_text(encoding="utf-8")
    if (model or effort) and not (model and effort and reason):
        raise manifest.ManifestError("--model and --effort need each other and a --reason")
    # A trigger file names a model the short way, such as haiku or opus.
    model = manifest._model_id(model)
    if model:
        chosen_model, chosen_effort, rule = model, effort, f"override: {reason}"
    else:
        chosen_model, chosen_effort, rule = route(
            role, profile, slice_kind=slice_kind, gate=gate, lookup=lookup
        )
    run_path = Path(os.path.abspath(run_manifest)) if run_manifest is not None else None
    home = home_vendor()
    target = target_vendor(role, gate, vendor)
    reserve_fallback: dict[str, Any] | None = None
    if (manifest.vendor_name(vendor) == "cross" or respect_reserve) and target != home:
        import usage_limits

        policy_for_reserve = (
            manifest._model_policy(manifest._load_yaml(run_path, "run manifest")["run"])
            if run_path is not None and run_path.is_file()
            else ceiling_policy(ceiling)
        )
        candidate_model = (
            capped(vendor_model(chosen_model, target), ceiling)
            if model
            else manifest._select_model(
                resolve(chosen_model, chosen_effort, rule, target, policy_for_reserve)[0],
                policy_for_reserve,
            )[0]
        )
        low = usage_limits.below_reserve(target, candidate_model)
        if low is not None:
            reserve_fallback = low
            rule = f"{rule}; stayed on {home} ({low['vendor']} at {low['left']:.0f}% < {low['reserve']}% reserve)"
            target = home
    runner_path = _runner_path(runner)

    effective_read_dirs = list(read_dirs or [])
    prompt_sections = [base_prompt.rstrip()]
    if requirements_file:
        req_path = Path(requirements_file).expanduser().resolve()
        try:
            req_text = req_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise manifest.ManifestError(f"cannot read --requirements-file {req_path}: {exc}") from exc
        if not req_text:
            raise manifest.ManifestError(f"--requirements-file {req_path} is empty")
        prompt_sections.append(f"## Source Requirements ({req_path.name})\n{req_text}")
    for spec in attach_reports or []:
        label, attached_text = _resolve_attached_report(spec, run_path)
        prompt_sections.append(f"## Attached Report ({label})\n{attached_text.strip()}")

    source_workspace: Path | None = None
    if run_path is not None:
        doc_for_ws = manifest._load_yaml(run_path, "run manifest")
        source_workspace = Path(doc_for_ws["run"]["workspace"]).resolve()
    elif workspace:
        source_workspace = Path(workspace).expanduser().resolve()

    diff_spill_root: Path | None = None
    if include_diff:
        if source_workspace is None:
            raise manifest.ManifestError("--include-diff requires a run manifest or --workspace")
        spill_base = (run_path.parent / "diffs") if run_path is not None else Path(tempfile.mkdtemp(prefix="agent-diff-"))
        if run_path is None:
            diff_spill_root = spill_base
        diff_store = spill_base / f"diff-{os.getpid()}-{abs(hash(include_diff)) & 0xFFFF:04x}"
        diff_body, extra_read_dir = _build_diff_attachment(source_workspace, include_diff, diff_store)
        prompt_sections.append(f"## Repository Diff ({include_diff})\n{diff_body}")
        if extra_read_dir and extra_read_dir not in effective_read_dirs:
            effective_read_dirs.append(extra_read_dir)

    prompt = "\n\n".join(prompt_sections) + "\n"

    def plan(policy: dict[str, Any]) -> tuple[str, str, str]:
        if model:
            return vendor_model(chosen_model, target), chosen_effort, rule
        return resolve(chosen_model, chosen_effort, rule, target, policy)

    def header(selected: str) -> str:
        return (
            f"Routing: {profile} profile, {role}, {selected} {job_effort} "
            f"({job_rule}; {target} vendor).\n\n"
        )

    if ephemeral_copy and run_manifest is not None:
        raise manifest.ManifestError("--ephemeral-copy requires --no-manifest with --workspace")
    if role == "finding-verifier" and not ephemeral_copy:
        # The job may write in its workspace, so the workspace must be a copy made for
        # it, never a run's worktree or the checkout the caller works in.
        if run_manifest is not None or not workspace:
            raise manifest.ManifestError(
                "finding-verifier works in a disposable copy: use --no-manifest with --workspace (or --ephemeral-copy)"
            )
        copy, here = Path(workspace).resolve(), Path.cwd().resolve()
        if here == copy or copy in here.parents:
            raise manifest.ManifestError(
                "finding-verifier needs a disposable copy as --workspace (or --ephemeral-copy), not the checkout you are in"
            )
    if ref and not ephemeral_copy:
        raise manifest.ManifestError("--ref on dispatch requires --ephemeral-copy")
    if ephemeral_copy and not workspace:
        raise manifest.ManifestError("--ephemeral-copy requires --workspace")

    if resume_job and (role != "implementation-worker" or run_manifest is None):
        raise manifest.ManifestError("--resume-job applies only to implementation-worker with a run manifest")

    resumed_from: dict[str, Any] | None = None
    resume_fallback_reason: str | None = None

    with contextlib.ExitStack() as stack:
        if diff_spill_root is not None:
            stack.callback(shutil.rmtree, diff_spill_root, True)
        probes_dir: Path | None = None
        if run_manifest is not None:
            if ceiling:
                raise manifest.ManifestError("--ceiling is for --no-manifest; the run has its own policy")
            if contract_revision is None:
                raise manifest.ManifestError("--contract-revision is required with a run manifest")
            assert run_path is not None
            fixed_id = job_id
            for _ in range(5):
                document = manifest._load_yaml(run_path, "run manifest")
                job_id = fixed_id or _next_job_id(document.get("jobs") or [], role)
                policy = manifest._model_policy(document["run"])
                requested, job_effort, job_rule = plan(policy)
                selected = manifest._select_model(requested, policy)[0]
                resume_session: str | None = None
                resumed_from = None
                resume_fallback_reason = None
                if resume_job:
                    resume_session, prior_ctx, resume_fallback_reason = _resolve_worker_resume(
                        document, resume_job, contract_revision=contract_revision, selected_model=selected
                    )
                    if resume_session:
                        resumed_from = {
                            "job": resume_job,
                            "session_id": resume_session,
                            "prior_context_tokens": prior_ctx,
                        }
                with tempfile.TemporaryDirectory() as draft_dir:
                    draft = Path(draft_dir) / "task.yaml"
                    task = build_task(
                        job_id=job_id, role=role, profile=profile, model=requested,
                        effort=job_effort, prompt=header(selected) + prompt,
                        workspace=document["run"]["workspace"], unrestricted=unrestricted,
                        read_dirs=effective_read_dirs or None,
                        persist_session=(role == "implementation-worker"),
                        resume_session=resume_session,
                    )
                    draft.write_text(yaml.safe_dump(task, sort_keys=False, allow_unicode=True), "utf-8")
                    try:
                        task_path = manifest.new_job_manifest(
                            str(run_path), str(draft), role, contract_revision, approved_by_preflight
                        )
                        break
                    except manifest.ManifestError as exc:
                        # A parallel dispatch took this sequence number.
                        if fixed_id or "duplicate job id" not in str(exc):
                            raise
            else:
                raise manifest.ManifestError("could not allocate a job id")
        else:
            if not workspace:
                raise manifest.ManifestError("--workspace is required without a run manifest")
            job_id = job_id or SLUGS[role]
            requested, job_effort, job_rule = plan(ceiling_policy(ceiling))
            selected = capped(requested, ceiling)
            job_dir = Path(tempfile.mkdtemp(prefix="agent-job-")) / job_id
            job_dir.mkdir(mode=0o700)
            target_ws = Path(workspace).resolve()
            if ephemeral_copy:
                probes_dir = job_dir / "probes"
                target_ws = stack.enter_context(_ephemeral_worktree_copy(target_ws, probes_dir, ref=ref))
            task = build_task(
                job_id=job_id, role=role, profile=profile, model=selected,
                effort=job_effort, prompt=header(selected) + prompt,
                workspace=str(target_ws), unrestricted=unrestricted,
                read_dirs=effective_read_dirs or None,
                persist_session=(role == "implementation-worker"),
            )
            task_path = job_dir / "task.yaml"
            task_path.write_text(yaml.safe_dump(task, sort_keys=False, allow_unicode=True), "utf-8")

        process = subprocess.run([runner_path, str(task_path)], stdout=subprocess.PIPE, text=True)

    summary: dict[str, Any] = {
        "job": job_id, "role": role, "route": job_rule, "vendor": target,
        "requested_model": requested, "effort": job_effort, "task": str(task_path),
        "runner_exit": process.returncode,
        **({"resumed_from": resumed_from} if resumed_from else {}),
        **({"resume_fallback_reason": resume_fallback_reason} if resume_fallback_reason else {}),
        **({"cross_reserve_fallback": reserve_fallback} if reserve_fallback else {}),
        **({"probes_dir": str(probes_dir)} if probes_dir and probes_dir.is_dir() else {}),
    }
    code = process.returncode
    if run_manifest is not None and run_path is not None:
        try:
            manifest.reconcile_manifest(str(run_path))
        except manifest.ManifestError as exc:
            summary["reconcile_error"] = str(exc)
            code = code or 3
    lines = process.stdout.strip().splitlines()
    if process.returncode == 0 and lines:
        result_path = Path(lines[-1])
        result = manifest._load_yaml(result_path, "result")
        try:
            manifest._validate_result(
                result, result_path, Path(task_path),
                manifest.hashlib.sha256(Path(task_path).read_bytes()).hexdigest(), job_id,
            )
        except manifest.ManifestError as exc:
            summary["result_error"] = str(exc)
            code = code or 3
        outcome = result.get("outcome") or {}
        raw_report = outcome.get("report")
        report_path: Path | None = None
        if isinstance(raw_report, str):
            report_path = result_path.with_suffix(".report.md")
            with contextlib.suppress(OSError):
                report_path.write_text(raw_report if raw_report.endswith("\n") else f"{raw_report}\n", encoding="utf-8")
        decisions = extract_decisions(raw_report if isinstance(raw_report, str) else None)
        shown_report = raw_report
        truncated = False
        if not print_report and isinstance(raw_report, str) and len(raw_report) > REPORT_STDOUT_LIMIT:
            shown_report = (
                raw_report[:REPORT_STDOUT_LIMIT].rstrip()
                + f"\n\n... [truncated {len(raw_report) - REPORT_STDOUT_LIMIT} chars; "
                f"full report at {report_path}; forward with --attach-report {job_id}]"
            )
            truncated = True
        last_attempt = (result.get("attempts") or [{}])[-1]
        session_id = last_attempt.get("thread_id") if isinstance(last_attempt, dict) else None
        context_peak = last_attempt.get("context_peak_tokens") if isinstance(last_attempt, dict) else None
        usage_data = result.get("usage")
        cost_usd = result.get("cost_usd")
        summary.update(
            model=(result.get("effective_configuration") or {}).get("agent", {}).get("model"),
            execution_status=result["execution"]["status"],
            outcome_status=outcome.get("status"),
            summary=outcome.get("summary"),
            result=str(result_path),
            **({"usage": usage_data} if isinstance(usage_data, dict) else {}),
            **({"cost_usd": cost_usd} if isinstance(cost_usd, (int, float)) else {}),
            **({"session_id": session_id} if session_id else {}),
            **({"context_peak_tokens": context_peak} if isinstance(context_peak, int) and context_peak > 0 else {}),
            **({"report_path": str(report_path)} if report_path else {}),
            **({"decisions": decisions} if decisions else {}),
            events=str(result_path.with_suffix(".events.jsonl")),
            error=result.get("error"),
            report=shown_report,
            **({"report_truncated": True} if truncated else {}),
        )
        if role == "project-check":
            # The watching script branches on this, so it does not parse the report.
            summary["check_outcome"] = check_outcome(raw_report if isinstance(raw_report, str) else None)
    error = summary.get("error") or {}
    limited = bool(FABLE_LIMIT.search(str(error.get("message") or "")))
    if (error.get("type") == "refusal" or limited) and not model and str(summary.get("model")).startswith("claude-fable-"):
        why, key = ("Fable's usage limit", "fable_limit") if limited else ("a safety refusal", "refused")
        with tempfile.TemporaryDirectory() as retry_dir:
            retry_prompt = Path(retry_dir) / "packet.md"
            retry_prompt.write_text(RETRY.format(why=why) + base_prompt, encoding="utf-8")
            code, output = dispatch(
                role=role, profile=profile, prompt_file=str(retry_prompt),
                run_manifest=run_manifest, workspace=workspace, ceiling=ceiling,
                contract_revision=contract_revision, approved_by_preflight=approved_by_preflight,
                slice_kind=slice_kind, gate=gate, lookup=lookup, vendor=vendor,
                model=REFUSAL_ROUTE[0], effort=REFUSAL_ROUTE[1],
                reason=f"{job_id} on {requested} stopped on {why}", unrestricted=unrestricted,
                runner=runner, read_dirs=read_dirs, include_diff=include_diff,
                requirements_file=requirements_file, attach_reports=attach_reports,
                ephemeral_copy=ephemeral_copy, print_report=print_report,
            )
        retry = yaml.safe_load(output)
        retry[key] = {"job": job_id, "model": requested, "error": error["message"]}
        return code, yaml.safe_dump(retry, sort_keys=False, allow_unicode=True)
    return code, yaml.safe_dump(summary, sort_keys=False, allow_unicode=True)


def _claude_main_usage(session_id: str) -> dict[str, int] | None:
    transcript = manifest._claude_transcript(session_id)
    if transcript is None:
        return None
    last: dict[str, tuple[dict[str, Any], Any]] = {}
    for entry in manifest._claude_entries(transcript):
        message = entry.get("message") or {}
        if entry.get("type") == "assistant" and message.get("usage"):
            last[message.get("id") or entry.get("uuid")] = (message["usage"], message.get("stop_reason"))
    usage = dict.fromkeys(("uncached", "cached", "write", "output", "reasoning"), 0)
    usage["missing"] = 0
    usage["requests"] = len(last)
    for value, stop_reason in last.values():
        usage["uncached"] += value.get("input_tokens", 0)
        usage["cached"] += value.get("cache_read_input_tokens", 0)
        usage["write"] += value.get("cache_creation_input_tokens", 0)
        if stop_reason is None:
            usage["missing"] += 1
            continue
        usage["output"] += value.get("output_tokens", 0)
        usage["reasoning"] += (value.get("output_tokens_details") or {}).get("thinking_tokens", 0)
    return usage


def _codex_main_usage(thread_id: str) -> dict[str, int] | None:
    try:
        paths = manifest._rollout_paths(thread_id)
    except manifest.ManifestError:
        return None
    latest: tuple[str, dict[str, Any]] | None = None
    for path in paths:
        for item in manifest._rollout_items(path):
            payload = item.get("payload") or {}
            total = (payload.get("info") or {}).get("total_token_usage")
            if payload.get("type") == "token_count" and total:
                stamp = item.get("timestamp") or ""
                if latest is None or stamp >= latest[0]:
                    latest = (stamp, total)
    if latest is None:
        return None
    total = latest[1]
    return {
        "uncached": total.get("input_tokens", 0) - total.get("cached_input_tokens", 0),
        "cached": total.get("cached_input_tokens", 0),
        "write": total.get("cache_write_input_tokens", 0),
        "output": total.get("output_tokens", 0),
        "reasoning": total.get("reasoning_output_tokens", 0),
        "missing": 0, "requests": 0,
    }


def _antigravity_main_usage(conversation_id: str) -> dict[str, int] | None:
    transcript = manifest._antigravity_transcript(conversation_id)
    if transcript is None:
        return None
    usage = dict.fromkeys(("uncached", "cached", "write", "output", "reasoning"), 0)
    requests = 0
    for entry in manifest._antigravity_entries(transcript):
        if entry.get("type") != "PLANNER_RESPONSE":
            continue
        requests += 1
        inp = entry.get("input_tokens")
        cached = entry.get("cache_read_tokens")
        out = entry.get("output_tokens")
        usage["uncached"] += inp if isinstance(inp, int) else 0
        usage["cached"] += cached if isinstance(cached, int) else 0
        usage["output"] += out if isinstance(out, int) else 0
    if not requests:
        return None
    usage["missing"] = 0
    usage["requests"] = requests
    return usage


def usage_table(run_manifest: str) -> str:
    path = Path(os.path.abspath(run_manifest))
    manifest.reconcile_manifest(str(path))
    document = manifest._load_yaml(path, "run manifest")
    rows = [
        "| Job | Model / effort | Status | Attempts | Uncached in | Cached in | Cache write | Out (reasoning) |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    totals = dict.fromkeys(("uncached", "cached", "write", "output", "reasoning"), 0)
    missing = 0
    attempt_total = 0
    for job in document.get("jobs") or []:
        usage = job.get("usage")
        attempts = "n/a"
        if job.get("result_path"):
            with_attempts = manifest._load_yaml(Path(job["result_path"]), "result")
            attempts = str(len(with_attempts.get("attempts") or []))
            attempt_total += int(attempts)
        role = job.get("role")
        effort = job["reasoning_effort"]
        label = format_model_tier(job["model"], effort, role=role)
        if job.get("limited_by"):
            requested = job.get("requested_model") or ""
            req_tier = model_tier(requested, effort, role=role)
            req_label = f"{req_tier} ({requested})" if req_tier else requested
            label += f", capped from {req_label}"
        if not usage or not usage.get("input_tokens"):
            missing += 1
            rows.append(f"| {job['id']} | {label} | {job['status']} | {attempts} | n/a | n/a | n/a | n/a |")
            continue
        cached = usage.get("cached_input_tokens", 0)
        write = usage.get("cache_write_input_tokens", 0)
        values = {
            "uncached": usage.get("input_tokens", 0) - cached - write, "cached": cached,
            "write": write, "output": usage.get("output_tokens", 0),
            "reasoning": usage.get("reasoning_output_tokens", 0),
        }
        for key, value in values.items():
            totals[key] += value
        rows.append(
            f"| {job['id']} | {label} | {job['status']} | {attempts} | {values['uncached']:,} | "
            f"{values['cached']:,} | {values['write']:,} | {values['output']:,} ({values['reasoning']:,}) |"
        )
    jobs = len(document.get("jobs") or [])
    partial = f", partial: {missing} of {jobs} jobs without usage" if missing else ""
    rows.append(
        f"| Total: {jobs} jobs{partial} | | | {attempt_total} | {totals['uncached']:,} | {totals['cached']:,} | "
        f"{totals['write']:,} | {totals['output']:,} ({totals['reasoning']:,}) |"
    )
    main = None
    policy_source = (document.get("run") or {}).get("model_policy_source") or {}
    recorded_tid = str(policy_source.get("thread_id") or "").strip()
    recorded_model = str(policy_source.get("main_model") or "").lower()
    if recorded_tid:
        if recorded_model.startswith("gemini-"):
            main = _antigravity_main_usage(recorded_tid)
        elif recorded_model.startswith("claude-"):
            main = _claude_main_usage(recorded_tid)
        elif recorded_model.startswith("gpt-"):
            main = _codex_main_usage(recorded_tid)
        if main is None:
            main = (
                _antigravity_main_usage(recorded_tid)
                or _claude_main_usage(recorded_tid)
                or _codex_main_usage(recorded_tid)
            )
    if main is None:
        if os.environ.get("CODEX_THREAD_ID"):
            main = _codex_main_usage(os.environ["CODEX_THREAD_ID"])
        elif os.environ.get("CLAUDE_CODE_SESSION_ID"):
            main = _claude_main_usage(os.environ["CLAUDE_CODE_SESSION_ID"])
        elif os.environ.get("ANTIGRAVITY_CONVERSATION_ID"):
            main = _antigravity_main_usage(os.environ["ANTIGRAVITY_CONVERSATION_ID"])
    if main is None:
        rows.append("| main | | | | n/a | n/a | n/a | n/a |")
    else:
        out = f"{main['output']:,} ({main['reasoning']:,})"
        if main["missing"] and main["missing"] == main["requests"]:
            out = "n/a"
        elif main["missing"]:
            out = f">= {out}, {main['missing']} of {main['requests']} requests unknown"
        rows.append(
            f"| main | | | | {main['uncached']:,} | {main['cached']:,} | {main['write']:,} | {out} |"
        )
    return "\n".join(rows)
