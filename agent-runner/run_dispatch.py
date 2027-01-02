"""Route, build, register, run, and reconcile one develop-task job, and report usage."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

import yaml

import agent_models
import agent_vendors
import closed_folders
import compaction
import installed
import review_access
import run_manifest as manifest

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None

PROFILES = ("fast", "standard", "deep", "critical", "exceptional")
ROLES = ("implementation-worker", "finding-verifier", "reviewer", "reader", "project-check")
# These write temporary tests and probes, so they work in a disposable copy.
COPY_ROLES = ("finding-verifier", "reviewer")
SLUGS = {
    "implementation-worker": "implementation",
    "finding-verifier": "verifier",
    "reviewer": "reviewer",
    "reader": "reader",
    "project-check": "check",
}
# The default matrix in Claude names; a job on another vendor takes that vendor's peer.
HAIKU, SONNET, OPUS, FABLE = agent_models.TIER_MODELS.values()
REVIEW = {
    "fast": (OPUS, "low"),
    "standard": (OPUS, "medium"),
    "deep": (OPUS, "high"),
    "critical": (OPUS, "xhigh"),
    "exceptional": (FABLE, "high"),
}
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
def budget_for(profile: str, model: str, role: str | None = None) -> tuple[int, int, int, int]:
    vendor = agent_vendors.get(agent_models.vendor_of(model))
    tables = {"reader": ("READER_BUDGETS",), "finding-verifier": ("READER_BUDGETS",), "reviewer": ("REVIEWER_BUDGETS", "READER_BUDGETS"), "implementation-worker": ("REVIEWER_BUDGETS",)}.get(role or "", ())
    return next((getattr(vendor, name) for name in tables if hasattr(vendor, name)), vendor.BUDGETS)[profile]


REPORT_ANSWER = """\
The runner requires one universal structured output object. Perform the role
contract exactly, but place its complete required role response inside the
universal `report` string. Use `summary` for a short semantic summary and the
remaining universal fields for evidence, validation, warnings, and questions.
"""
RESULT_ANSWER = """\
The runner requires one universal structured output object. Perform the role
contract exactly, but place its required role response inside the universal
`result` field, in the shape of that field's schema, and write it once: keep
`report` to a few lines that do not repeat `result`. Use `summary` for a short
semantic summary and the remaining universal fields for evidence, validation,
warnings, and questions.
"""
ADAPTER = """\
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


def route(role: str, profile: str, *, slice_kind: str | None = None) -> tuple[str, str, str]:
    """Return the Claude-named model, effort, and the rule that chose them."""
    if role not in ROLES:
        raise agent_models.RunnerError(f"unsupported role: {role!r}")
    if profile not in PROFILES:
        raise agent_models.RunnerError(f"unsupported profile: {profile!r}")
    if slice_kind is not None:
        if slice_kind not in SLICES:
            raise agent_models.RunnerError(f"unsupported slice: {slice_kind!r}")
        if role != "implementation-worker":
            raise agent_models.RunnerError(f"--slice {slice_kind} does not apply to {role}")
        model, effort, profiles = SLICES[slice_kind]
        if profile not in profiles:
            raise agent_models.RunnerError(
                f"--slice {slice_kind} applies only to profiles: {', '.join(profiles)}"
            )
        return model, effort, f"{slice_kind} slice in a {profile} task"
    if role == "project-check":
        # It only picks one outcome for a trigger, so the profile does not raise its
        # model; a trigger that wants another one passes --model.
        return HAIKU, "low", "trigger check"
    if role == "finding-verifier":
        # It decides whether a reported defect is real, so it takes the review tier.
        return (*REVIEW[profile], f"{profile} finding verification")
    if role == "implementation-worker":
        return (*WRITER[profile], f"{profile} writer")
    return (*REVIEW[profile], f"{profile} reader")


