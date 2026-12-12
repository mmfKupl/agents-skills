"""Deterministic diff & static-check verifier (`agent-projects verify-diff`).

Replaces mechanical postflight bureaucracy with repeatable git, diff-sizing,
commitlint, lint, and strict typecheck verification at zero LLM token cost.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import run_dispatch
import run_manifest

REDUCTION_PROD_LINES_THRESHOLD = 80
REDUCTION_PROD_FILES_THRESHOLD = 3
REDUCTION_TEST_LINES_THRESHOLD = 200
BLOAT_TOTAL_LINES_THRESHOLD = 400
BLOAT_FILES_THRESHOLD = 12
BLOAT_TEST_MIN_LINES = 150
BLOAT_TEST_RATIO = 2.0
LINT_CHUNK_SIZE = 50
ESLINT_HEAP_MB = 6144
ERROR_TAIL_CHARS = 1500
LEGACY_THEME_PREFIX = "front/projects/styles/themes/legacy/"
E2E_PREFIX = "front/projects/e2e/"
E2E_BAD_FILENAME = re.compile(r"[^a-zA-Z0-9_./-]")


def _node_env() -> dict[str, str]:
    """Return process env with latest ~/.local/node-v*/bin prepended to PATH."""
    env = dict(os.environ)
    path_entries = [item for item in env.get("PATH", "").split(os.pathsep) if item]
    local_root = Path.home() / ".local"
    node_bins = sorted(
        (str(p) for p in local_root.glob("node-v*/bin") if (p / "node").is_file()),
        reverse=True,
    )
    if node_bins and node_bins[0] not in path_entries:
        env["PATH"] = os.pathsep.join([node_bins[0], *path_entries])
    path_prefix = env.get("AGENT_RUNNER_PATH_PREFIX")
    if path_prefix and path_prefix not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = f"{path_prefix}{os.pathsep}{env.get('PATH', '')}".rstrip(os.pathsep)
    return env


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
    )


_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


def _resolve_base(repo: Path, explicit_base: str | None) -> str:
    if explicit_base:
        bare_branch = (
            "/" not in explicit_base
            and explicit_base != "HEAD"
            and "~" not in explicit_base
            and "^" not in explicit_base
            and not _SHA_RE.fullmatch(explicit_base)
        )
        if bare_branch:
            remote_ref = f"origin/{explicit_base}"
            rem_chk = _git(repo, "rev-parse", "--verify", f"{remote_ref}^{{commit}}")
            if rem_chk.returncode == 0:
                loc_chk = _git(repo, "rev-parse", "--verify", f"{explicit_base}^{{commit}}")
                if loc_chk.returncode != 0:
                    return remote_ref
                if rem_chk.stdout.strip() == loc_chk.stdout.strip():
                    return remote_ref
                loc_ahead = _git(repo, "merge-base", "--is-ancestor", remote_ref, explicit_base)
                if loc_ahead.returncode != 0:
                    return remote_ref
        check = _git(repo, "rev-parse", "--verify", f"{explicit_base}^{{commit}}")
        if check.returncode != 0:
            raise ValueError(f"cannot resolve --base {explicit_base!r}: {(check.stderr or check.stdout).strip()}")
        return explicit_base
    for candidate in ("origin/dev", "origin/main", "dev", "main", "HEAD"):
        check = _git(repo, "rev-parse", "--verify", f"{candidate}^{{commit}}")
        if check.returncode == 0:
            return candidate
    raise ValueError("cannot resolve a default git base ref; pass --base")


def _collect_diff_stats(repo: Path, base: str) -> dict[str, Any]:
    numstat = _git(repo, "diff", "--numstat", base)
    if numstat.returncode != 0:
        raise ValueError(f"git diff --numstat {base} failed: {(numstat.stderr or numstat.stdout).strip()}")

    prod_files: list[str] = []
    test_files: list[str] = []
    prod_added = prod_removed = 0
    test_added = test_removed = 0
    all_files: list[str] = []

    skip_suffixes = ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", ".snap", ".min.js")

    for line in numstat.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        added_s, removed_s, raw_path = parts[0], parts[1], parts[-1]
        rel = raw_path.strip()
        if not rel or rel.endswith(skip_suffixes):
            continue
        added = int(added_s) if added_s.isdigit() else 0
        removed = int(removed_s) if removed_s.isdigit() else 0
        all_files.append(rel)
        if run_dispatch._is_test_path(rel):
            test_files.append(rel)
            test_added += added
            test_removed += removed
        else:
            prod_files.append(rel)
            prod_added += added
            prod_removed += removed

    untracked = _git(repo, "ls-files", "-z", "--others", "--exclude-standard")
    if untracked.returncode == 0:
        for rel in untracked.stdout.split("\0"):
            if not rel or rel.endswith(skip_suffixes) or rel in all_files:
                continue
            full = repo / rel
            if not full.is_file():
                continue
            try:
                with full.open("r", encoding="utf-8", errors="ignore") as handle:
                    line_count = sum(1 for _ in handle)
            except OSError:
                line_count = 0
            all_files.append(rel)
            if run_dispatch._is_test_path(rel):
                test_files.append(rel)
                test_added += line_count
            else:
                prod_files.append(rel)
                prod_added += line_count

    prod_changed = prod_added + prod_removed
    test_changed = test_added + test_removed
    total_changed = prod_changed + test_changed
    bloat_reasons: list[str] = []
    if total_changed > BLOAT_TOTAL_LINES_THRESHOLD:
        bloat_reasons.append(f"total diff {total_changed} lines (>{BLOAT_TOTAL_LINES_THRESHOLD})")
    if len(all_files) > BLOAT_FILES_THRESHOLD:
        bloat_reasons.append(f"{len(all_files)} files changed (>{BLOAT_FILES_THRESHOLD})")
    if test_changed >= BLOAT_TEST_MIN_LINES and test_changed > BLOAT_TEST_RATIO * max(prod_changed, 1):
        bloat_reasons.append(
            f"test diff {test_changed} lines is >{BLOAT_TEST_RATIO:.0f}x prod diff ({prod_changed} lines)"
        )
    bloat_warning = bool(bloat_reasons)
    reduction_recommended = (
        prod_changed > REDUCTION_PROD_LINES_THRESHOLD
        or len(prod_files) > REDUCTION_PROD_FILES_THRESHOLD
        or test_changed > REDUCTION_TEST_LINES_THRESHOLD
        or bloat_warning
    )
    ui_files = [
        f for f in all_files
        if f.endswith((".html", ".scss", ".css")) and not f.startswith(E2E_PREFIX)
    ]
    story_files = [f for f in all_files if f.endswith((".stories.ts", ".stories.tsx"))]
    e2e_files = [
        f for f in all_files
        if f.startswith(E2E_PREFIX) or "/e2e/" in f or f.endswith((".e2e.ts", ".e2e-spec.ts"))
    ]
    fast_reasons: list[str] = []
    if len(all_files) > 2:
        fast_reasons.append(f"{len(all_files)} files changed (>2)")
    if ui_files:
        fast_reasons.append("UI templates/styles changed")
    if story_files:
        fast_reasons.append("Storybook stories changed")
    if e2e_files:
        fast_reasons.append("E2E tests changed")
    return {
        "files_total": len(all_files),
        "all_files": all_files,
        "prod_files": prod_files,
        "prod_added": prod_added,
        "prod_removed": prod_removed,
        "prod_changed": prod_changed,
        "test_files": test_files,
        "test_added": test_added,
        "test_removed": test_removed,
        "test_changed": test_changed,
        "total_changed": total_changed,
        "reduction_pass_recommended": reduction_recommended,
        "bloat_warning": bloat_warning,
        "bloat_reasons": bloat_reasons,
        "ui_or_story_changed": bool(ui_files or story_files),
        "fast_profile_disallowed": bool(fast_reasons),
        "fast_profile_reason": "; ".join(fast_reasons) if fast_reasons else None,
    }


def _run_check(
    name: str,
    cmd: list[str],
    cwd: Path,
    *,
    env: dict[str, str],
    stdin_text: str | None = None,
    timeout: int = 300,
) -> dict[str, Any]:
    started = time.monotonic()
    try:
        done = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            input=stdin_text,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        return {
            "name": name,
            "status": "skipped",
            "command": " ".join(cmd),
            "duration_s": round(time.monotonic() - started, 2),
            "reason": f"tool not found: {exc.filename or cmd[0]}",
        }
    except subprocess.TimeoutExpired:
        return {
            "name": name,
            "status": "fail",
            "command": " ".join(cmd),
            "duration_s": round(time.monotonic() - started, 2),
            "error_tail": f"timed out after {timeout}s",
        }
    duration = round(time.monotonic() - started, 2)
    entry: dict[str, Any] = {
        "name": name,
        "status": "pass" if done.returncode == 0 else "fail",
        "command": " ".join(cmd),
        "duration_s": duration,
    }
    if done.returncode != 0:
        combined = "\n".join(part for part in (done.stdout.strip(), done.stderr.strip()) if part)
        entry["error_tail"] = combined[-ERROR_TAIL_CHARS:] if combined else f"exit code {done.returncode}"
    return entry


def _project_group(front_rel: str) -> str:
    for prefix in ("projects/", "tools/"):
        if front_rel.startswith(prefix):
            parts = front_rel[len(prefix):].split("/", 1)
            if parts[0]:
                return f"{prefix}{parts[0]}"
    return "**"


def _chunk(items: list[str], size: int) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def verify_diff(
    *,
    cwd: str | None = None,
    base: str | None = None,
    title: str | None = None,
    skip_lint: bool = False,
    skip_typecheck: bool = False,
    skip_commitlint: bool = False,
    record_ticket: str | None = None,
) -> tuple[int, dict[str, Any]]:
    work = Path(cwd or os.getcwd()).resolve()
    top = _git(work, "rev-parse", "--show-toplevel")
    if top.returncode != 0 or not top.stdout.strip():
        raise ValueError(f"{work} is not inside a git worktree")
    repo = Path(top.stdout.strip()).resolve()
    resolved_base = _resolve_base(repo, base)
    head_proc = _git(repo, "rev-parse", "HEAD")
    head_sha = head_proc.stdout.strip() if head_proc.returncode == 0 else ""
    dirty_proc = _git(repo, "status", "--porcelain")
    dirty = bool(dirty_proc.stdout.strip())
    behind_proc = _git(repo, "merge-base", "--is-ancestor", resolved_base, "HEAD")
    base_behind = behind_proc.returncode != 0
    behind_count_proc = _git(repo, "rev-list", "--count", f"HEAD..{resolved_base}") if base_behind else None
    base_behind_count = (
        int(behind_count_proc.stdout.strip())
        if behind_count_proc is not None and behind_count_proc.returncode == 0 and behind_count_proc.stdout.strip().isdigit()
        else 0
    )
    diff_base = resolved_base
    if resolved_base != "HEAD" and base_behind:
        mb_proc = _git(repo, "merge-base", resolved_base, "HEAD")
        if mb_proc.returncode == 0 and mb_proc.stdout.strip():
            diff_base = mb_proc.stdout.strip()

    stats = _collect_diff_stats(repo, diff_base)
    all_files: list[str] = stats["all_files"]
    existing_files = [rel for rel in all_files if (repo / rel).is_file()]
    env = _node_env()
    checks: list[dict[str, Any]] = []

    # 1. Fast path / filename guards (UI Bakery lint-staged invariants)
    legacy_touched = [f for f in all_files if f.startswith(LEGACY_THEME_PREFIX)]
    if legacy_touched:
        checks.append({
            "name": "legacy-theme-guard",
            "status": "fail",
            "command": "path guard",
            "duration_s": 0.0,
            "error_tail": f"Cannot change legacy theme files: {', '.join(legacy_touched)}",
        })
    bad_e2e = [
        f for f in all_files
        if f.startswith(E2E_PREFIX) and E2E_BAD_FILENAME.search(f[len(E2E_PREFIX):])
    ]
    if bad_e2e:
        checks.append({
            "name": "e2e-filename-guard",
            "status": "fail",
            "command": "path guard",
            "duration_s": 0.0,
            "error_tail": f"Special characters in E2E paths: {', '.join(bad_e2e)}",
        })

    # 2. Commitlint (title and/or commits since base)
    commitlint_cfg = repo / "commitlint.config.js"
    if not skip_commitlint and commitlint_cfg.is_file():
        if title:
            checks.append(
                _run_check(
                    "commitlint:title",
                    ["npx", "--no-install", "commitlint", "--config", "./commitlint.config.js"],
                    repo,
                    env=env,
                    stdin_text=title.strip() + "\n",
                )
            )
        if resolved_base != "HEAD":
            subjects = _git(repo, "log", "--format=%s", f"{resolved_base}..HEAD")
            non_merge = [
                line.strip()
                for line in subjects.stdout.splitlines()
                if line.strip() and not line.startswith("Merge ")
            ]
            for idx, subj in enumerate(non_merge[:10], start=1):
                checks.append(
                    _run_check(
                        f"commitlint:commit-{idx}",
                        ["npx", "--no-install", "commitlint", "--config", "./commitlint.config.js"],
                        repo,
                        env=env,
                        stdin_text=subj + "\n",
                    )
                )

    # 3. UI Bakery frontend checks (front/package.json + node_modules)
    front_dir = repo / "front"
    front_has_nm = (front_dir / "node_modules").exists()
    main_front_nm: Path | None = None
    if not front_has_nm and front_dir.is_dir():
        common = _git(repo, "rev-parse", "--git-common-dir")
        if common.returncode == 0 and common.stdout.strip():
            common_path = Path(common.stdout.strip())
            if not common_path.is_absolute():
                common_path = (repo / common_path).resolve()
            candidate_nm = common_path.parent / "front" / "node_modules"
            if candidate_nm.exists() and candidate_nm.resolve() != (front_dir / "node_modules").resolve():
                main_front_nm = candidate_nm
    missing_nm_hint = (
        f"front/node_modules is not installed in this worktree "
        f"(run `ln -s {main_front_nm} {front_dir / 'node_modules'}` or `cd front && npm ci`)"
        if main_front_nm
        else "front/node_modules is not installed (run `cd front && npm ci`)"
    )
    if front_dir.is_dir() and (front_dir / "package.json").is_file():
        front_ts_html = [
            f[len("front/"):]
            for f in existing_files
            if f.startswith("front/") and f.endswith((".ts", ".html"))
        ]
        if not skip_lint and front_ts_html:
            if not front_has_nm:
                checks.append({
                    "name": "front:lint:ts",
                    "status": "skipped",
                    "command": "npm run lint:ts",
                    "duration_s": 0.0,
                    "reason": missing_nm_hint,
                })
            else:
                lint_env = {**env, "NODE_OPTIONS": f"--max-old-space-size={ESLINT_HEAP_MB}"}
                groups: dict[str, list[str]] = {}
                for rel in front_ts_html:
                    groups.setdefault(_project_group(rel), []).append(rel)
                for group_name, files in sorted(groups.items()):
                    size = 1 if group_name == "projects/e2e" else LINT_CHUNK_SIZE
                    for part_idx, batch in enumerate(_chunk(files, size), start=1):
                        suffix = f"#{part_idx}" if len(files) > size else ""
                        checks.append(
                            _run_check(
                                f"front:lint:ts:{group_name}{suffix}",
                                ["npm", "run", "lint:ts", "--", *batch],
                                front_dir,
                                env=lint_env,
                            )
                        )

        style_files = [
            f[len("front/"):]
            for f in existing_files
            if f.startswith("front/") and (f.endswith(".scss") or f.endswith(".component.ts"))
        ]
        if not skip_lint and style_files:
            if not front_has_nm:
                checks.append({
                    "name": "front:lint:styles",
                    "status": "skipped",
                    "command": "npm run lint:styles",
                    "duration_s": 0.0,
                    "reason": missing_nm_hint,
                })
            else:
                checks.append(
                    _run_check(
                        "front:lint:styles",
                        ["npm", "run", "lint:styles", "--", *style_files],
                        front_dir,
                        env=env,
                    )
                )

        chat_docs = [f for f in existing_files if f.startswith("front/projects/chat/app/agent/tools/docs/")]
        if not skip_lint and chat_docs and (front_dir / "projects/chat/node_modules").exists():
            checks.append(
                _run_check(
                    "chat:lint:docs:max-lines",
                    ["npm", "--prefix", "projects/chat", "run", "lint:docs:max-lines"],
                    front_dir,
                    env=env,
                )
            )

        # Strict tsc for front/projects/chat
        chat_ts = [f for f in existing_files if f.startswith("front/projects/chat/") and f.endswith((".ts", ".tsx"))]
        chat_dir = front_dir / "projects/chat"
        if not skip_typecheck and chat_ts and (chat_dir / "tsconfig.json").is_file():
            if not (chat_dir / "node_modules").exists() or not front_has_nm:
                checks.append({
                    "name": "chat:tsc",
                    "status": "skipped",
                    "command": "npx tsc -p tsconfig.json --noEmit",
                    "duration_s": 0.0,
                    "reason": "front or front/projects/chat node_modules is not installed",
                })
            else:
                checks.append(
                    _run_check(
                        "chat:tsc",
                        ["npx", "--no-install", "tsc", "-p", "tsconfig.json", "--noEmit"],
                        chat_dir,
                        env=env,
                    )
                )

        # Strict Storybook tsc for touched *.stories.ts
        if not skip_typecheck:
            for project_name in ("bakery", "workbench"):
                prefix = f"front/projects/{project_name}/"
                touched_stories = [f for f in existing_files if f.startswith(prefix) and f.endswith(".stories.ts")]
                tsconfig = front_dir / f"projects/{project_name}/.storybook/tsconfig.json"
                if touched_stories and tsconfig.is_file():
                    if not front_has_nm:
                        checks.append({
                            "name": f"storybook:tsc:{project_name}",
                            "status": "skipped",
                            "command": f"npx --no-install tsc -p projects/{project_name}/.storybook/tsconfig.json --rootDir . --noEmit",
                            "duration_s": 0.0,
                            "reason": missing_nm_hint,
                        })
                    else:
                        checks.append(
                            _run_check(
                                f"storybook:tsc:{project_name}",
                                [
                                    "npx",
                                    "--no-install",
                                    "tsc",
                                    "-p",
                                    f"projects/{project_name}/.storybook/tsconfig.json",
                                    "--rootDir",
                                    ".",
                                    "--noEmit",
                                ],
                                front_dir,
                                env=env,
                            )
                        )

    # 4. Python syntax check for touched .py files (never writes __pycache__ into the repo)
    py_files = [f for f in existing_files if f.endswith(".py")]
    if not skip_lint and py_files:
        checks.append(
            _run_check(
                "python:py_compile",
                [
                    sys.executable, "-B", "-c",
                    "import ast, pathlib, sys; [ast.parse(pathlib.Path(p).read_text(encoding='utf-8'), filename=p) for p in sys.argv[1:]]",
                    *py_files,
                ],
                repo,
                env=env,
            )
        )

    failed = [c for c in checks if c["status"] == "fail"]
    skipped = [c for c in checks if c["status"] == "skipped"]
    overall = "fail" if failed else ("incomplete" if skipped else "pass")

    output: dict[str, Any] = {
        "status": overall,
        "repo": str(repo),
        "head_sha": head_sha,
        "base": resolved_base,
        "diff_base": diff_base,
        "dirty": dirty,
        "base_behind": base_behind,
        "base_behind_count": base_behind_count,
        "diff": {
            "files_total": stats["files_total"],
            "all_files": stats["all_files"],
            "prod_files_count": len(stats["prod_files"]),
            "prod_added": stats["prod_added"],
            "prod_removed": stats["prod_removed"],
            "prod_changed": stats["prod_changed"],
            "test_files_count": len(stats["test_files"]),
            "test_added": stats["test_added"],
            "test_removed": stats["test_removed"],
            "test_changed": stats["test_changed"],
            "total_changed": stats["total_changed"],
            "reduction_pass_recommended": stats["reduction_pass_recommended"],
            "bloat_warning": stats["bloat_warning"],
            "bloat_reasons": stats["bloat_reasons"],
            "ui_or_story_changed": stats["ui_or_story_changed"],
            "fast_profile_disallowed": stats["fast_profile_disallowed"],
            "fast_profile_reason": stats["fast_profile_reason"],
        },
        "checks_passed": sum(1 for c in checks if c["status"] == "pass"),
        "checks_failed": len(failed),
        "checks_skipped": len(skipped),
        "checks": checks,
    }

    if record_ticket and overall == "pass" and not dirty and checks:
        import agent_projects

        summary_line = f"verify-diff passed ({output['checks_passed']} checks, {output['checks_skipped']} skipped)"
        receipt = agent_projects.validation_record(
            f"agent-projects verify-diff --base {resolved_base}",
            summary_line,
            str(repo),
            record_ticket,
        )
        output["validation_receipt"] = receipt["files"]

    return (0 if overall == "pass" else 1), output


def add_commands(commands: argparse._SubParsersAction[Any]) -> None:
    verify = commands.add_parser(
        "verify-diff",
        help="run deterministic diff sizing, base-sync, commitlint, lint, and strict typechecks",
    )
    verify.add_argument("--base", help="base ref to diff against (defaults to origin/dev, origin/main, or HEAD)")
    verify.add_argument("--cwd", help="git worktree to inspect (defaults to current directory)")
    verify.add_argument("--title", help="optional PR title to validate against commitlint.config.js")
    verify.add_argument("--skip-lint", action="store_true", help="skip ESLint, Stylelint, and py_compile checks")
    verify.add_argument("--skip-typecheck", action="store_true", help="skip chat and Storybook tsc checks")
    verify.add_argument("--skip-commitlint", action="store_true", help="skip commitlint checks")
    verify.add_argument(
        "--record-ticket",
        help="when all checks pass on a clean HEAD, also record a clean-HEAD validation receipt for this ticket",
    )
