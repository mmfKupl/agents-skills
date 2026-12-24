"""Shared results of contract checks across sibling nested reviews and settle on one commit.

A result is reused only when the tree is clean (no tracked/staged edits, no open merge, and no
untracked files apart from __pycache__), and the commit, tree, ordered command list, and
environment hash match an earlier complete passing run. Every entry records where it ran
(`checkout` or `worktree`): reviews reuse only `checkout` entries, while `settle` may reuse both.
Red, partial, interrupted, or unclear runs never reuse or record results.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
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
from typing import Any, Callable, Collection, Iterator, Mapping, Sequence

import yaml

import scheme
import stand_place
import steps_common as common
import workflow_context as wctx

VERIFY_RESULTS_FILE = "verified-checks.yaml"
VERIFY_OUTPUT_DIR = "verify-output"
ALLOWED_CHECK_KEYS = frozenset({"name", "cwd", "argv"})
ORIGIN_CHECKOUT = "checkout"
ORIGIN_WORKTREE = "worktree"
ALLOWED_ORIGINS = frozenset({ORIGIN_CHECKOUT, ORIGIN_WORKTREE})
LOCK_POLL_SECONDS = 0.05
IGNORED_ENV_VARS = frozenset({
    "PWD", "OLDPWD", "SHLVL", "_", "TMPDIR",
    "TERM", "TERM_PROGRAM", "TERM_PROGRAM_VERSION", "TERM_SESSION_ID",
    "COLORTERM", "TTY", "COLUMNS", "LINES", "WINDOWID",
    "ITERM_SESSION_ID", "WT_SESSION", "TMUX", "TMUX_PANE", "STY",
    "XDG_SESSION_ID", "SESSION_MANAGER", "SSH_TTY", "SSH_CONNECTION", "SSH_CLIENT",
    "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID",
})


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
    except (OSError, UnicodeError, yaml.YAMLError):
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


def _env_hash(env: Mapping[str, str]) -> str:
    digest = hashlib.sha256()
    for name in sorted(env):
        if name in IGNORED_ENV_VARS:
            continue
        digest.update(name.encode("utf-8", errors="surrogateescape"))
        digest.update(b"\0")
        digest.update(str(env[name]).encode("utf-8", errors="surrogateescape"))
        digest.update(b"\0")
    return digest.hexdigest()


def environment_key(
    *,
    stand_path: Path | None = None,
    stand_required: bool = False,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    ok_stand, stand_value = _stand_key(stand_path, required=stand_required)
    if not ok_stand:
        return None
    resolved_env = common.command_env() if env is None else env
    return {
        "env_hash": _env_hash(resolved_env),
        "stand": stand_value,
    }


def review_environment_key(run: scheme.Run) -> dict[str, Any] | None:
    stand_opt = run.option("stand_file")
    stand_path = Path(str(stand_opt)) if stand_opt else (run.dir / stand_place.STAND_FILE)
    return environment_key(stand_path=stand_path, stand_required=bool(stand_opt))


@contextlib.contextmanager
def _acquire_lock(results_file: Path) -> Iterator[OSError | None]:
    try:
        results_file.parent.mkdir(parents=True, exist_ok=True)
        lock_path = results_file.with_suffix(".lock")
        handle = lock_path.open("a+", encoding="utf-8")
    except OSError as error:
        yield error
        return
    acquired = False
    try:
        while True:
            scheme._check_stopping()
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                time.sleep(LOCK_POLL_SECONDS)
        scheme._check_stopping()
    except OSError as error:
        handle.close()
        yield error
        return
    except BaseException:
        if acquired:
            with contextlib.suppress(OSError):
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
        raise
    try:
        yield None
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


@contextlib.contextmanager
def lock(results_file: Path) -> Iterator[None]:
    with _acquire_lock(results_file) as error:
        if error is not None:
            raise error
        yield


def _key_digest(
    head_sha: str,
    tree_sha: str,
    commands: Sequence[Mapping[str, Any]],
    environment: Mapping[str, Any],
) -> str:
    payload = json.dumps(
        {"head_sha": head_sha, "tree_sha": tree_sha, "commands": list(commands), "environment": dict(environment)},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_state(results_file: Path) -> tuple[list[dict[str, Any]], list[str]]:
    if not results_file.is_file():
        return [], []
    try:
        data = yaml.safe_load(results_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return [], []
    if not isinstance(data, dict):
        return [], []
    raw_entries = data.get("entries")
    entries = [item for item in raw_entries if isinstance(item, dict)] if isinstance(raw_entries, list) else []
    raw_no_wait = data.get("no_wait")
    no_wait = [item for item in raw_no_wait if isinstance(item, str)] if isinstance(raw_no_wait, list) else []
    return entries, no_wait


def _save_state(results_file: Path, entries: list[dict[str, Any]], no_wait: list[str]) -> None:
    payload: dict[str, Any] = {"version": 1, "entries": entries}
    if no_wait:
        payload["no_wait"] = no_wait
    wctx.save_yaml_atomic(results_file, payload)


def _mark_no_wait(
    results_file: Path,
    *,
    head_sha: str,
    tree_sha: str,
    commands: Sequence[Mapping[str, Any]],
    environment: Mapping[str, Any],
) -> None:
    digest = _key_digest(head_sha, tree_sha, commands, environment)
    entries, no_wait = _load_state(results_file)
    if digest not in no_wait:
        no_wait.append(digest)
        _save_state(results_file, entries, no_wait)


def _has_no_wait(
    results_file: Path,
    *,
    head_sha: str,
    tree_sha: str,
    commands: Sequence[Mapping[str, Any]],
    environment: Mapping[str, Any],
) -> bool:
    digest = _key_digest(head_sha, tree_sha, commands, environment)
    _entries, no_wait = _load_state(results_file)
    return digest in no_wait


def lookup(
    results_file: Path,
    *,
    head_sha: str,
    tree_sha: str,
    checks: Sequence[Mapping[str, Any]],
    environment: Mapping[str, Any],
    allowed_origins: Collection[str],
    commit_ts: int | None = None,
) -> dict[str, Any] | None:
    expected_commands = commands_key(checks)
    valid_origins = set(allowed_origins) & ALLOWED_ORIGINS
    if not head_sha or not tree_sha or expected_commands is None or not valid_origins:
        return None
    entries, _no_wait = _load_state(results_file)
    for entry in reversed(entries):
        if entry.get("status") != "passed":
            continue
        if entry.get("origin") not in valid_origins:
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
    origin: str,
    source: str,
    results: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    expected_commands = commands_key(checks)
    if (
        not head_sha
        or not tree_sha
        or origin not in ALLOWED_ORIGINS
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
        "origin": origin,
        "head_sha": head_sha,
        "tree_sha": tree_sha,
        "commands": expected_commands,
        "environment": dict(environment),
        "source": source,
        "finished": wctx.utc_now(),
        "results": stored,
    }
    entries, no_wait = _load_state(results_file)
    kept = [
        item for item in entries
        if not (
            item.get("head_sha") == head_sha
            and item.get("tree_sha") == tree_sha
            and item.get("commands") == expected_commands
            and item.get("environment") == environment
            and item.get("origin") == origin
        )
    ]
    kept.append(entry)
    if origin == ORIGIN_CHECKOUT:
        digest = _key_digest(head_sha, tree_sha, expected_commands, environment)
        no_wait = [item for item in no_wait if item != digest]
    _save_state(results_file, kept, no_wait)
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

    assert identity is not None and env is not None and cmds is not None
    head_sha, tree_sha = identity
    results_file = Path(str(results_opt))
    run_outside_lock = False
    with _acquire_lock(results_file) as lock_error:
        if lock_error is not None:
            run.warn([f"could not lock shared check results at {results_file} ({lock_error}); results were not shared"])
            _results, section, failure = _run_fresh_checks(
                folder, checks, logs_dir=logs_dir, run_check=run_check, first_failure=first_failure
            )
            return section, failure, 0, len(checks), None
        entry = lookup(
            results_file,
            head_sha=head_sha,
            tree_sha=tree_sha,
            checks=checks,
            environment=env,
            allowed_origins=(ORIGIN_CHECKOUT,),
            commit_ts=commit_ts,
        )
        if entry is not None:
            reused = _reuse_into_review(entry, checks, logs_dir=logs_dir)
            if reused is not None:
                return reused, None, len(checks), 0, str(entry["source"])
        if _has_no_wait(results_file, head_sha=head_sha, tree_sha=tree_sha, commands=cmds, environment=env):
            run_outside_lock = True
        else:
            results, section, failure = _run_fresh_checks(
                folder, checks, logs_dir=logs_dir, run_check=run_check, first_failure=first_failure
            )
            same_commit = commit_identity(folder) == identity
            if len(results) == len(checks) and all(item["code"] == "0" for item in results) and same_commit:
                scheme._check_stopping()
                try:
                    record(
                        results_file,
                        head_sha=head_sha,
                        tree_sha=tree_sha,
                        checks=checks,
                        environment=env,
                        origin=ORIGIN_CHECKOUT,
                        source=f"{run.dir.name}/tests",
                        results=results,
                    )
                except OSError as error:
                    run.warn([f"could not save shared check results to {results_file} ({error}); results were not shared"])
            elif same_commit and any(item["code"] != "0" for item in results):
                try:
                    _mark_no_wait(results_file, head_sha=head_sha, tree_sha=tree_sha, commands=cmds, environment=env)
                except OSError as error:
                    run.warn([f"could not update shared check state in {results_file} ({error})"])
            return section, failure, 0, len(checks), None

    assert run_outside_lock
    results, section, failure = _run_fresh_checks(
        folder, checks, logs_dir=logs_dir, run_check=run_check, first_failure=first_failure
    )
    if (
        len(results) == len(checks)
        and all(item["code"] == "0" for item in results)
        and commit_identity(folder) == identity
    ):
        scheme._check_stopping()
        with _acquire_lock(results_file) as lock_error:
            if lock_error is not None:
                run.warn([f"could not save shared check results to {results_file} ({lock_error}); results were not shared"])
            else:
                scheme._check_stopping()
                if commit_identity(folder) == identity:
                    try:
                        record(
                            results_file,
                            head_sha=head_sha,
                            tree_sha=tree_sha,
                            checks=checks,
                            environment=env,
                            origin=ORIGIN_CHECKOUT,
                            source=f"{run.dir.name}/tests",
                            results=results,
                        )
                    except OSError as error:
                        run.warn([f"could not save shared check results to {results_file} ({error}); results were not shared"])
    return section, failure, 0, len(checks), None


def record_worktree_verify(
    results_file: Path,
    work: Path,
    *,
    identity: tuple[str, str] | None,
    commands: Sequence[Mapping[str, Any]],
    source: str,
    results: Sequence[Mapping[str, Any]],
    run: scheme.Run | None = None,
) -> bool:
    if identity is None or not commands:
        return False
    env = environment_key()
    if env is None or commands_key(commands) is None:
        return False
    if len(results) != len(commands) or not all(str(item.get("code")) == "0" for item in results):
        return False
    if not is_clean_tree(work) or commit_identity(work) != identity:
        return False
    with _acquire_lock(results_file) as lock_error:
        if lock_error is not None:
            if run is not None:
                run.warn([f"could not save shared check results to {results_file} ({lock_error}); results were not shared"])
            return False
        scheme._check_stopping()
        if not is_clean_tree(work) or commit_identity(work) != identity:
            return False
        try:
            recorded = record(
                results_file,
                head_sha=identity[0],
                tree_sha=identity[1],
                checks=commands,
                environment=env,
                origin=ORIGIN_WORKTREE,
                source=source,
                results=results,
            )
        except OSError as error:
            if run is not None:
                run.warn([f"could not save shared check results to {results_file} ({error}); results were not shared"])
            return False
    return recorded is not None


def reuse_for_worktree(
    results_file: Path,
    work: Path,
    checks: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    if not checks or not is_clean_tree(work):
        return None
    identity = commit_identity(work)
    commit_ts = commit_timestamp(work) if identity is not None else None
    env = environment_key()
    if identity is None or commit_ts is None or env is None:
        return None
    with _acquire_lock(results_file) as lock_error:
        if lock_error is not None:
            return None
        return lookup(
            results_file,
            head_sha=identity[0],
            tree_sha=identity[1],
            checks=checks,
            environment=env,
            allowed_origins=(ORIGIN_CHECKOUT, ORIGIN_WORKTREE),
            commit_ts=commit_ts,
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