def target_vendor(role: str, vendor: str) -> str:
    """Run every job on the host vendor unless the user named a vendor or cross review."""
    home = agent_vendors.home_vendor()
    vendor = agent_vendors.vendor_name(vendor)
    if vendor == "home":
        return home
    if vendor in agent_vendors.NAMES:
        return vendor
    if vendor == "cross" and role in ("reader", *COPY_ROLES):
        return agent_vendors.cross_vendor(home)
    return home


def claude_upgrade(model: str, effort: str, vendor: str, policy: dict[str, Any]) -> tuple[str, str] | None:
    """Return the Claude route that replaces a matrix route, unless the ceiling is below it."""
    upgrade = agent_vendors.get(vendor).UPGRADES.get((model, effort))
    if upgrade is None or agent_models.cap(upgrade[0], policy)[1] is not None:
        return None
    return upgrade


def resolve(
    model: str, effort: str, rule: str, vendor: str, policy: dict[str, Any]
) -> tuple[str, str, str]:
    """Return the vendor's model, effort, and rule for a matrix route."""
    upgrade = claude_upgrade(model, effort, vendor, policy)
    if upgrade:
        return *upgrade, f"{rule}; Fable in place of Opus {effort}"
    return *agent_models.peer_route(model, effort, vendor), rule


def role_instructions(role: str, structured: bool = False) -> str:
    if tomllib is None:
        raise agent_models.RunnerError("reading role files needs Python 3.11 or newer")
    home = installed.version() or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    path = home / "agents" / f"{role}.toml"
    try:
        contract = tomllib.loads(path.read_text(encoding="utf-8"))["developer_instructions"]
    except (OSError, KeyError, ValueError) as exc:
        raise agent_models.RunnerError(f"cannot read role contract {path}: {exc}") from exc
    extra = WORKER_ADAPTER if role == "implementation-worker" else ""
    answer = RESULT_ANSWER if structured else REPORT_ANSWER
    return f"{contract.rstrip()}\n\n{answer}{ADAPTER}{extra}"


