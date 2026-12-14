"""Holds a worktree's write lock in another process for the lock contention test."""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_runner as runner


def hold_lock(cwd: str, ready_path: str, release_path: str) -> int:
    lock = runner.WorktreeLock(cwd)
    if not lock.acquire():
        return 4
    try:
        Path(ready_path).write_text("ready\n", encoding="utf-8")
        deadline = time.monotonic() + 10
        while not Path(release_path).exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        return 0 if Path(release_path).exists() else 5
    finally:
        lock.release()


if __name__ == "__main__":
    raise SystemExit(hold_lock(*sys.argv[1:4]))
