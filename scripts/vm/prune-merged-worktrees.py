#!/usr/bin/env python3
"""Remove inactive, clean Git worktrees whose branch/commit was merged more than N days ago.

Designed to run daily via cron on a shared dev VM.
Checks both Git ancestry against the default branch (merge commits / direct commits)
and squash-merged GitHub PRs via `gh` when available.

Never removes:
- the primary repository worktree
- locked worktrees
- worktrees used by any running process (cwd or cmdline)
- worktrees with uncommitted/untracked changes
- worktrees created or touched more recently than --days
"""

import argparse
import fcntl
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_REPOS = [
    os.path.expanduser("~/uibakery"),
    os.path.expanduser("~/agents-skills"),
]
DEFAULT_DAYS = 7
STATE_DIR = Path(os.path.expanduser("~/.local/state/vm-maintenance"))
LOCK_PATH = STATE_DIR / "prune-merged-worktrees.lock"


def log(msg: str) -> None:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{ts}] {msg}", flush=True)


def run_git(repo: str, args: list[str], timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def collect_live_processes() -> tuple[set[str], list[str]]:
    cwds: set[str] = set()
    cmdlines: list[str] = []
    my_pid = str(os.getpid())

    for proc_dir in glob.glob("/proc/[0-9]*"):
        pid = os.path.basename(proc_dir)
        if pid == my_pid:
            continue
        try:
            cwds.add(os.path.realpath(os.path.join(proc_dir, "cwd")))
        except OSError:
            pass
        try:
            with open(os.path.join(proc_dir, "cmdline"), "rb") as f:
                raw = f.read()
            if raw:
                cmdlines.append(raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore"))
        except OSError:
            pass

    return cwds, cmdlines


def is_used_by_process(wt_path: str, cwds: set[str], cmdlines: list[str]) -> bool:
    wt_real = os.path.realpath(wt_path)
    prefix = wt_real + os.sep
    for c in cwds:
        if c == wt_real or c.startswith(prefix):
            return True
    for cmd in cmdlines:
        if wt_real in cmd or wt_path in cmd:
            return True
    return False


def detect_default_ref(repo: str) -> str | None:
    r = run_git(repo, ["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"])
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip().replace("refs/remotes/", "")

    for candidate in ("origin/dev", "origin/main", "origin/master", "dev", "main", "master"):
        if run_git(repo, ["rev-parse", "--verify", "--quiet", candidate]).returncode == 0:
            return candidate
    return None


def parse_worktrees(repo: str) -> list[dict[str, str | bool]]:
    r = run_git(repo, ["worktree", "list", "--porcelain"])
    if r.returncode != 0:
        log(f"WARN {repo}: git worktree list failed: {r.stderr.strip()}")
        return []

    worktrees: list[dict[str, str | bool]] = []
    for block in r.stdout.strip().split("\n\n"):
        if not block.strip():
            continue
        info: dict[str, str | bool] = {}
        for line in block.splitlines():
            parts = line.split(" ", 1)
            info[parts[0]] = parts[1] if len(parts) > 1 else True
        worktrees.append(info)
    return worktrees


def worktree_last_touched(wt_path: str) -> float:
    timestamps: list[float] = []
    for candidate in (wt_path, os.path.join(wt_path, ".git")):
        try:
            timestamps.append(os.path.getmtime(candidate))
        except OSError:
            pass
    return max(timestamps) if timestamps else time.time()


def get_commit_timestamp(repo: str, commit: str) -> float | None:
    r = run_git(repo, ["show", "-s", "--format=%ct", commit])
    if r.returncode == 0 and r.stdout.strip().isdigit():
        return float(r.stdout.strip())
    return None


def get_ancestry_merge_timestamp(repo: str, head: str, base_ref: str) -> float | None:
    if run_git(repo, ["merge-base", "--is-ancestor", head, base_ref]).returncode != 0:
        return None

    # Find the earliest merge commit on base_ref that brought head in.
    r = run_git(
        repo,
        ["log", "--ancestry-path", "--merges", "--reverse", f"{head}..{base_ref}", "--format=%ct"],
    )
    if r.returncode == 0:
        lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip().isdigit()]
        if lines:
            return float(lines[0])

    # Fast-forward or commit already directly on base_ref.
    return get_commit_timestamp(repo, head)


def get_squash_pr_merge_timestamp(repo: str, branch: str, gh_bin: str | None) -> float | None:
    if not gh_bin or not branch:
        return None
    try:
        r = subprocess.run(
            [
                gh_bin,
                "pr",
                "list",
                "--head",
                branch,
                "--state",
                "merged",
                "--limit",
                "1",
                "--json",
                "mergedAt",
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None

    if r.returncode != 0 or not r.stdout.strip():
        return None
    try:
        items = json.loads(r.stdout)
    except ValueError:
        return None
    if not items or not items[0].get("mergedAt"):
        return None
    try:
        dt = datetime.fromisoformat(items[0]["mergedAt"].replace("Z", "+00:00"))
        return dt.timestamp()
    except ValueError:
        return None


def is_clean_worktree(wt_path: str) -> bool:
    r = run_git(wt_path, ["status", "--porcelain"])
    return r.returncode == 0 and r.stdout.strip() == ""


def format_age_days(ts: float, now: float) -> str:
    return f"{max(0.0, (now - ts) / 86400):.1f}d"


def prune_repo(
    repo: str,
    days: int,
    dry_run: bool,
    do_fetch: bool,
    cwds: set[str],
    cmdlines: list[str],
    gh_bin: str | None,
) -> tuple[int, int]:
    if not os.path.isdir(repo):
        log(f"SKIP missing repo: {repo}")
        return 0, 0

    if do_fetch:
        r = run_git(repo, ["fetch", "--quiet", "--prune", "origin"], timeout=120)
        if r.returncode != 0:
            log(f"WARN {repo}: git fetch failed, continuing with local refs ({r.stderr.strip()})")

    base_ref = detect_default_ref(repo)
    if not base_ref:
        log(f"WARN {repo}: could not determine default branch ref, skipping")
        return 0, 0

    worktrees = parse_worktrees(repo)
    if len(worktrees) <= 1:
        log(f"OK {repo}: no linked worktrees")
        return 0, 0

    now = time.time()
    cutoff_sec = days * 86400
    removed = 0
    skipped = 0
    pr_cache: dict[str, float | None] = {}

    # Skip index 0 (the primary repository worktree).
    for wt in worktrees[1:]:
        wt_path = str(wt.get("worktree", ""))
        head = str(wt.get("HEAD", ""))
        branch_ref = str(wt.get("branch", ""))
        branch = branch_ref.replace("refs/heads/", "") if branch_ref else ""

        if not wt_path or not os.path.exists(wt_path):
            skipped += 1
            continue

        if wt.get("locked"):
            skipped += 1
            continue

        if is_used_by_process(wt_path, cwds, cmdlines):
            skipped += 1
            continue

        if not is_clean_worktree(wt_path):
            skipped += 1
            continue

        wt_mtime = worktree_last_touched(wt_path)
        if now - wt_mtime < cutoff_sec:
            skipped += 1
            continue

        merge_ts = get_ancestry_merge_timestamp(repo, head, base_ref)
        merge_source = f"ancestor of {base_ref}"

        if merge_ts is None and branch:
            if branch not in pr_cache:
                pr_cache[branch] = get_squash_pr_merge_timestamp(repo, branch, gh_bin)
            pr_merged_ts = pr_cache[branch]
            if pr_merged_ts is not None:
                head_ts = get_commit_timestamp(repo, head)
                # Only treat as merged if no newer commits were made after the PR merged.
                if head_ts is not None and head_ts <= pr_merged_ts + 60:
                    merge_ts = pr_merged_ts
                    merge_source = f"merged PR ({branch})"

        if merge_ts is None:
            skipped += 1
            continue

        if now - merge_ts < cutoff_sec:
            skipped += 1
            continue

        detail = (
            f"{wt_path} [branch={branch or 'detached'}, {merge_source}, "
            f"merged {format_age_days(merge_ts, now)} ago, untouched {format_age_days(wt_mtime, now)}]"
        )

        if dry_run:
            log(f"DRY-RUN remove {detail}")
            removed += 1
            continue

        r = run_git(repo, ["worktree", "remove", wt_path], timeout=300)
        if r.returncode == 0:
            log(f"REMOVED {detail}")
            removed += 1
        else:
            log(f"ERROR failed to remove {wt_path}: {r.stderr.strip()}")
            skipped += 1

    if not dry_run:
        run_git(repo, ["worktree", "prune"])

    log(f"DONE {repo} (base={base_ref}): removed={removed}, skipped={skipped}")
    return removed, skipped


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Prune inactive, clean git worktrees merged more than N days ago."
    )
    parser.add_argument(
        "--repo",
        action="append",
        dest="repos",
        help="Repository path to scan (repeatable). Defaults to ~/uibakery and ~/agents-skills.",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=DEFAULT_DAYS,
        help=f"Minimum days since merge and last worktree activity (default: {DEFAULT_DAYS}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report worktrees that would be removed without deleting them.",
    )
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="Skip git fetch origin before checking merge status.",
    )
    args = parser.parse_args()

    if args.days < 1:
        parser.error("--days must be >= 1")

    repos = [os.path.expanduser(r) for r in (args.repos or DEFAULT_REPOS)]

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOCK_PATH, "w") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("SKIP another prune-merged-worktrees instance is already running")
            return 0

        cwds, cmdlines = collect_live_processes()
        gh_bin = shutil.which("gh")
        total_removed = 0
        total_skipped = 0

        for repo in repos:
            r, s = prune_repo(
                repo=repo,
                days=args.days,
                dry_run=args.dry_run,
                do_fetch=not args.no_fetch,
                cwds=cwds,
                cmdlines=cmdlines,
                gh_bin=gh_bin,
            )
            total_removed += r
            total_skipped += s

        log(f"SUMMARY total_removed={total_removed}, total_skipped={total_skipped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