def build_task(
    *, job_id: str, role: str, profile: str, model: str, effort: str, prompt: str,
    workspace: str, unrestricted: bool, read_dirs: list[str] | None = None,
    persist_session: bool = False, resume_session: str | None = None,
    prior_session_usage: dict[str, int] | None = None, session_task: str = "",
    output_schema: dict[str, Any] | None = None, tracker: bool = True, claims_dir: str | None = None,
    read_hosts: list[str] | None = None, closed: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    if role == "implementation-worker":
        sandbox = "danger_full_access" if unrestricted else "workspace_write"
    elif unrestricted:
        raise agent_models.RunnerError("--unrestricted applies only to implementation-worker")
    elif role in ("reviewer", "finding-verifier"):
        sandbox = review_access.SANDBOX_MODE
    else:
        sandbox = "read_only"
    soft, hard, grace, attempts = budget_for(profile, model, role)
    workspace_value: dict[str, Any] = {"cwd": workspace, **(closed or {})}
    if read_dirs:
        workspace_value["read_dirs"] = [str(Path(item).resolve()) for item in read_dirs]
    job_block: dict[str, Any] = {"id": job_id, "prompt": prompt}
    if persist_session:
        job_block["persist_session"] = True
    if resume_session:
        job_block["resume_session"] = resume_session
    if prior_session_usage:
        job_block["prior_session_usage"] = prior_session_usage
    if session_task:
        job_block["session_task"] = session_task
    if output_schema is not None:
        job_block["output_schema"] = output_schema
    if claims_dir:
        job_block["claims_dir"] = str(Path(claims_dir).resolve())
    return {
        "kind": "agent-task",
        "schema_version": 2,
        "job": job_block,
        "workspace": workspace_value,
        "agent": {
            "model": model,
            "reasoning_effort": effort,
            "developer_instructions": role_instructions(role, output_schema is not None),
        },
        "permissions": {
            "sandbox_mode": sandbox,
            "approval_policy": "never",
            "network_access": sandbox == "danger_full_access",
            "tracker_access": "read_only" if role in ("reader", "reviewer", "finding-verifier") and tracker else "none",
            **review_access.permissions(read_hosts, role),
        },
        "supervision": {
            "context": {"soft_limit_tokens": soft, "hard_limit_tokens": hard, "checkpoint_grace_seconds": grace},
            "max_attempts": attempts,
            **compaction.block(role, agent_vendors.get(agent_models.vendor_of(model))),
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


_ACTIVE_LOCK = threading.RLock()
_ACTIVE_CHILDREN: set[subprocess.Popen[str]] = set()
_STOPPING = threading.Event()


def is_stopping() -> bool:
    return _STOPPING.is_set()


def terminate_active() -> None:
    _STOPPING.set()
    with _ACTIVE_LOCK:
        children = list(_ACTIVE_CHILDREN)
    for child in children:
        if child.poll() is None:
            with contextlib.suppress(OSError):
                child.terminate()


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
    raise agent_models.RunnerError("cannot find an executable agent-runner")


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
    raise agent_models.RunnerError(f"cannot find report to attach for {spec!r}")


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
        raise agent_models.RunnerError(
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


def populate_worktree_dependencies(source_root: Path, target_root: Path, *, hardlink: bool = False, own_packages: bool = False) -> None:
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
            root = donor_src.parents[len(Path(nm_rel).parts) - 1]
            if not (own_packages and closed_folders.link_entries(donor_src, dst_nm, root)):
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
def _worktree_lock(repo_root: Path):
    common = subprocess.run(["git", "-C", str(repo_root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                            capture_output=True, text=True)
    lock_path = (Path(common.stdout.strip()).resolve() if common.returncode == 0 and common.stdout.strip()
                 else repo_root / ".git") / "agent-ephemeral-worktree.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def _ephemeral_worktree_copy(source_workspace: Path, preserve_to: Path, ref: str | None = None, own_packages: bool = False):
    """Create a disposable detached git worktree with uncommitted edits and node_modules links."""
    top = subprocess.run(
        ["git", "-C", str(source_workspace), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True,
    )
    if top.returncode != 0:
        raise agent_models.RunnerError(f"--ephemeral-copy requires a git worktree: {source_workspace}")
    repo_root = Path(top.stdout.strip()).resolve()
    temp_parent = Path(tempfile.mkdtemp(prefix="agent-ephemeral-copy-")).resolve()
    copy_dir = temp_parent / f"repo-{os.getpid()}-{threading.get_ident()}-{secrets.token_hex(3)}"
    target_ref = ref or "HEAD"
    with _worktree_lock(repo_root):
        added = subprocess.run(
            ["git", "-C", str(repo_root), "worktree", "add", "--detach", str(copy_dir), target_ref],
            capture_output=True, text=True,
        )
    if added.returncode != 0:
        shutil.rmtree(temp_parent, ignore_errors=True)
        raise agent_models.RunnerError(
            f"cannot create ephemeral worktree copy at {target_ref!r}: {(added.stderr or added.stdout).strip()}"
        )
    try:
        if ref is None:
            tracked_diff = subprocess.run(
                ["git", "-C", str(repo_root), "diff", "HEAD", "--binary"],
                capture_output=True,
            )
            if tracked_diff.returncode != 0:
                raise agent_models.RunnerError(
                    f"cannot read working-tree diff for --ephemeral-copy: "
                    f"{tracked_diff.stderr.decode('utf-8', errors='replace').strip()}"
                )
            if tracked_diff.stdout:
                applied = subprocess.run(
                    ["git", "-C", str(copy_dir), "apply", "--binary", "--whitespace=nowarn"],
                    input=tracked_diff.stdout, capture_output=True,
                )
                if applied.returncode != 0:
                    raise agent_models.RunnerError(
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
        populate_worktree_dependencies(repo_root, copy_dir, own_packages=own_packages)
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
        with _worktree_lock(repo_root):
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
    return agent_models.cap(model, agent_models.ceiling_policy(ceiling))[0]


def _prior_session_state(document: dict[str, Any], session_id: str) -> tuple[int, dict[str, int] | None]:
    peak_tokens, best = 0, {}
    for entry in document.get("jobs") or []:
        result_path = entry.get("result_path")
        if not result_path or not Path(result_path).is_file():
            continue
        with contextlib.suppress(agent_models.RunnerError, OSError):
            for attempt in (manifest._load_yaml(Path(result_path), "prior worker result").get("attempts") or []):
                if not isinstance(attempt, dict) or str(attempt.get("thread_id") or "").strip() != session_id:
                    continue
                peak = attempt.get("context_peak_tokens")
                if isinstance(peak, int) and not isinstance(peak, bool):
                    peak_tokens = max(peak_tokens, peak)
                raw = (attempt.get("token_usage") or {}).get("last")
                for key, value in (raw.items() if isinstance(raw, dict) else ()):
                    if isinstance(key, str) and isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                        best[key] = max(best.get(key, 0), value)
    return peak_tokens, (best if any(best.values()) else None)


def _resolve_worker_resume(
    document: dict[str, Any],
    resume_job_id: str,
    *,
    contract_revision: int,
    selected_model: str,
    profile: str,
) -> tuple[str | None, int | None, str | None, dict[str, int] | None]:
    """Return `(session_id, prior_context_tokens, fallback_reason, prior_session_usage)` for `--resume-job`.
    A session that already reached the soft limit of the new job's budget starts fresh."""
    target = next((j for j in (document.get("jobs") or []) if j.get("id") == resume_job_id), None)
    if target is None:
        return None, None, f"prior job {resume_job_id!r} not found in run manifest", None
    if target.get("role") != "implementation-worker":
        return None, None, f"prior job {resume_job_id!r} has role {target.get('role')!r}, not implementation-worker", None
    if target.get("contract_revision") != contract_revision:
        return None, None, (
            f"contract revision changed ({target.get('contract_revision')} -> {contract_revision}); started fresh"
        ), None
    if target.get("model") != selected_model:
        return None, None, f"model changed ({target.get('model')} -> {selected_model}); started fresh", None
    result_path = target.get("result_path")
    if not result_path or not Path(result_path).is_file():
        return None, None, f"prior job {resume_job_id!r} has no result file", None
    prior = manifest._load_yaml(Path(result_path), "prior worker result")
    attempts = prior.get("attempts") or []
    if not attempts:
        return None, None, f"prior job {resume_job_id!r} recorded no attempts", None
    last = attempts[-1]
    thread_id = last.get("thread_id")
    if not isinstance(thread_id, str) or not thread_id.strip():
        return None, None, f"prior job {resume_job_id!r} recorded no resumable session id", None
    session_id = thread_id.strip()
    peak_tokens, prior_usage = _prior_session_state(document, session_id)
    threshold = budget_for(profile, selected_model, "implementation-worker")[0]
    if peak_tokens >= threshold:
        return None, peak_tokens, f"prior context {peak_tokens:,} >= {threshold:,} threshold; started fresh", None
    return session_id, peak_tokens, None, prior_usage


def dispatch(
    *, role: str, profile: str, prompt_file: str, run_manifest: str | None = None,
    workspace: str | None = None, ceiling: str | None = None,
    contract_revision: int | None = None, approved_by_preflight: str | None = None,
    slice_kind: str | None = None, vendor: str = "auto", model: str | None = None, effort: str | None = None,
    reason: str | None = None, job_id: str | None = None, unrestricted: bool = False,
    runner: str | None = None, read_dirs: list[str] | None = None,
    include_diff: str | None = None, requirements_file: str | None = None,
    attach_reports: list[str] | None = None, ephemeral_copy: bool = False,
    ref: str | None = None, resume_job: str | None = None, session_task: str = "",
    print_report: bool = False, respect_reserve: bool = False,
    output_schema: dict[str, Any] | None = None, tracker: bool = True, claims_dir: str | None = None,
    read_hosts: list[str] | None = None, closed: dict[str, list[str]] | None = None, job_root: str | None = None,
) -> tuple[int, str]:
    if _STOPPING.is_set():
        raise agent_models.RunnerError("stopped by signal")
    base_prompt = Path(prompt_file).read_text(encoding="utf-8")
    if (model or effort) and not (model and effort and reason):
        raise agent_models.RunnerError("--model and --effort need each other and a --reason")
    # A trigger file names a model the short way, such as haiku or opus.
    model = agent_models.model_id(model)
    if model:
        chosen_model, chosen_effort, rule = model, effort, f"override: {reason}"
    else:
        chosen_model, chosen_effort, rule = route(role, profile, slice_kind=slice_kind)
    run_path = Path(os.path.abspath(run_manifest)) if run_manifest is not None else None
    home = agent_vendors.home_vendor()
    target = target_vendor(role, vendor)
    reserve_fallback: dict[str, Any] | None = None
    if (agent_vendors.vendor_name(vendor) == "cross" or respect_reserve) and target != home:
        import usage_limits

        policy_for_reserve = (
            manifest._model_policy(manifest._load_yaml(run_path, "run manifest")["run"])
            if run_path is not None and run_path.is_file()
            else agent_models.ceiling_policy(ceiling)
        )
        candidate_model = (
            capped(agent_models.peer(chosen_model, target), ceiling)
            if model
            else agent_models.cap(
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
            raise agent_models.RunnerError(f"cannot read --requirements-file {req_path}: {exc}") from exc
        if not req_text:
            raise agent_models.RunnerError(f"--requirements-file {req_path} is empty")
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
            raise agent_models.RunnerError("--include-diff requires a run manifest or --workspace")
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
            return *agent_models.peer_route(chosen_model, chosen_effort, target), rule
        return resolve(chosen_model, chosen_effort, rule, target, policy)

    def header(selected: str) -> str:
        return (
            f"Routing: {profile} profile, {role}, {selected} {job_effort} "
            f"({job_rule}; {target} vendor).\n\n"
        )

    if ephemeral_copy and run_manifest is not None:
        raise agent_models.RunnerError("--ephemeral-copy requires --no-manifest with --workspace")
    if role in COPY_ROLES and not ephemeral_copy:
        # The job may write in its workspace, so the workspace must be a copy made for
        # it, never a run's worktree or the checkout the caller works in.
        if run_manifest is not None or not workspace:
            raise agent_models.RunnerError(
                f"{role} works in a disposable copy: use --no-manifest with --workspace (or --ephemeral-copy)"
            )
        copy, here = Path(workspace).resolve(), Path.cwd().resolve()
        if here == copy or copy in here.parents:
            raise agent_models.RunnerError(
                f"{role} needs a disposable copy as --workspace (or --ephemeral-copy), not the checkout you are in"
            )
    if ref and not ephemeral_copy:
        raise agent_models.RunnerError("--ref on dispatch requires --ephemeral-copy")
    if ephemeral_copy and not workspace:
        raise agent_models.RunnerError("--ephemeral-copy requires --workspace")

    if resume_job and (role != "implementation-worker" or run_manifest is None):
        raise agent_models.RunnerError("--resume-job applies only to implementation-worker with a run manifest")

    resumed_from: dict[str, Any] | None = None
    resume_fallback_reason: str | None = None

    with contextlib.ExitStack() as stack:
        if diff_spill_root is not None:
            stack.callback(shutil.rmtree, diff_spill_root, True)
        probes_dir: Path | None = None
        if run_manifest is not None:
            if ceiling:
                raise agent_models.RunnerError("--ceiling is for --no-manifest; the run has its own policy")
            if contract_revision is None:
                raise agent_models.RunnerError("--contract-revision is required with a run manifest")
            assert run_path is not None
            fixed_id = job_id
            for _ in range(5):
                document = manifest._load_yaml(run_path, "run manifest")
                job_id = fixed_id or _next_job_id(document.get("jobs") or [], role)
                policy = manifest._model_policy(document["run"])
                requested, job_effort, job_rule = plan(policy)
                selected = agent_models.cap(requested, policy)[0]
                job_effort = agent_models.cap_effort(selected, job_effort, policy)
                resume_session: str | None = None
                prior_session_usage: dict[str, int] | None = None
                resumed_from = None
                resume_fallback_reason = None
                if resume_job:
                    resume_session, prior_ctx, resume_fallback_reason, prior_session_usage = _resolve_worker_resume(
                        document, resume_job, contract_revision=contract_revision, selected_model=selected,
                        profile=profile,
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
                        resume_session=resume_session, prior_session_usage=prior_session_usage, session_task=session_task,
                        output_schema=output_schema, tracker=tracker, claims_dir=claims_dir,
                    )
                    draft.write_text(yaml.safe_dump(task, sort_keys=False, allow_unicode=True), "utf-8")
                    try:
                        task_path = manifest.new_job_manifest(
                            str(run_path), str(draft), role, contract_revision, approved_by_preflight
                        )
                        break
                    except agent_models.RunnerError as exc:
                        # A parallel dispatch took this sequence number.
                        if fixed_id or "duplicate job id" not in str(exc):
                            raise
            else:
                raise agent_models.RunnerError("could not allocate a job id")
        else:
            if not workspace:
                raise agent_models.RunnerError("--workspace is required without a run manifest")
            job_id = job_id or SLUGS[role]
            requested, job_effort, job_rule = plan(agent_models.ceiling_policy(ceiling))
            selected = capped(requested, ceiling)
            job_effort = agent_models.cap_effort(selected, job_effort, agent_models.ceiling_policy(ceiling))
            job_dir = Path(tempfile.mkdtemp(prefix="agent-job-", dir=job_root)) / job_id
            job_dir.mkdir(mode=0o700)
            target_ws = Path(workspace).resolve()
            if ephemeral_copy:
                probes_dir = job_dir / "probes"
                own = closed_folders.hides({**(closed or {}), "read_dirs": effective_read_dirs}, target_ws)
                target_ws = stack.enter_context(_ephemeral_worktree_copy(target_ws, probes_dir, ref=ref, own_packages=own))
            task = build_task(
                job_id=job_id, role=role, profile=profile, model=selected,
                effort=job_effort, prompt=header(selected) + prompt,
                workspace=str(target_ws), unrestricted=unrestricted,
                read_dirs=effective_read_dirs or None,
                persist_session=(role == "implementation-worker"),
                output_schema=output_schema, tracker=tracker, claims_dir=claims_dir, read_hosts=read_hosts, closed=closed,
            )
            task_path = job_dir / "task.yaml"
            task_path.write_text(yaml.safe_dump(task, sort_keys=False, allow_unicode=True), "utf-8")

        with _ACTIVE_LOCK:
            if _STOPPING.is_set():
                raise agent_models.RunnerError("stopped by signal")
            proc = subprocess.Popen([runner_path, str(task_path)], stdout=subprocess.PIPE, text=True)
            _ACTIVE_CHILDREN.add(proc)
        try:
            stdout, _ = proc.communicate()
        finally:
            with _ACTIVE_LOCK:
                _ACTIVE_CHILDREN.discard(proc)
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.terminate()
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError):
                        proc.kill()
                    proc.wait()
        process = subprocess.CompletedProcess([runner_path, str(task_path)], proc.returncode, stdout, None)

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
        except agent_models.RunnerError as exc:
            summary["reconcile_error"] = str(exc)
            code = code or 3
    lines = process.stdout.strip().splitlines()
    if process.returncode == 0 and lines:
        result_path = Path(lines[-1])
        result = manifest._load_yaml(result_path, "result")
        try:
            manifest._validate_result(
                result, result_path, Path(task_path),
                hashlib.sha256(Path(task_path).read_bytes()).hexdigest(), job_id,
            )
        except agent_models.RunnerError as exc:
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
        # What sessions stopped for context found before the last one, so that no finding is lost.
        checkpoint_outputs = [
            attempt["checkpoint"]["result"] for attempt in result.get("attempts") or []
            if isinstance(attempt.get("checkpoint"), dict) and attempt["checkpoint"].get("status") == "checkpoint"
            and attempt["checkpoint"].get("result") is not None
        ]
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
            **({"output": outcome["result"]} if "result" in outcome else {}),
            **({"checkpoint_outputs": checkpoint_outputs} if checkpoint_outputs else {}),
            **({"warnings": outcome["warnings"]} if outcome.get("warnings") else {}),
            **({"compactions": result["compactions"]} if "compactions" in result else {}),  # None: not known
            # Only the last attempt says whether the job ended stopped at its limit: an
            # earlier one may have been steered and a later one finished the reading.
            **({"stopped_at_limit": True, "stopped_how": "wrapup" if last_attempt.get("wrapup") else "steered"}
               if isinstance(last_attempt, dict) and (last_attempt.get("wrapup") or last_attempt.get("steered")) else {}),
        )
        if role == "project-check":
            # The watching script branches on this, so it does not parse the report.
            summary["check_outcome"] = check_outcome(raw_report if isinstance(raw_report, str) else None)
    error = summary.get("error") or {}
    ran_on = str(summary.get("model") or "")
    rerun = None
    if not model and agent_models.known(ran_on):
        rerun = agent_vendors.get(agent_models.vendor_of(ran_on)).job_rerun(ran_on, error)
    if rerun:
        (rerun_model, rerun_effort), why, key, note = rerun
        with tempfile.TemporaryDirectory() as retry_dir:
            retry_prompt = Path(retry_dir) / "packet.md"
            retry_prompt.write_text(note + base_prompt, encoding="utf-8")
            code, output = dispatch(
                role=role, profile=profile, prompt_file=str(retry_prompt),
                run_manifest=run_manifest, workspace=workspace, ceiling=ceiling,
                contract_revision=contract_revision, approved_by_preflight=approved_by_preflight,
                slice_kind=slice_kind, vendor=vendor,
                model=rerun_model, effort=rerun_effort,
                reason=f"{job_id} on {requested} stopped on {why}", unrestricted=unrestricted,
                runner=runner, read_dirs=read_dirs, include_diff=include_diff,
                requirements_file=requirements_file, attach_reports=attach_reports,
                ephemeral_copy=ephemeral_copy, print_report=print_report,
                output_schema=output_schema, tracker=tracker, claims_dir=claims_dir, read_hosts=read_hosts,
                session_task=session_task, closed=closed, job_root=job_root,
            )
        retry = yaml.safe_load(output)
        retry[key] = {"job": job_id, "model": requested, "error": error["message"]}
        return code, yaml.safe_dump(retry, sort_keys=False, allow_unicode=True)
    return code, yaml.safe_dump(summary, sort_keys=False, allow_unicode=True)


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
        label = agent_models.format_tier(job["model"], effort, role=role)
        if job.get("limited_by"):
            requested = job.get("requested_model") or ""
            req_tier = agent_models.tier_label(requested, effort, role=role)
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
    # The chat that started the run; a run made by hand takes the chat that asks.
    chat = (document.get("run") or {}).get("main_chat")
    session = (chat["vendor"], chat["session_id"]) if chat else agent_vendors.session_id()
    main = agent_vendors.get(session[0]).main_usage(session[1]) if session else None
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
