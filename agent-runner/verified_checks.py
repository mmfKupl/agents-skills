"""Shared results of contract checks across sibling nested reviews and settle on one commit.

A result is reused only when the tree is clean (no tracked/staged edits, no open merge, and no
untracked files apart from __pycache__), and the commit, tree, ordered command list, and review
environment match an earlier complete passing run. Red, partial, interrupted, or unclear runs
never reuse or record results.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import posixpath
import re
import secrets
import shlex
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

import yaml

import scheme
import stand_place
import steps_common as common
import workflow_context as wctx

VERIFY_RESULTS_FILE = "verified-checks.yaml"
VERIFY_OUTPUT_DIR = "verify-output"
ALLOWED_CHECK_KEYS = frozenset({"name", "cwd", "argv"})
LOCK_POLL_SECONDS = 0.05


def _is_pycache(path: str) -> bool:
    return "__pycache__" in Path(path.replace("\\", "/")).parts or path.endswith((".pyc", ".pyo"))


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-") or "check"


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _copy_file_atomic(src: Path, dst: Path) -> None:
    _write_text_atomic(dst, src.read_text(encoding="utf-8", errors="replace"))


def is_clean_tree(work: Path) -> bool:
    """True only when `work` has no open merge, no tracked/staged edits, and no untracked files except __pycache__."""
    merge = subprocess.run(["git", "-C", str(work), "rev-parse", "--verify", "--quiet", "MERGE_HEAD"],
                           capture_output=True, text=True, check=False)
    if merge.returncode == 0 and merge.stdout.strip():
        return False
    done = subprocess.run(["git", "-C", str(work), "status", "--porcelain", "-z", "-uall"],
                          capture_output=True, text=True, check=False)
    if done.returncode != 0:
        return False
    tokens = done.stdout.split("\0")
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        xy, path = token[:2], token[3:]
        if ("R" in xy or "C" in xy) and index < len(tokens):
            index += 1
        if xy == "??" and _is_pycache(path):
            continue
        return False
    return True


def commit_identity(work: Path) -> tuple[str, str] | None:
    head = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    tree = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True, check=False)
    if head.returncode != 0 or tree.returncode != 0:
        return None
    head_sha, tree_sha = head.stdout.strip(), tree.stdout.strip()
    return (head_sha, tree_sha) if head_sha and tree_sha else None


def commit_timestamp(work: Path) -> int | None:
    done = subprocess.run(["git", "-C", str(work), "show", "-s", "--format=%ct", "HEAD"],
                          capture_output=True, text=True, check=False)
    if done.returncode != 0:
        return None
    try:
        return int(done.stdout.strip())
    except ValueError:
        return None


def _parse_utc(value: Any) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).timestamp()


def command_spec(check: Mapping[str, Any]) -> dict[str, Any] | None:
    if not isinstance(check, Mapping) or (set(check) - ALLOWED_CHECK_KEYS):
        return None
    argv = check.get("argv")
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(a, str) and a for a in argv):
        return None
    cwd = posixpath.normpath(str(check.get("cwd") or ".").replace("\\", "/"))
    return {"cwd": cwd, "argv": [str(a) for a in argv]}


def commands_key(checks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]] | None:
    if not checks:
        return None
    specs: list[dict[str, Any]] = []
    for check in checks:
        spec = command_spec(check)
        if spec is None:
            return None
        specs.append(spec)
    return specs


def _stand_key(stand_path: Path | None, *, required: bool) -> tuple[bool, dict[str, Any] | None]:
    if stand_path is None:
        return True, None
    if not stand_path.is_file():
        return (False, None) if required else (True, None)
    try:
        place = yaml.safe_load(stand_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return False, None
    if not isinstance(place, dict):
        return False, None
    status = place.get("status")
    if status in stand_place.NO_PLACE:
        return True, None
    if status == "ready":
        also = place.get("also")
        if also is not None and not isinstance(also, list):
            return False, None
        return True, {
            "kind": str(place.get("kind") or ""),
            "url": str(place.get("url") or ""),
            "also": sorted(str(u) for u in (also or [])),
            "head": str(place.get("head") or ""),
            "notes": str(place.get("notes") or ""),
        }
    return False, None


def environment_key(
    *,
    stand_path: Path | None = None,
    stand_required: bool = False,
    setup: Sequence[str] | None = None,
    extra: Any = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    ok_stand, stand_value = _stand_key(stand_path, required=stand_required)
    if not ok_stand:
        return None
    other_extra: dict[str, Any] = {}
    resolved_setup = setup
    if extra is not None:
        if not isinstance(extra, Mapping):
            return None
        if resolved_setup is None and "setup" in extra:
            resolved_setup = extra["setup"]
        other_extra = {str(k): v for k, v in extra.items() if k != "setup"}
    if resolved_setup is not None and (
        not isinstance(resolved_setup, (list, tuple)) or not all(isinstance(a, str) for a in resolved_setup)
    ):
        return None
    resolved_env = common.command_env() if env is None else env
    key: dict[str, Any] = {
        "chrome_bin": str(resolved_env.get("CHROME_BIN") or ""),
        "pythondontwritebytecode": str(resolved_env.get("PYTHONDONTWRITEBYTECODE") or ""),
        "stand": stand_value,
        "setup": [str(a) for a in (resolved_setup or ())],
    }
    if other_extra:
        key["extra"] = other_extra
    return key


def review_environment_key(run: scheme.Run) -> dict[str, Any] | None:
    stand_opt = run.option("stand_file")
    stand_path = Path(str(stand_opt)) if stand_opt else (run.dir / stand_place.STAND_FILE)
    return environment_key(stand_path=stand_path, stand_required=bool(stand_opt), extra=run.option("checks_env"))


@contextlib.contextmanager
def lock(results_file: Path) -> Iterator[None]:
    results_file.parent.mkdir(parents=True, exist_ok=True)
    lock_path = results_file.with_suffix(".lock")
    with lock_path.open("a+", encoding="utf-8") as handle:
        while True:
            scheme._check_stopping()
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(LOCK_POLL_SECONDS)
        try:
            scheme._check_stopping()
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _load_entries(results_file: Path) -> list[dict[str, Any]]:
    if not results_file.is_file():
        return []
    try:
        data = yaml.safe_load(results_file.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return []
    return [item for item in data["entries"] if isinstance(item, dict)]


def lookup(
    results_file: Path,
    *,
    head_sha: str,
    tree_sha: str,
    checks: Sequence[Mapping[str, Any]],
    environment: Mapping[str, Any],
    commit_ts: int | None = None,
) -> dict[str, Any] | None:
    expected_commands = commands_key(checks)
    if not head_sha or not tree_sha or expected_commands is None:
        return None
    for entry in reversed(_load_entries(results_file)):
        if entry.get("status") != "passed":
            continue
        if entry.get("head_sha") != head_sha or entry.get("tree_sha") != tree_sha:
            continue
        finished_ts = _parse_utc(entry.get("finished"))
        if finished_ts is None or (commit_ts is not None and finished_ts < commit_ts):
            continue
        if entry.get("commands") != expected_commands or entry.get("environment") != environment:
            continue
        source = entry.get("source")
        if not isinstance(source, str) or not source.strip():
            continue
        items = entry.get("results")
        if not isinstance(items, list) or len(items) != len(expected_commands):
            continue
        valid = True
        for item, expected_cmd in zip(items, expected_commands):
            if not isinstance(item, dict) or str(item.get("code")) != "0":
                valid = False
                break
            if command_spec({"cwd": item.get("cwd"), "argv": item.get("argv")}) != expected_cmd:
                valid = False
                break
            log_path = item.get("log")
            if not isinstance(log_path, str) or not log_path or not Path(log_path).is_file():
                valid = False
                break
        if valid:
            return entry
    return None


def record(
    results_file: Path,
    *,
    head_sha: str,
    tree_sha: str,
    checks: Sequence[Mapping[str, Any]],
    environment: Mapping[str, Any],
    source: str,
    source_run: str,
    results: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    expected_commands = commands_key(checks)
    if (
        not head_sha
        or not tree_sha
        or expected_commands is None
        or len(results) != len(expected_commands)
        or not all(str(item.get("code")) == "0" for item in results)
    ):
        return None
    out_dir = results_file.parent / VERIFY_OUTPUT_DIR / f"{_slug(source)}-{head_sha[:10]}-{secrets.token_hex(3)}"
    out_dir.mkdir(parents=True, exist_ok=True)
    stored: list[dict[str, Any]] = []
    for number, (check, spec, result) in enumerate(zip(checks, expected_commands, results), 1):
        name = str(result.get("name") or check.get("name") or spec["argv"][0])
        log_path = out_dir / f"{number}-{_slug(name)}.log"
        _write_text_atomic(log_path, str(result.get("output") or ""))
        stored.append({"name": name, "cwd": spec["cwd"], "argv": spec["argv"], "code": "0", "log": str(log_path)})
    entry = {
        "status": "passed",
        "head_sha": head_sha,
        "tree_sha": tree_sha,
        "commands": expected_commands,
        "environment": dict(environment),
        "source": source,
        "source_run": source_run,
        "finished": wctx.utc_now(),
        "results": stored,
    }
    kept = [
        item for item in _load_entries(results_file)
        if not (
            item.get("head_sha") == head_sha
            and item.get("tree_sha") == tree_sha
            and item.get("commands") == expected_commands
            and item.get("environment") == environment
        )
    ]
    kept.append(entry)
    wctx.save_yaml_atomic(results_file, {"version": 1, "entries": kept})
    return entry


def _run_fresh_checks(
    folder: Path,
    checks: list[dict[str, Any]],
    *,
    logs_dir: Path,
    run_check: Callable[[Path, dict[str, Any]], dict[str, str]],
    first_failure: Callable[[str, str], str],
) -> tuple[list[dict[str, str]], str, str | None]:
    logs_dir.mkdir(exist_ok=True)
    results: list[dict[str, str]] = []
    for check in checks:
        scheme._check_stopping()
        results.append(run_check(folder, check))
        scheme._check_stopping()
    lines: list[str] = []
    for number, result in enumerate(results, 1):
        log = logs_dir / f"{number}-{_slug(result['name'])}.log"
        _write_text_atomic(log, result["output"])
        outcome = "passed" if result["code"] == "0" else "failed"
        lines.append(f"- {result['name']}: {outcome}, exit {result['code']}; {result['command']}; full output: {log}")
    section = "## Commands given to the run\n\n" + "\n".join(lines)
    failed = next((result for result in results if result["code"] != "0"), None)
    failure = (f"## First failure: {failed['name']}\n\n```\n{first_failure(failed['stdout'], failed['stderr'])}\n```"
               if failed else None)
    return results, section, failure


def _reuse_into_review(
    entry: dict[str, Any],
    checks: list[dict[str, Any]],
    *,
    logs_dir: Path,
) -> str | None:
    logs_dir.mkdir(exist_ok=True)
    short_head, short_tree = str(entry["head_sha"])[:10], str(entry["tree_sha"])[:10]
    source = str(entry["source"])
    finished = str(entry.get("finished") or "")
    when = f" ({finished})" if finished else ""
    lines: list[str] = []
    for number, (check, item) in enumerate(zip(checks, entry["results"]), 1):
        name = str(check.get("name") or check["argv"][0])
        cwd = str(check.get("cwd") or ".")
        cmd = f"`{shlex.join([str(a) for a in check['argv']])}` in `{cwd}`"
        log = logs_dir / f"{number}-{_slug(name)}.log"
        try:
            _copy_file_atomic(Path(item["log"]), log)
        except OSError:
            return None
        lines.append(f"- {name}: passed, exit 0 (reused from {source} on {short_head}); {cmd}; full output: {log}")
    header = (f"Reused passed results from `{source}`{when} on commit `{short_head}` (tree `{short_tree}`); "
              "not rerun in this checkout.")
    return "## Commands given to the run\n\n" + header + "\n\n" + "\n".join(lines)


def run_review_checks(
    run: scheme.Run,
    folder: Path,
    review: Mapping[str, Any],
    checks: list[dict[str, Any]],
    *,
    logs_dir: Path,
    run_check: Callable[[Path, dict[str, Any]], dict[str, str]],
    first_failure: Callable[[str, str], str],
) -> tuple[str, str | None, int, int, str | None]:
    results_opt = run.option("checks_results_file")
    can_share = bool(results_opt) and bool(run.option("for_develop")) and not run.option("pair_role")
    if not can_share:
        _results, section, failure = _run_fresh_checks(
            folder, checks, logs_dir=logs_dir, run_check=run_check, first_failure=first_failure
        )
        return section, failure, 0, len(checks), None

    clean = is_clean_tree(folder)
    identity = commit_identity(folder) if clean else None
    commit_ts = commit_timestamp(folder) if identity is not None else None
    expected_head = str(review.get("head") or "")
    env = review_environment_key(run)
    cmds = commands_key(checks)
    eligible = (
        clean
        and identity is not None
        and commit_ts is not None
        and bool(expected_head)
        and identity[0] == expected_head
        and env is not None
        and cmds is not None
    )
    if not eligible:
        _results, section, failure = _run_fresh_checks(
            folder, checks, logs_dir=logs_dir, run_check=run_check, first_failure=first_failure
        )
        return section, failure, 0, len(checks), None

    assert identity is not None and env is not None
    head_sha, tree_sha = identity
    results_file = Path(str(results_opt))
    with lock(results_file):
        entry = lookup(
            results_file, head_sha=head_sha, tree_sha=tree_sha, checks=checks, environment=env, commit_ts=commit_ts
        )
        if entry is not None:
            reused = _reuse_into_review(entry, checks, logs_dir=logs_dir)
            if reused is not None:
                return reused, None, len(checks), 0, str(entry["source"])
        results, section, failure = _run_fresh_checks(
            folder, checks, logs_dir=logs_dir, run_check=run_check, first_failure=first_failure
        )
        if (
            len(results) == len(checks)
            and all(item["code"] == "0" for item in results)
            and commit_identity(folder) == identity
        ):
            scheme._check_stopping()
            record(
                results_file,
                head_sha=head_sha,
                tree_sha=tree_sha,
                checks=checks,
                environment=env,
                source=f"{run.dir.name}/tests",
                source_run=str(run.dir),
                results=results,
            )
    return section, failure, 0, len(checks), None


def record_worktree_verify(
    results_file: Path,
    work: Path,
    *,
    identity: tuple[str, str] | None,
    commands: Sequence[Mapping[str, Any]],
    setup: Sequence[str] | None,
    source: str,
    source_run: str,
    results: Sequence[Mapping[str, Any]],
) -> bool:
    if identity is None or not commands:
        return False
    env = environment_key(setup=setup)
    if env is None or commands_key(commands) is None:
        return False
    if len(results) != len(commands) or not all(str(item.get("code")) == "0" for item in results):
        return False
    if commit_identity(work) != identity:
        return False
    with lock(results_file):
        scheme._check_stopping()
        if commit_identity(work) != identity:
            return False
        recorded = record(
            results_file,
            head_sha=identity[0],
            tree_sha=identity[1],
            checks=commands,
            environment=env,
            source=source,
            source_run=source_run,
            results=results,
        )
    return recorded is not None


def reuse_for_worktree(
    results_file: Path,
    work: Path,
    checks: Sequence[Mapping[str, Any]],
    *,
    setup: Sequence[str] | None = None,
) -> dict[str, Any] | None:
    if not checks or not is_clean_tree(work):
        return None
    identity = commit_identity(work)
    commit_ts = commit_timestamp(work) if identity is not None else None
    env = environment_key(setup=setup)
    if identity is None or commit_ts is None or env is None:
        return None
    with lock(results_file):
        return lookup(
            results_file, head_sha=identity[0], tree_sha=identity[1], checks=checks, environment=env, commit_ts=commit_ts
        )


def write_reused_verify_md(path: Path, label: str, entry: Mapping[str, Any]) -> None:
    short_head, short_tree = str(entry["head_sha"])[:10], str(entry["tree_sha"])[:10]
    source = str(entry["source"])
    finished = str(entry.get("finished") or "")
    when = f" ({finished})" if finished else ""
    parts = [
        f"# {label}",
        f"Reused passed results from `{source}`{when} on commit `{short_head}` (tree `{short_tree}`); not rerun.",
    ]
    for item in entry.get("results") or []:
        cmd = shlex.join([str(a) for a in item["argv"]])
        parts.append(f"## {item['name']}: exit 0 (reused from {source} on {short_head})\n\n"
                     f"`{cmd}` in `{item['cwd']}`\n\nFull output: {item['log']}")
    _write_text_atomic(path, "\n\n".join(parts) + "\n")
