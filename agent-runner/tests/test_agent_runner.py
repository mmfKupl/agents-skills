from __future__ import annotations

import contextlib
import hashlib
import fnmatch
import json
import shutil
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_runner as runner
import cli_supervisor
import compaction
import review_access
import vendor_claude
import vendor_codex
import vendor_gemini


def worker_output(status: str = "completed", **updates: object) -> dict[str, object]:
    value: dict[str, object] = {
        "status": status,
        "summary": "summary",
        "report": "report",
        "completed": ["done"],
        "remaining": [],
        "changed_files": [],
        "artifacts": [],
        "validation": [
            {"command": "python -m unittest", "status": "passed", "summary": "ok"}
        ],
        "warnings": [],
        "questions": [],
    }
    value.update(updates)
    return value


FAKE_CLAUDE = """#!{python}
import json, os, signal, sys, time
from pathlib import Path

time.sleep(float(os.environ.get("FAKE_CLAUDE_DELAY", "0")))
servers = Path(sys.argv[sys.argv.index("--mcp-config") + 1]) if "--mcp-config" in sys.argv else None
Path(os.environ["FAKE_CLAUDE_LOG"]).write_text(json.dumps(
    {{"argv": sys.argv[1:], "stdin": sys.stdin.readline(), "cwd": os.getcwd(),
      "mcp_config": json.loads(servers.read_text()) if servers else None,
      "mcp_modes": [oct(servers.stat().st_mode & 0o777), oct(servers.parent.stat().st_mode & 0o777)] if servers else None,
      "no_refusal_fallback": os.environ.get("CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK"),
      "runner_job": os.environ.get("AGENT_RUNNER_JOB")}}
))
if os.environ.get("FAKE_CLAUDE_WAIT"):
    ready = Path(os.environ["FAKE_CLAUDE_WAIT"])

    def stop(signum, _frame):
        ready.with_suffix(".signal").write_text(signal.Signals(signum).name)
        sys.exit(130)

    signal.signal(signal.SIGINT, stop)
    ready.write_text("ready")
    while True:
        time.sleep(0.05)
sys.stdout.write(os.environ.get("FAKE_CLAUDE_RESPONSE", ""))
"""


def claude_response(output: object = None, **updates: object) -> dict[str, object]:
    value: dict[str, object] = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": "session-1",
        "result": "",
        "structured_output": worker_output() if output is None else output,
        "usage": {
            "input_tokens": 4,
            "cache_creation_input_tokens": 10,
            "cache_read_input_tokens": 100,
            "output_tokens": 20,
            "output_tokens_details": {"thinking_tokens": 5},
        },
        "modelUsage": {"claude-opus-5-6": {"contextWindow": 1000000}},
    }
    value.update(updates)
    return value


class RunnerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.cli_dir = self.root / "bin"
        self.cli_dir.mkdir()
        self.claude_bin = self.cli_dir / "claude"
        self.claude_bin.write_text(FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
        self.claude_bin.chmod(0o755)
        self.log = self.root / "claude-call.json"
        self.home = self.root / "home"
        self.home.mkdir()
        env_patch = mock.patch.dict(os.environ, {
            "PATH": f"{self.cli_dir}{os.pathsep}{os.environ.get('PATH', '')}", "FAKE_CLAUDE_LOG": str(self.log),
            "HOME": str(self.home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        for name in ("AGENT_RUNNER_CLAUDE_BIN", "CLAUDE_CONFIG_DIR", "ANTIGRAVITY_APP_DATA_DIR", "AGENT_RUNNER_TRACKER_MCP"):
            os.environ.pop(name, None)

    def tracker_config(self, entry: dict[str, object]) -> None:
        (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {"linear": entry, "other": {"url": "x"}}}))

    def tearDown(self) -> None:
        self.temp.cleanup()

    def task_value(self, **updates: object) -> dict[str, object]:
        value: dict[str, object] = {
            "kind": "agent-task",
            "schema_version": 2,
            "job": {"id": "job-1", "prompt": "Do one focused thing."},
            "workspace": {"cwd": str(self.workspace)},
            "agent": {"model": "claude-opus-5-6", "reasoning_effort": "high"},
            "permissions": {
                "sandbox_mode": "read_only",
                "approval_policy": "never",
                "network_access": False,
            },
            "supervision": {
                "context": {
                    "soft_limit_tokens": 60,
                    "hard_limit_tokens": 70,
                    "checkpoint_grace_seconds": 1,
                },
                "max_attempts": 2,
            },
        }
        value.update(updates)
        return value

    def write_task(self, value: dict[str, object] | None = None, name: str = "task.yaml") -> Path:
        path = self.root / name
        path.write_text(yaml.safe_dump(value or self.task_value(), sort_keys=False), encoding="utf-8")
        return path

    def run_claude(self, response: object, task: dict[str, object] | None = None, **kwargs: object):
        path = self.write_task(task)
        payload = response if isinstance(response, str) else json.dumps(response)
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_RESPONSE": payload}):
            invocation = runner.run_invocation(str(path), **kwargs)
        result = yaml.safe_load(invocation.path.read_text(encoding="utf-8"))
        call = json.loads(self.log.read_text()) if self.log.exists() else None
        return invocation, result, call


class ValidationTests(RunnerTestCase):
    def test_a_model_the_runner_does_not_support_is_rejected(self) -> None:
        value = self.task_value(agent={"model": "gpt-6-sol", "reasoning_effort": "high"})
        with self.assertRaisesRegex(runner.TaskValidationError, "not a model the runner supports: gpt-6-sol"):
            runner.parse_task(yaml.safe_dump(value).encode(), self.root / "task.yaml")

    def test_tracker_access_is_none_or_read_only_and_only_on_a_read_only_job(self) -> None:
        for permissions, message in (
            ({"sandbox_mode": "read_only", "tracker_access": "read_write"}, "must be none or read_only"),
            ({"sandbox_mode": "workspace_write", "tracker_access": "read_only"}, "needs sandbox_mode=read_only"),
        ):
            value = self.task_value()
            value["permissions"].update(permissions)  # type: ignore[union-attr]
            with self.subTest(permissions=permissions), self.assertRaisesRegex(runner.TaskValidationError, message):
                runner.parse_task(yaml.safe_dump(value).encode(), self.root / "task.yaml")

    def test_valid_task_and_duplicate_keys(self) -> None:
        path = self.write_task()
        parsed = runner.parse_task(path.read_bytes(), path)
        self.assertEqual(parsed["kind"], "agent-task")
        with self.assertRaisesRegex(runner.TaskValidationError, "duplicate YAML key"):
            runner.parse_task(b"kind: one\nkind: two\n", path)

    def test_supported_context_threshold_pairs(self) -> None:
        for soft, hard in (
            (155_000, 180_000),
            (210_000, 240_000),
            (350_000, 400_000),
        ):
            value = self.task_value()
            value["supervision"]["context"].update(  # type: ignore[index,union-attr]
                {"soft_limit_tokens": soft, "hard_limit_tokens": hard}
            )
            with self.subTest(soft=soft, hard=hard):
                parsed = runner.parse_task(
                    yaml.safe_dump(value).encode(), self.root / "task.yaml"
                )
                self.assertEqual(
                    parsed["supervision"]["context"]["hard_limit_tokens"], hard
                )

    def test_unknown_keys_are_rejected_at_each_level(self) -> None:
        cases = []
        root = self.task_value()
        root["extra"] = True
        cases.append(root)
        nested = self.task_value()
        nested["agent"]["extra"] = True  # type: ignore[index]
        cases.append(nested)
        context = self.task_value()
        context["supervision"]["context"]["extra"] = True  # type: ignore[index]
        cases.append(context)
        removed_timeout = self.task_value()
        removed_timeout["supervision"]["timeout_seconds"] = 5  # type: ignore[index]
        cases.append(removed_timeout)
        for value in cases:
            with self.subTest(value=value):
                raw = yaml.safe_dump(value).encode()
                with self.assertRaisesRegex(runner.TaskValidationError, "unknown"):
                    runner.parse_task(raw, self.root / "task.yaml")

    def test_invariants_and_types_are_strict(self) -> None:
        mutations = [
            (lambda value: value.__setitem__("schema_version", True), "schema_version"),
            (lambda value: value.__setitem__("schema_version", 1.0), "schema_version"),
            (lambda value: value.__setitem__("schema_version", 1), "schema_version"),
            (
                lambda value: value["workspace"].__setitem__("cwd", "relative"),  # type: ignore[union-attr]
                "absolute",
            ),
            (
                lambda value: value["workspace"].__setitem__("read_dirs", "/tmp"),  # type: ignore[union-attr]
                "read_dirs must be a list",
            ),
            (
                lambda value: value["workspace"].__setitem__("read_dirs", ["relative"]),  # type: ignore[union-attr]
                "absolute existing directory",
            ),
            (
                lambda value: value["workspace"].__setitem__("read_dirs", ["/nonexistent-dir"]),  # type: ignore[union-attr]
                "absolute existing directory",
            ),
            (
                lambda value: value["permissions"].__setitem__("approval_policy", "on_request"),  # type: ignore[union-attr]
                "never",
            ),
            (
                lambda value: value["supervision"]["context"].__setitem__("hard_limit_tokens", 60),  # type: ignore[index,union-attr]
                "0 < soft < hard",
            ),
            (
                lambda value: value["supervision"]["context"].__setitem__("soft_limit_tokens", 65),  # type: ignore[index,union-attr]
                "10% to 15%",
            ),
            (
                lambda value: value["supervision"]["context"].__setitem__("hard_limit_tokens", 70.0),  # type: ignore[index,union-attr]
                "positive integer",
            ),
            (
                lambda value: value["supervision"].__setitem__("max_attempts", True),  # type: ignore[union-attr]
                "positive integer",
            ),
        ]
        for mutation, expected in mutations:
            value = self.task_value()
            mutation(value)
            with self.subTest(expected=expected):
                with self.assertRaisesRegex(runner.TaskValidationError, expected):
                    runner.parse_task(yaml.safe_dump(value).encode(), self.root / "task.yaml")

    def test_unsupported_network_combinations_are_rejected(self) -> None:
        for sandbox, network in (
            ("read_only", True),
            ("workspace_write", True),
            ("danger_full_access", False),
        ):
            value = self.task_value()
            value["permissions"].update(  # type: ignore[union-attr]
                {"sandbox_mode": sandbox, "network_access": network}
            )
            with self.subTest(sandbox=sandbox):
                with self.assertRaises(runner.TaskValidationError):
                    runner.parse_task(yaml.safe_dump(value).encode(), self.root / "task.yaml")

    def test_worker_output_is_universal_and_strict(self) -> None:
        self.assertEqual(runner.validate_worker_output(worker_output())["status"], "completed")
        invalid = worker_output()
        invalid["surprise"] = []
        with self.assertRaisesRegex(runner.TaskValidationError, "unknown"):
            runner.validate_worker_output(invalid)
        invalid_validation = worker_output(validation=[{"command": "x", "status": "ok"}])
        with self.assertRaisesRegex(runner.TaskValidationError, "missing"):
            runner.validate_worker_output(invalid_validation)

    def test_job_output_schema_adds_a_required_result(self) -> None:
        own = {"type": "object", "properties": {"verdict": {"type": "string"}}}
        schema = runner.worker_schema(own)
        self.assertIn("result", schema["required"])
        self.assertEqual(schema["properties"]["result"], {"anyOf": [own, {"type": "null"}]})
        self.assertNotIn("result", runner.WORKER_OUTPUT_SCHEMA["required"])
        with_result = worker_output(result={"verdict": "confirmed"})
        self.assertEqual(runner.validate_worker_output(with_result, own)["result"]["verdict"], "confirmed")
        with self.assertRaisesRegex(runner.TaskValidationError, "missing"):
            runner.validate_worker_output(worker_output(), own)
        with self.assertRaisesRegex(runner.TaskValidationError, "must be an object"):
            runner.validate_worker_output(worker_output(result=[]), own)

    def test_a_result_is_checked_against_the_whole_schema_unless_it_is_a_checkpoint(self) -> None:
        own = {"type": "object", "additionalProperties": False, "required": ["claims"], "properties": {"claims": {
            "type": "array", "items": {"type": "object", "required": ["title", "severity"], "properties": {
                "title": {"type": "string"}, "severity": {"enum": ["P1", "P2"]},
                "line": {"anyOf": [{"type": "integer"}, {"type": "null"}]}, "tags": {"type": ["array", "null"]}}}}}}
        claim = {"title": "drops the value", "severity": "P2", "line": None, "tags": None}
        self.assertEqual(runner.validate_worker_output(worker_output(result={"claims": [claim]}), own)["result"],
                         {"claims": [claim]})
        for wrong, words in (
            ({"checkpoint_findings": []}, "result misses claims"),
            ({"claims": [], "extra": 1}, "result has unknown extra"),
            ({"claims": [{"title": "x"}]}, r"result.claims\[0\] misses severity"),
            ({"claims": [{**claim, "severity": "P9"}]}, r"result.claims\[0\].severity must be one of P1, P2"),
            ({"claims": [{**claim, "line": "3"}]}, r"result.claims\[0\].line must be of type integer"),
            ({"claims": [{**claim, "tags": "x"}]}, r"result.claims\[0\].tags must be of type array or null"),
            ({"claims": [{**claim, "title": 3}]}, r"result.claims\[0\].title must be of type string"),
        ):
            with self.subTest(wrong=wrong):
                for status in ("completed", "blocked"):
                    with self.assertRaisesRegex(runner.TaskValidationError, words):
                        runner.validate_worker_output(worker_output(status=status, result=wrong), own)
                self.assertEqual(runner.validate_worker_output(worker_output("checkpoint", result=wrong), own)["result"], wrong)

    def test_only_a_completed_output_needs_a_result(self) -> None:
        own = {"type": "object", "properties": {"verdict": {"type": "string"}}}
        for status in ("checkpoint", "blocked"):
            with self.subTest(status=status):
                self.assertIsNone(runner.validate_worker_output(worker_output(status=status, result=None), own)["result"])
                with self.assertRaisesRegex(runner.TaskValidationError, "must be an object"):
                    runner.validate_worker_output(worker_output(status=status, result=[]), own)
        with self.assertRaisesRegex(runner.TaskValidationError, "must be an object"):
            runner.validate_worker_output(worker_output(result=None), own)
        value = self.task_value()
        value["job"]["output_schema"] = own  # type: ignore[index]
        parsed = runner.parse_task(yaml.safe_dump(value).encode(), self.root / "task.yaml")
        self.assertEqual(parsed["job"]["output_schema"], own)


class ResultTests(RunnerTestCase):
    def test_task_hash_nonmutation_unique_results_and_early_running(self) -> None:
        path = self.write_task()
        original = path.read_bytes()
        written: list[tuple[str, bool]] = []
        original_write = runner.AtomicResultWriter.write

        def recording_write(writer: runner.AtomicResultWriter, result: dict[str, object]) -> None:
            written.append((result["execution"]["status"], self.log.exists()))  # type: ignore[index]
            original_write(writer, result)  # type: ignore[arg-type]

        with mock.patch.object(runner.AtomicResultWriter, "write", new=recording_write):
            first, first_result, _ = self.run_claude(claude_response())
        second, _, _ = self.run_claude(claude_response())
        self.assertNotEqual(first.path, second.path)
        # The result says the job runs before the CLI starts.
        self.assertEqual(written[0], ("running", False))
        self.assertEqual(written[-1][0], "completed")
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(first_result["task"]["sha256"], hashlib.sha256(original).hexdigest())
        self.assertFalse(list((self.root / "results").glob(".*.tmp")))

    def test_invalid_task_still_has_structurally_valid_result(self) -> None:
        path = self.write_task({"kind": "wrong"})
        invocation = runner.run_invocation(str(path))
        result = yaml.safe_load(invocation.path.read_text())
        self.assertEqual(invocation.status, "invalid_task")
        self.assertEqual(result["kind"], "agent-result")
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["execution"]["status"], "invalid_task")
        self.assertIsNotNone(result["execution"]["finished_at"])
        self.assertFalse(self.log.exists())


class LockAndCliTests(RunnerTestCase):
    def wait_for_path(self, path: Path, process: subprocess.Popen[str]) -> None:
        deadline = time.monotonic() + 5
        while not path.exists() and time.monotonic() < deadline:
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                self.fail(f"fixture exited early: {stdout=} {stderr=}")
            time.sleep(0.01)
        self.assertTrue(path.exists(), f"fixture did not create {path}")

    def test_subprocess_sigterm_finalizes_result(self) -> None:
        path = self.write_task()
        ready = self.root / "signal-ready"
        process = subprocess.Popen(
            [sys.executable, str(Path(runner.__file__).resolve()), str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, "FAKE_CLAUDE_WAIT": str(ready)},
        )
        try:
            self.wait_for_path(ready, process)
            process.terminate()
            stdout, stderr = process.communicate(timeout=10)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        self.assertEqual(process.returncode, 0, stderr)
        result_path = Path(stdout.strip())
        result = yaml.safe_load(result_path.read_text())
        self.assertEqual(result["execution"]["status"], "interrupted")
        self.assertIsNotNone(result["execution"]["finished_at"])
        self.assertEqual(result["error"]["type"], "signal")

    def test_cross_process_write_lock_contention_finalizes_result(self) -> None:
        task = self.task_value()
        task["permissions"].update(  # type: ignore[union-attr]
            {"sandbox_mode": "workspace_write", "network_access": False}
        )
        path = self.write_task(task)
        ready = self.root / "lock-ready"
        release = self.root / "lock-release"
        fixture = Path(__file__).with_name("subprocess_fixture.py")
        holder = subprocess.Popen(
            [
                sys.executable,
                str(fixture),
                str(self.workspace),
                str(ready),
                str(release),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            self.wait_for_path(ready, holder)
            completed = subprocess.run(
                [sys.executable, str(Path(runner.__file__).resolve()), str(path)],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
        finally:
            release.write_text("release\n", encoding="utf-8")
            holder_stdout, holder_stderr = holder.communicate(timeout=5)
        self.assertEqual(holder.returncode, 0, f"{holder_stdout=} {holder_stderr=}")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = yaml.safe_load(Path(completed.stdout.strip()).read_text())
        self.assertEqual(result["execution"]["status"], "worktree_locked")

    def test_write_lock_contention_never_starts_the_cli(self) -> None:
        task = self.task_value()
        task["permissions"].update(  # type: ignore[union-attr]
            {"sandbox_mode": "workspace_write", "network_access": False}
        )
        held = runner.WorktreeLock(str(self.workspace))
        self.assertTrue(held.acquire())
        try:
            invocation, _, call = self.run_claude(claude_response(), task)
        finally:
            held.release()
        self.assertEqual(invocation.status, "worktree_locked")
        self.assertIsNone(call)
        self.assertFalse((self.workspace / "run.yaml").exists())

    def test_read_only_does_not_acquire_lock(self) -> None:
        with mock.patch.object(runner.WorktreeLock, "acquire", side_effect=AssertionError("lock")):
            invocation, _, _ = self.run_claude(claude_response())
        self.assertEqual(invocation.status, "completed")

    def test_cli_invalid_task_prints_only_absolute_result_path(self) -> None:
        path = self.write_task({"kind": "wrong"})
        completed = subprocess.run(
            [sys.executable, str(Path(runner.__file__).resolve()), str(path)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0)
        stdout_lines = completed.stdout.splitlines()
        self.assertEqual(len(stdout_lines), 1)
        result_path = Path(stdout_lines[0])
        self.assertTrue(result_path.is_absolute())
        self.assertEqual(yaml.safe_load(result_path.read_text())["execution"]["status"], "invalid_task")
        self.assertEqual(completed.stderr, "")


class ClaudeEngineTests(RunnerTestCase):
    def claude_task(self, sandbox_mode: str = "read_only") -> dict[str, object]:
        return self.task_value(
            permissions={
                "sandbox_mode": sandbox_mode,
                "approval_policy": "never",
                "network_access": sandbox_mode == "danger_full_access",
            },
        )

    @staticmethod
    def option(argv: list[str], name: str) -> str:
        return argv[argv.index(name) + 1]

    def test_read_only_job_runs_sandboxed_headless_claude(self) -> None:
        invocation, result, call = self.run_claude(claude_response())
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(result["outcome"], worker_output())
        argv = call["argv"]
        self.assertEqual(argv[0], "-p")
        self.assertEqual(self.option(argv, "--model"), "claude-opus-5-6")
        self.assertEqual(self.option(argv, "--effort"), "high")
        self.assertEqual(self.option(argv, "--tools"), "Read,Grep,Glob,Bash")
        self.assertEqual(self.option(argv, "--permission-mode"), "default")
        self.assertEqual(self.option(argv, "--permission-prompts"), "none")
        self.assertEqual(json.loads(self.option(argv, "--json-schema")), runner.WORKER_OUTPUT_SCHEMA)
        self.assertIn("Do not create subagents", self.option(argv, "--append-system-prompt"))
        self.assertIn("without `$?`", self.option(argv, "--append-system-prompt"))
        self.assertIn("--strict-mcp-config", argv)
        self.assertNotIn("--no-session-persistence", argv)
        self.assertIn("--disable-slash-commands", argv)
        self.assertEqual(call["runner_job"], "1")
        sandbox = json.loads(self.option(argv, "--settings"))["sandbox"]
        self.assertEqual(sandbox["filesystem"], {"denyWrite": [str(self.workspace.resolve())]})
        permissions = json.loads(self.option(argv, "--settings"))["permissions"]
        self.assertEqual(permissions["allow"], ["Bash(helm template:*)", "Bash(awk:*)", "Bash(sed -n:*)",
                                                "Bash(git archive:*)", "Bash(gh api:*)"])
        self.assertIn("Bash(gh api -X*)", permissions["deny"])
        self.assertIn("Bash(gh api * --method*)", permissions["deny"])
        self.assertIn("Bash(gh api * -f*)", permissions["deny"])
        self.assertTrue(sandbox["failIfUnavailable"])
        self.assertFalse(sandbox["allowUnsandboxedCommands"])
        self.assertTrue(sandbox["autoAllowBashIfSandboxed"])
        self.assertIn("Do one focused thing", call["stdin"])
        self.assertEqual(Path(call["cwd"]).resolve(), self.workspace.resolve())
        self.assertEqual(result["runner"]["claude_bin"], str(self.claude_bin.resolve()))
        self.assertIn("claude", result["effective_configuration"])
        self.assertNotIn("sdk", result["effective_configuration"])
        self.assertEqual(result["attempts"][0]["thread_id"], "session-1")
        self.assertEqual(result["attempts"][0]["token_usage"]["model_context_window"], 1000000)
        self.assertEqual(result["usage"], {
            "input_tokens": 114,
            "cached_input_tokens": 100,
            "cache_write_input_tokens": 10,
            "output_tokens": 20,
            "reasoning_output_tokens": 5,
            "total_tokens": 134,
        })

    def test_write_and_full_access_mappings(self) -> None:
        _, _, call = self.run_claude(claude_response(), self.claude_task("workspace_write"))
        argv = call["argv"]
        self.assertEqual(self.option(argv, "--permission-mode"), "acceptEdits")
        self.assertIn("Edit", self.option(argv, "--tools").split(","))
        self.assertNotIn("WebFetch", self.option(argv, "--tools").split(","))
        sandbox = json.loads(self.option(argv, "--settings"))["sandbox"]
        self.assertEqual(sandbox["network"], {"allowAllUnixSockets": True})
        filesystem = sandbox["filesystem"]
        self.assertIn(str(Path(tempfile.gettempdir()).resolve()), filesystem["allowWrite"])
        self.assertIn(str(self.root.resolve()), filesystem["denyWrite"])
        self.assertTrue(set(filesystem["denyRead"]) <= set(filesystem["denyWrite"]))
        scratch = self.option(argv, "--add-dir")
        self.assertIn(f"write a script in\n{scratch}", self.option(argv, "--append-system-prompt"))
        self.assertFalse(Path(scratch).exists())

        _, _, call = self.run_claude(claude_response(), self.claude_task("read_only"))
        self.assertNotIn("--add-dir", call["argv"])

        evidence = self.root / "evidence"
        evidence.mkdir()
        task = self.claude_task("read_only")
        task["workspace"]["read_dirs"] = [str(evidence)]  # type: ignore[index]
        _, _, call = self.run_claude(claude_response(), task)
        self.assertEqual(self.option(call["argv"], "--add-dir"), str(evidence))

        _, _, call = self.run_claude(claude_response(), self.claude_task("danger_full_access"))
        argv = call["argv"]
        self.assertEqual(self.option(argv, "--permission-mode"), "bypassPermissions")
        self.assertIn("WebFetch", self.option(argv, "--tools").split(","))
        self.assertNotIn("--settings", argv)

    def test_only_a_tracker_reader_gets_the_tracker_server_and_its_read_rules(self) -> None:
        entry = {"type": "http", "url": "https://mcp.example/mcp"}
        self.tracker_config(entry)
        reader = self.claude_task("read_only")
        reader["permissions"]["tracker_access"] = "read_only"  # type: ignore[index]
        invocation, result, call = self.run_claude(claude_response(), reader)
        self.assertEqual(invocation.status, "completed")
        argv = call["argv"]
        self.assertIn("--strict-mcp-config", argv)
        self.assertEqual(call["mcp_config"], {"mcpServers": {"linear": entry}})
        self.assertEqual(call["mcp_modes"], ["0o600", "0o700"])
        self.assertFalse(Path(self.option(argv, "--mcp-config")).exists())
        self.assertEqual(self.option(argv, "--tools"), "Read,Grep,Glob,Bash,ToolSearch")
        permissions = json.loads(self.option(argv, "--settings"))["permissions"]
        self.assertEqual(permissions["allow"][:3], ["ToolSearch", "mcp__linear__get_*", "mcp__linear__list_*"])
        self.assertIn("mcp__linear__whoami", permissions["allow"])
        # An allow rule from the user's or the project's settings never opens a write: deny wins.
        self.assertEqual(permissions["deny"][:3], ["mcp__linear__*diff*", "mcp__linear__*Diff*", "mcp__linear__save*"])
        self.assertEqual(len(permissions["deny"]), 2 + len(vendor_claude.LINEAR_WRITES) + len(vendor_claude.READER_DENY))
        self.assertIn("Bash(helm template:*)", permissions["allow"])
        self.assertEqual(result["effective_configuration"]["claude"]["tracker"], "linear")

        # A worker, a verifier and a project check are built with tracker_access none.
        for sandbox_mode in ("read_only", "workspace_write"):
            task = self.claude_task(sandbox_mode)
            task["permissions"]["tracker_access"] = "none"  # type: ignore[index]
            _, _, call = self.run_claude(claude_response(), task)
            with self.subTest(sandbox_mode=sandbox_mode):
                self.assertNotIn("--mcp-config", call["argv"])
                self.assertNotIn("ToolSearch", self.option(call["argv"], "--tools"))
                permissions = json.loads(self.option(call["argv"], "--settings")).get("permissions", {"allow": []})
                self.assertFalse([rule for rule in permissions["allow"] if rule.startswith("mcp__")])

        # The server name comes from the environment, and the synced plugin's file serves when ~/.claude.json has none.
        (self.home / ".claude.json").unlink()
        plugin = self.home / ".claude" / "plugins" / "synced" / "tracker" / ".mcp.json"
        plugin.parent.mkdir(parents=True)
        plugin.write_text(json.dumps({"issues": entry}))
        with mock.patch.dict(os.environ, {"AGENT_RUNNER_TRACKER_MCP": "issues"}):
            _, _, call = self.run_claude(claude_response(), reader)
        self.assertEqual(call["mcp_config"], {"mcpServers": {"issues": entry}})
        self.assertIn("mcp__issues__whoami", json.loads(self.option(call["argv"], "--settings"))["permissions"]["allow"])

    def test_the_rules_know_both_namings_of_the_trackers_tools(self) -> None:
        reads = ("get_issue", "RetrieveEntities", "SearchEntities", "QueryIssueActivity", "ListIssues")
        writes = ("save_issue", "CreateIssue", "PostComment", "UpdateIssue", "BulkUpdateIssue", "MergePullRequest",
                  "SetReminder", "RunAutomation", "GetPullRequestDiff")
        rules = vendor_claude._tracker_permissions("linear")
        matches = lambda tool, kind: any(fnmatch.fnmatchcase(f"mcp__linear__{tool}", rule) for rule in rules[kind])
        with mock.patch.object(vendor_gemini, "_tracker_tools", return_value=[*reads, *writes]):
            self.assertEqual(vendor_gemini._tracker_writes("linear"), [f"mcp(linear/{tool})" for tool in writes])
        for tool in reads:
            self.assertTrue(matches(tool, "allow") and not matches(tool, "deny"), tool)
        for tool in writes:
            self.assertTrue(matches(tool, "deny"), tool)

    def test_a_tracker_entry_with_its_own_credential_is_never_copied(self) -> None:
        reader = self.claude_task("read_only")
        reader["permissions"]["tracker_access"] = "read_only"  # type: ignore[index]
        entries = (
            {"type": "http", "url": "https://mcp.example/mcp", "headers": {"Authorization": "x"}},
            {"type": "http", "url": "https://mcp.example/mcp", "env": {"TOKEN": "x"}},
            {"type": "http", "url": "https://mcp.example/mcp", "oauth": {"clientSecret": "x"}},
            {"type": "http", "url": "https://user:token@mcp.example/mcp"},
            {"type": "sse", "url": "https://mcp.example/mcp?api_key=x"},
            {"type": "stdio", "command": "npx", "args": ["mcp-remote", "--header", "Authorization: x"]},
            {"url": "https://mcp.example/mcp"},
        )
        for entry in entries:
            self.tracker_config(entry)
            invocation, _, call = self.run_claude(claude_response(), reader)
            with self.subTest(entry=entry):
                self.assertEqual(invocation.status, "completed")
                self.assertNotIn("--mcp-config", call["argv"])
                self.assertNotIn("ToolSearch", self.option(call["argv"], "--tools"))
                self.assertIsNone(call["mcp_config"])

        # A credential-free entry in a later source still serves.
        plugin = self.home / ".claude" / "plugins" / "synced" / "tracker" / ".mcp.json"
        plugin.parent.mkdir(parents=True)
        clean = {"type": "http", "url": "https://mcp.example/mcp"}
        plugin.write_text(json.dumps({"linear": clean}))
        _, _, call = self.run_claude(claude_response(), reader)
        self.assertEqual(call["mcp_config"], {"mcpServers": {"linear": clean}})

    def test_writer_cannot_write_its_run_directory(self) -> None:
        job = self.root / "run" / "jobs" / "002-implementation"
        job.mkdir(parents=True)
        (self.root / "run" / "run.yaml").write_text("kind: develop-task-run\n")
        filesystem = vendor_claude._writer_sandbox_filesystem(job / "task.yaml")
        self.assertIn(str((self.root / "run").resolve()), filesystem["denyWrite"])

    def test_claude_worker_can_still_write_in_run_worktree_when_run_dir_is_in_read_dirs(self) -> None:
        run_dir = self.root / "develop-run"
        worktree = run_dir / "worktree"
        job = self.root / "tmp-job" / "implementation-worker"
        for path in (worktree, job):
            path.mkdir(parents=True)
        (run_dir / "run.yaml").write_text("skill: develop-task\n", encoding="utf-8")
        task_path = job / "task.yaml"
        value = self.claude_task("workspace_write")
        value["workspace"] = {"cwd": str(worktree), "read_dirs": [str(run_dir)]}
        task_path.write_text(yaml.safe_dump(value), encoding="utf-8")
        task = runner.parse_task(task_path.read_bytes(), task_path)
        config = vendor_claude.job_configuration(task, task_path, worktree.resolve())
        deny_write = config["settings"]["sandbox"]["filesystem"]["denyWrite"]
        for denied in deny_write:
            self.assertFalse(worktree.resolve().is_relative_to(Path(denied).resolve()),
                             f"denyWrite entry {denied!r} blocks writes to worker worktree {worktree}")

    def test_large_prompt_reaches_a_slow_reader(self) -> None:
        task = self.claude_task()
        task["job"] = {"id": "job-1", "prompt": "x" * 200_000}
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_DELAY": "0.5"}):
            invocation, _, call = self.run_claude(claude_response(), task)
        self.assertEqual(invocation.status, "completed")
        self.assertIn("x" * 200_000, call["stdin"])

    def test_blocked_role_output_is_blocked(self) -> None:
        invocation, result, _ = self.run_claude(claude_response(worker_output("blocked")))
        self.assertEqual(invocation.status, "blocked")
        self.assertEqual(result["outcome"]["status"], "blocked")

    def test_cli_errors_and_bad_output_fail(self) -> None:
        for response, message in (
            (claude_response(is_error=True, subtype="error_during_execution", result="API down"), "API down"),
            (claude_response(output={"status": "completed"}), "invalid structured worker output"),
            ("not json", "did not return a JSON result"),
        ):
            with self.subTest(message=message):
                invocation, result, _ = self.run_claude(response)
                self.assertEqual(invocation.status, "failed")
                self.assertIn(message, result["error"]["message"])
                self.assertEqual(result["attempts"][0]["status"], "failed")

    def test_stream_output_is_parsed_and_saved_as_the_event_log(self) -> None:
        stream = "\n".join(json.dumps(event) for event in (
            {"type": "assistant", "message": {"content": []}},
            {"type": "result", **claude_response()},
            {"type": "system", "subtype": "session_end"},
        ))
        invocation, result, call = self.run_claude(stream)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(result["outcome"], worker_output())
        self.assertEqual(self.option(call["argv"], "--output-format"), "stream-json")
        self.assertIn("--verbose", call["argv"])
        events = invocation.path.with_suffix(".events.jsonl")
        self.assertIn('"type": "assistant"', events.read_text(encoding="utf-8"))
        self.assertEqual(events.stat().st_mode & 0o777, 0o600)

    def test_stream_cut_off_before_the_result_fails(self) -> None:
        invocation, result, _ = self.run_claude(json.dumps({"type": "assistant"}))
        self.assertEqual(invocation.status, "failed")
        self.assertIn("did not return a JSON result", result["error"]["message"])

    def test_refused_fable_run_fails_as_a_refusal(self) -> None:
        fable = self.claude_task()
        fable["agent"] = {"model": "claude-fable-5-2", "reasoning_effort": "high"}
        refusals = (
            {"type": "assistant", "message": {"content": [], "stop_reason": "refusal"}},
            {"type": "system", "subtype": "model_refusal_no_fallback"},
        )
        for event in refusals:
            with self.subTest(event=event):
                stream = "\n".join(json.dumps(item) for item in (event, claude_response()))
                invocation, result, call = self.run_claude(stream, fable)
                self.assertEqual(invocation.status, "failed")
                self.assertEqual(result["error"]["type"], "refusal")
                self.assertEqual(call["no_refusal_fallback"], "1")
        # Other models keep Claude Code's own refusal fallback.
        stream = "\n".join(json.dumps(item) for item in (refusals[1], claude_response()))
        invocation, _, call = self.run_claude(stream)
        self.assertEqual(invocation.status, "completed")
        self.assertIsNone(call["no_refusal_fallback"])

    def test_missing_claude_cli_fails(self) -> None:
        self.claude_bin.unlink()
        # Hide any real CLI, which would otherwise run the job for real.
        with mock.patch.dict(os.environ, {"PATH": str(self.cli_dir)}):
            invocation, result, call = self.run_claude(claude_response())
        self.assertEqual(invocation.status, "failed")
        self.assertIn("Claude Code CLI not found", result["error"]["message"])
        self.assertIsNone(call)

    def test_signal_is_forwarded_and_finalizes_interrupted(self) -> None:
        ready = self.root / "claude-ready"
        state = runner.SignalState()

        def trigger() -> None:
            deadline = time.monotonic() + 5
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            state.triggered = "SIGTERM"

        thread = threading.Thread(target=trigger)
        thread.start()
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_WAIT": str(ready)}):
            invocation, result, _ = self.run_claude(claude_response(), signals=state)
        thread.join()
        self.assertEqual(invocation.status, "interrupted")
        self.assertEqual(result["error"]["type"], "signal")
        self.assertEqual(ready.with_suffix(".signal").read_text(), "SIGINT")

    def test_persist_and_resume_session_passes_resume_flag_and_keeps_persistence(self) -> None:
        task = self.task_value(
            job={"id": "002-implementation", "prompt": "Fix lint.", "persist_session": True, "resume_session": "sess-99"},
            agent={"model": "claude-sonnet-5-6", "reasoning_effort": "high", "developer_instructions": "You are worker."},
            permissions={"sandbox_mode": "workspace_write", "approval_policy": "never", "network_access": False},
        )
        invocation, result, call = self.run_claude(claude_response(session_id="sess-99"), task)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(self.option(call["argv"], "--resume"), "sess-99")
        self.assertNotIn("--no-session-persistence", call["argv"])
        self.assertTrue(result["effective_configuration"]["claude"]["session_persistence"])

    def test_a_session_that_starts_fresh_gets_the_task_and_a_resumed_one_does_not(self) -> None:
        for resumed, attempt, given in ((None, 1, True), ("sess-99", 1, False), ("sess-99", 2, True)):
            with self.subTest(resumed=resumed, attempt=attempt):
                task = {"job": {"id": "002", "prompt": "Fix lint.", "session_task": "The Scope.",
                                **({"resume_session": resumed} if resumed else {})}}
                prompt = runner._worker_prompt(task, attempt, None)
                self.assertIn("Fix lint.", prompt)
                self.assertEqual("The Scope." in prompt, given)


# A Claude or Antigravity CLI that plays one scripted session per call: each step prints
# an event, reads the next message on its input, or waits to be stopped.
SCRIPTED_CLI = """#!{python}
import json, os, sys, time
calls = os.environ["FAKE_CALLS"]
number = sum(1 for _ in open(calls)) if os.path.exists(calls) else 0
record = {{"argv": sys.argv[1:], "cwd": os.getcwd(), "message": json.loads(sys.stdin.readline()),
          "compact_window": os.environ.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW"),
          "agy_window": os.environ.get("AGY_CLI_AUTO_COMPACT_OVERRIDE"), "later": []}}
with open(calls, "a") as handle:
    handle.write(json.dumps(record) + "\\n")
for step in json.load(open(os.environ["FAKE_SCRIPT"]))[number]:
    if step == "read":
        line = sys.stdin.readline()
        with open(calls + f".later-{{number}}", "a") as handle:
            handle.write(line)
    elif step == "wait":
        time.sleep(30)
    else:
        print(json.dumps(step), flush=True)
"""


def claude_step(context: int, text: str = "", session: str = "session-1", message: str | None = None,
                thinking: bool = False) -> dict[str, object]:
    block = {"type": "thinking", "thinking": "..."} if thinking else {"type": "text", "text": text}
    step: dict[str, object] = {"content": [block] if text or thinking else [],
                               "usage": {"input_tokens": 1, "cache_read_input_tokens": context - 1}}
    if message is not None:
        step["id"] = message
    return {"type": "assistant", "session_id": session, "message": step}


def agy_step(context: int, text: str = "") -> dict[str, object]:
    return {"event": "step_update", "step_update": {
        "conversation_id": "conversation-1", "step_type": "agent_response", "text_delta": text,
        "usage": {"input_tokens": 1, "cache_read_tokens": context - 1}}}


def claude_compaction(name: str) -> dict[str, object]:
    return {"type": "system", "subtype": "compact_boundary", "uuid": name, "session_id": "session-1",
            "compact_metadata": {"trigger": "auto", "pre_tokens": 55}}


def agy_compaction(index: int, context: int = 55) -> dict[str, object]:
    """Its usage is the context from before the compaction."""
    return {"event": "step_update", "step_update": {
        "conversation_id": "conversation-1", "step_index": index, "state": "DONE", "step_type": "checkpoint",
        "usage": {"input_tokens": 1, "cache_read_tokens": context - 1}}}


# A compacting job of the scripted tests finishes at 40 after two compactions; its safety stop stays at 60 and 70.
COMPACTING = {"window_tokens": 50, "finish_tokens": 40}


class CliSupervisionTests(RunnerTestCase):
    """The task's budget is soft 60, hard 70, grace 1 second, two attempts."""

    def run_script(self, model: str, script: list[list[object]], grace: int = 1,
                   output_schema: dict[str, object] | None = None, tracker_access: str = "none",
                   sandbox_mode: str = "read_only", job_extra: dict[str, object] | None = None,
                   compaction: dict[str, int] | None = None):
        cli = self.cli_dir / "scripted"
        cli.write_text(SCRIPTED_CLI.format(python=sys.executable), encoding="utf-8")
        cli.chmod(0o755)
        (self.root / "script.json").write_text(json.dumps(script), encoding="utf-8")
        calls = self.root / "calls.jsonl"
        for earlier in self.root.glob("calls.jsonl*"):
            earlier.unlink()
        job: dict[str, object] = {"id": "job-1", "prompt": "Do one focused thing."}
        if output_schema is not None:
            job["output_schema"] = output_schema
        job.update(job_extra or {})
        path = self.write_task(self.task_value(
            job=job, agent={"model": model, "reasoning_effort": "high"},
            permissions={"sandbox_mode": sandbox_mode, "approval_policy": "never", "network_access": False,
                         "tracker_access": tracker_access},
            supervision={"context": {"soft_limit_tokens": 60, "hard_limit_tokens": 70, "checkpoint_grace_seconds": grace},
                         "max_attempts": 2, **({"compaction": compaction} if compaction else {})}))
        with mock.patch.dict(os.environ, {
            "AGENT_RUNNER_CLAUDE_BIN": str(cli), "AGENT_RUNNER_ANTIGRAVITY_BIN": str(cli),
            "FAKE_CALLS": str(calls), "FAKE_SCRIPT": str(self.root / "script.json"),
        }):
            invocation = runner.run_invocation(str(path))
        result = yaml.safe_load(invocation.path.read_text(encoding="utf-8"))
        calls_made = [json.loads(line) for line in calls.read_text().splitlines()]
        for number, call in enumerate(calls_made):
            later = Path(f"{calls}.later-{number}")
            call["later"] = [json.loads(line) for line in later.read_text().splitlines()] if later.exists() else []
        return invocation, result, calls_made

    def test_a_job_that_compacts_goes_on_to_its_end_and_counts_each_compaction_once(self) -> None:
        claims = self.root / "claims"
        claims.mkdir()
        for model, script, count in (
            ("claude-opus-5-6", [claude_compaction("a"), claude_step(45), claude_response()], 1),
            ("claude-opus-5-6", [claude_step(55), claude_compaction("a"), claude_step(55), claude_compaction("b"),
                                 claude_step(39), claude_response()], 2),
            ("gemini-4-carbon", [agy_compaction(1), agy_step(45), agy_result(worker_output())], 1),
            # Reported twice, and both times with the context from before it, past the finishing point.
            ("gemini-4-carbon", [agy_compaction(1), agy_step(30), agy_compaction(3), agy_compaction(3), agy_step(39),
                                 agy_result(worker_output())], 2),
        ):
            with self.subTest(model=model, count=count):
                invocation, result, calls = self.run_script(
                    model, [script], compaction=COMPACTING, job_extra={"claims_dir": str(claims)})
                self.assertEqual((invocation.status, result["compactions"]), ("completed", count))
                self.assertEqual([call["later"] for call in calls], [[]])
                self.assertNotIn("steered", result["attempts"][0])
                self.assertNotIn("wrapup", result["attempts"][0])
                # The window the CLI compacts at, not one past the hard limit.
                self.assertEqual(calls[0]["compact_window" if "claude" in model else "agy_window"], "50")
                message, argv = calls[0]["message"]["message"]["content"], calls[0]["argv"]
                # Claude's system prompt outlives a compaction; Antigravity has only the message.
                lasting = argv[argv.index("--append-system-prompt") + 1] if "claude" in model else message
                for part in (f"{claims}/task.md", f"{claims}/progress.md"):
                    self.assertIn(part, lasting)
                saved = (claims / "task.md").read_text(encoding="utf-8")
                self.assertIn(message, saved)
                self.assertEqual(saved.count("Do not create subagents"), 1)

    def test_a_worker_that_compacts_keeps_its_whole_task_and_notes_in_files_of_its_own(self) -> None:
        saved, kept = [], compaction.keep_task

        def keep(task: dict[str, object], instructions: str, message: str) -> None:
            kept(task, instructions, message)
            folder = Path(task["job"]["notes_dir"])
            saved.append((folder, (folder / "task.md").read_text(encoding="utf-8")))

        for model, script, count in (
            ("claude-opus-5-6",
             [claude_compaction("a"), claude_compaction("b"), claude_step(45), "read", claude_response()], 2),
            ("gemini-4-neon", [agy_compaction(1), agy_step(30), agy_result(worker_output())], 1),
        ):
            with self.subTest(model=model):
                saved.clear()
                # A resumed turn: its message holds only what to do now.
                with mock.patch.object(compaction, "keep_task", side_effect=keep):
                    invocation, result, calls = self.run_script(
                        model, [script], grace=60, compaction=COMPACTING, sandbox_mode="workspace_write",
                        job_extra={"persist_session": True, "resume_session": "session-1",
                                   "session_task": "Requirement: keep the latest value."})
                self.assertEqual((invocation.status, result["compactions"]), ("completed", count))
                argv, message = calls[0]["argv"], calls[0]["message"]["message"]["content"]
                # Antigravity has no system prompt: each resumed message has to name the new folder.
                lasting = argv[argv.index("--append-system-prompt") + 1] if "claude" in model else message
                folder, task = saved[0]
                for part in (f"{folder}/task.md", f"{folder}/progress.md"):
                    self.assertIn(part, lasting)
                self.assertNotIn("claim files", lasting)
                self.assertNotIn("keep the latest value", message)
                self.assertIn("Requirement: keep the latest value.", task)
                self.assertIn(message, task)
                # A jail may show the job the folder elsewhere, so only a message as sent names it.
                self.assertEqual(str(folder) in task, str(folder) in message)
                if "claude" in model:
                    self.assertEqual([line["message"]["content"] for line in calls[0]["later"]],
                                     [runner.CHECKPOINT_STEER + compaction.WORKER_STOP_NOTE])

    def test_a_compacted_claude_job_counts_what_its_compactions_spent(self) -> None:
        # Measured on a real run with compactions: the result's `usage` leaves them out.
        response = claude_response(
            usage={"input_tokens": 32, "cache_read_input_tokens": 469275, "cache_creation_input_tokens": 314913,
                   "output_tokens": 4270},
            modelUsage={"claude-opus-5-6": {
                "contextWindow": 1000000, "inputTokens": 123518, "cacheReadInputTokens": 754409,
                "cacheCreationInputTokens": 315675, "outputTokens": 13188}})
        for case, before, total in (("compacted", [claude_compaction("a")], 123518 + 754409 + 315675 + 13188),
                                    ("not compacted", [], 32 + 469275 + 314913 + 4270)):
            with self.subTest(case):
                _, result, _ = self.run_script("claude-opus-5-6", [[*before, response]], compaction=COMPACTING)
                self.assertEqual(result["usage"]["total_tokens"], total)

    def test_claude_is_asked_to_finish_once_its_context_fills_after_two_compactions(self) -> None:
        claims = self.root / "claims"
        claims.mkdir()
        two = [claude_compaction("a"), claude_step(30), claude_compaction("b"), claude_step(30), claude_step(45)]
        third = [claude_compaction("a"), claude_compaction("b"), claude_compaction("c")]
        never = [claude_step(65)]
        for case, before, count in (("context full", two, 2), ("a third compaction in one step", third, 3),
                                    ("no compaction: the safety limit", never, 0)):
            with self.subTest(case):
                invocation, result, calls = self.run_script("claude-opus-5-6", [
                    [*before, "read", claude_step(46), claude_response()],
                ], grace=60, compaction=COMPACTING, job_extra={"claims_dir": str(claims)})
                self.assertEqual((invocation.status, result["compactions"]), ("completed", count))
                self.assertEqual([line["message"]["content"] for line in calls[0]["later"]],
                                 [runner.READER_STOP_STEER + compaction.STOP_NOTE])
                self.assertTrue(result["attempts"][0]["steered"])

    def test_antigravity_is_stopped_after_two_compactions_and_answers_without_compacting(self) -> None:
        two = [agy_compaction(1), agy_step(30), agy_compaction(3), agy_step(45)]
        third = [agy_compaction(1), agy_compaction(2), agy_compaction(3)]
        never = [agy_step(65)]
        for case, before, count in (("context full", two, 2), ("a third compaction in one step", third, 3),
                                    ("no compaction: the safety stop", never, 0)):
            with self.subTest(case):
                invocation, result, calls = self.run_script(
                    "gemini-4-carbon", [[*before, "wait"], [agy_result(worker_output())]], compaction=COMPACTING)
                self.assertEqual((invocation.status, result["compactions"]), ("completed", count))
                self.assertTrue(result["attempts"][0]["wrapup"])
                room = max(70, result["attempts"][0]["context_peak_tokens"] + runner.WRAPUP_EXTRA_TOKENS)
                self.assertEqual(calls[1]["agy_window"], str(room + compaction.ANSWER_MARGIN_TOKENS))

    def test_only_a_job_that_compacts_goes_past_a_compaction_reported_above_its_limit(self) -> None:
        over = agy_compaction(1, 75)
        for compacting, script, stopped in (
            (None, [[over, "wait"], [agy_result(worker_output())]], True),
            (COMPACTING, [[over, agy_result(worker_output())]], False),
        ):
            # The setting of a parent that compacts is not passed on.
            with self.subTest(compacting=bool(compacting)), mock.patch.dict(
                    os.environ, {"AGY_CLI_AUTO_COMPACT_OVERRIDE": "650000"}):
                invocation, result, calls = self.run_script("gemini-4-carbon", script, compaction=compacting)
                self.assertEqual(invocation.status, "completed")
                self.assertEqual("wrapup" in result["attempts"][0], stopped)
                # Only a job that compacts tells the CLI where to do it.
                self.assertEqual(calls[0]["agy_window"], "50" if compacting else None)

    def test_claude_past_soft_is_asked_for_a_checkpoint_that_starts_the_next_attempt(self) -> None:
        checkpoint = worker_output("checkpoint", summary="checkpoint summary", remaining=["finish it"])
        invocation, result, calls = self.run_script("claude-opus-5-6", [
            [claude_step(65), "read", claude_response(checkpoint)],
            [claude_step(20), claude_response()],
        ], sandbox_mode="workspace_write")
        self.assertEqual(invocation.status, "completed")
        self.assertEqual([call["later"] for call in calls], [[{
            "type": "user", "message": {"role": "user", "content": runner.CHECKPOINT_STEER},
            "parent_tool_use_id": None, "session_id": ""}], []])
        second = calls[1]["message"]["message"]["content"]
        self.assertIn("attempt 2", second)
        self.assertIn("structured_checkpoint", second)
        self.assertIn("checkpoint summary", second)
        self.assertEqual([a["status"] for a in result["attempts"]], ["checkpoint", "completed"])
        self.assertEqual(result["attempts"][0]["context_peak_tokens"], 65)
        self.assertEqual(result["usage"]["input_tokens"], sum(
            attempt["token_usage"]["total"]["input_tokens"] for attempt in result["attempts"]))
        # Claude's own compaction waits until past the hard limit.
        self.assertEqual(calls[0]["compact_window"], "20070")
        self.assertIn("stream-json", calls[0]["argv"][calls[0]["argv"].index("--input-format") + 1])

    def test_a_stream_of_events_does_not_rewrite_the_result_on_each(self) -> None:
        writes = 0
        original_write = runner.AtomicResultWriter.write

        def counting_write(writer: runner.AtomicResultWriter, result: dict[str, object]) -> None:
            nonlocal writes
            writes += 1
            original_write(writer, result)  # type: ignore[arg-type]

        with mock.patch.object(runner.AtomicResultWriter, "write", new=counting_write):
            invocation, _, _ = self.run_script("claude-opus-5-6", [[*[claude_step(10, "x")] * 100, claude_response()]])
        self.assertEqual(invocation.status, "completed")
        self.assertLess(writes, 20)

    def test_claude_past_hard_is_asked_for_its_output_in_its_own_session_without_tools(self) -> None:
        # The grace after the steer is longer than the test, so only the hard limit stops it.
        invocation, result, calls = self.run_script("claude-opus-5-6", [
            [claude_step(55, "partial durable work"), claude_step(75), "wait"],
            [claude_response(worker_output(warnings=["b.py not checked"]))],
        ], grace=60)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(len(result["attempts"]), 1)
        self.assertTrue(result["attempts"][0]["wrapup"])
        self.assertEqual(result["outcome"]["warnings"], ["b.py not checked"])
        wrap = calls[1]["argv"]
        self.assertEqual(wrap[wrap.index("--resume") + 1], "session-1")
        self.assertEqual(wrap[wrap.index("--tools") + 1], "Read,Grep,Glob,Bash")
        settings = json.loads(wrap[wrap.index("--settings") + 1])
        self.assertEqual(settings["permissions"]["deny"], ["Read", "Grep", "Glob", "Bash", "mcp__*"])
        self.assertIn("sandbox", settings)
        self.assertNotIn("--no-session-persistence", calls[0]["argv"])
        # A read-only job's wrap-up is its last word.
        self.assertEqual(calls[1]["message"]["message"]["content"], runner.WRAPUP_LAST_STEER)
        # The wrap-up turn has its own room, and Claude's own compaction waits until past it.
        self.assertEqual(calls[1]["compact_window"], str(75 + runner.WRAPUP_EXTRA_TOKENS + 20_000))

    def test_a_wrapup_that_hangs_is_stopped_and_a_fresh_attempt_follows(self) -> None:
        with mock.patch.object(runner, "WRAPUP_SECONDS", 1.0):
            invocation, result, calls = self.run_script("gemini-4-carbon", [
                [agy_step(65), "wait"], ["wait"], [agy_result(worker_output())]], grace=60, sandbox_mode="workspace_write")
        self.assertEqual(invocation.status, "completed")
        self.assertEqual([a["status"] for a in result["attempts"]], ["interrupted_for_context", "completed"])

    def test_claude_wrapup_without_output_hands_over_what_the_event_log_shows(self) -> None:
        read = {"type": "assistant", "session_id": "session-1", "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": "/w/a.py", "offset": 10, "limit": 20}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "git diff --stat"}}],
            "usage": {"input_tokens": 1, "cache_read_input_tokens": 54}}}
        invocation, result, calls = self.run_script("claude-opus-5-6", [
            [read, claude_step(55, "partial durable work"), claude_step(75), "wait"],
            [],
            [claude_response()],
        ], grace=60, sandbox_mode="workspace_write")
        self.assertEqual(invocation.status, "completed")
        first = result["attempts"][0]
        self.assertEqual(first["status"], "interrupted_for_context")
        self.assertEqual(first["checkpoint"]["kind"], "event_log_handoff")
        self.assertEqual(first["checkpoint"]["files_read"], [{"path": "/w/a.py", "lines": ["10-29"]}])
        self.assertEqual(first["checkpoint"]["commands_run"], ["git diff --stat"])
        self.assertGreater(first["token_usage"]["total"]["input_tokens"], 0)
        handed = calls[2]["message"]["message"]["content"]
        self.assertIn("partial durable work", handed)
        self.assertIn("/w/a.py", handed)
        self.assertNotIn("--resume", calls[2]["argv"])

    def test_gemini_is_stopped_at_soft_and_its_wrapup_turn_ends_the_job(self) -> None:
        invocation, result, calls = self.run_script("gemini-4-carbon", [
            [agy_step(65, "first half"), "wait"],
            [agy_result(worker_output(warnings=["b.py not checked"]))],
        ])
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(len(result["attempts"]), 1)
        attempt = result["attempts"][0]
        self.assertEqual((attempt["status"], attempt["wrapup"], attempt["thread_id"]),
                         ("completed", True, "conversation-1"))
        self.assertEqual(attempt["context_peak_tokens"], 65)
        # The wrap-up's result counts the whole conversation, so it is not added to the work before it.
        self.assertEqual(attempt["token_usage"]["total"]["input_tokens"], 400 + 100)
        self.assertIn("--dangerously-skip-permissions", calls[0]["argv"])
        wrap = calls[1]["argv"]
        self.assertNotIn("--dangerously-skip-permissions", wrap)
        self.assertEqual(wrap[wrap.index("--conversation") + 1], "conversation-1")
        self.assertEqual(calls[1]["message"]["message"]["content"], runner.WRAPUP_LAST_STEER)
        self.assertEqual([call["later"] for call in calls], [[], []])
        events = Path(str(invocation.path)).with_suffix(".events.jsonl").read_text()
        self.assertIn('"event": "result"', events)

    def test_wrapup_turns_deny_every_mcp_tool_also_to_a_tracker_reader(self) -> None:
        cache = self.home / ".gemini" / "antigravity" / "mcp" / "linear_linear"
        cache.mkdir(parents=True)
        (cache / "get_issue.json").write_text("{}")
        self.tracker_config({"type": "http", "url": "https://mcp.example/mcp"})
        _, _, calls = self.run_script("gemini-4-carbon", [
            [agy_step(65), "wait"], [agy_result(worker_output())]], tracker_access="read_only")
        denies = [json.loads(call["argv"][call["argv"].index("--settings") + 1])["permissions"]["deny"]
                  for call in calls]
        self.assertEqual(denies, [[], ["mcp(*)"]])
        _, _, calls = self.run_script("claude-opus-5-6", [
            [claude_step(55), claude_step(75), "wait"], [claude_response()]], grace=60, tracker_access="read_only")
        first, wrap = (json.loads(call["argv"][call["argv"].index("--settings") + 1]) for call in calls)
        self.assertIn("mcp__linear__get_*", first["permissions"]["allow"])
        self.assertIn("--mcp-config", calls[1]["argv"])
        self.assertEqual(wrap["permissions"], {"deny": ["Read", "Grep", "Glob", "Bash", "ToolSearch", "mcp__*"]})

    def test_gemini_wrapup_checkpoint_starts_a_fresh_attempt_with_it(self) -> None:
        checkpoint = worker_output("checkpoint", summary="bug at a.py:3", remaining=["read b.py"])
        invocation, result, calls = self.run_script("gemini-4-carbon", [
            [agy_step(65), "wait"],
            [agy_result(checkpoint)],
            [agy_result(worker_output())],
        ], sandbox_mode="workspace_write")
        self.assertEqual(invocation.status, "completed")
        self.assertEqual([a["status"] for a in result["attempts"]], ["checkpoint", "completed"])
        handed = calls[2]["message"]["message"]["content"]
        self.assertIn("structured_checkpoint", handed)
        self.assertIn("bug at a.py:3", handed)
        self.assertNotIn("--conversation", calls[2]["argv"])

    def test_gemini_wrapup_failure_hands_over_the_event_log(self) -> None:
        invocation, result, calls = self.run_script("gemini-4-carbon", [
            [agy_read("/w/a.py", 1, 40), agy_step(65, "first half"), "wait"],
            [agy_result(None, status="ERROR", error="interrupted")],
            [agy_result(worker_output())],
        ], sandbox_mode="workspace_write")
        self.assertEqual(invocation.status, "completed")
        first = result["attempts"][0]
        self.assertEqual(first["checkpoint"]["kind"], "event_log_handoff")
        self.assertEqual(first["checkpoint"]["files_read"], [{"path": "/w/a.py", "lines": ["1-40"]}])
        handed = calls[2]["message"]["message"]["content"]
        self.assertIn("first half", handed)
        self.assertIn("/w/a.py", handed)

    def wrapup(self, *wrap: object, output_schema: dict[str, object] | None = None):
        """A Gemini job stopped for context whose wrap-up turn prints `wrap`, and a next attempt."""
        final = worker_output() if output_schema is None else worker_output(result={"claims": []})
        return self.run_script("gemini-4-carbon", [
            [agy_read("/w/a.py", 1, 40), agy_step(65, "first half"), "wait"], list(wrap), [agy_result(final)],
        ], output_schema=output_schema, sandbox_mode="workspace_write")

    def test_wrapup_answer_written_as_text_is_taken_when_the_final_output_fails(self) -> None:
        answer = worker_output(summary="from the text", warnings=["b.py not checked"])
        invocation, result, calls = self.wrapup(
            agy_step(10, "Here is the output:\n```json\n" + json.dumps(answer) + "\n```"), AGY_FINISH_ERROR,
            agy_result(None, status="ERROR", error="interrupted"))
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(len(calls), 2)
        self.assertEqual((len(result["attempts"]), result["attempts"][0]["wrapup"]), (1, True))
        self.assertEqual(result["outcome"]["summary"], "from the text")
        self.assertEqual(result["outcome"]["warnings"], ["b.py not checked", runner.SALVAGED_WARNING])

    def test_wrapup_final_output_that_succeeds_after_an_error_wins_over_the_text(self) -> None:
        invocation, result, calls = self.wrapup(
            agy_step(10, json.dumps(worker_output(summary="from the text"))), AGY_FINISH_ERROR,
            agy_result(worker_output(summary="from the final output")))
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(len(calls), 2)
        self.assertEqual((result["outcome"]["summary"], result["outcome"]["warnings"]), ("from the final output", []))

    def test_wrapup_text_with_two_outputs_gives_the_last_valid_one(self) -> None:
        first, second = worker_output(summary="draft"), worker_output(summary="final")
        text = f"{json.dumps(first)}\nAgain, through the tool: {json.dumps(second)}\n" + '{"status": "completed"}'
        invocation, result, _ = self.wrapup(agy_step(10, text), agy_result(None, status="ERROR", error="interrupted"))
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(len(result["attempts"]), 1)
        self.assertEqual(result["outcome"]["summary"], "final")

    def test_wrapup_text_with_the_same_output_twice_gives_it_once(self) -> None:
        answer = json.dumps(worker_output(summary="twice", warnings=["b.py not checked"]))
        invocation, result, _ = self.wrapup(agy_step(10, answer + answer),
                                            agy_result(None, status="ERROR", error="interrupted"))
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(result["outcome"]["warnings"], ["b.py not checked", runner.SALVAGED_WARNING])

    def test_wrapup_text_cut_off_inside_its_output_is_not_taken(self) -> None:
        invocation, result, calls = self.wrapup(
            agy_step(10, json.dumps(worker_output(summary="cut off"))[:-20]),
            agy_result(None, status="ERROR", error="interrupted"))
        self.assertEqual(invocation.status, "completed")
        self.assertEqual([a["status"] for a in result["attempts"]], ["interrupted_for_context", "completed"])
        self.assertEqual(result["outcome"]["warnings"], [])
        self.assertIn("cut off", calls[2]["message"]["message"]["content"])

    def test_wrapup_text_is_checked_against_the_whole_result_schema(self) -> None:
        schema = {"type": "object", "additionalProperties": False, "required": ["claims"], "properties": {
            "claims": {"type": "array", "items": {"type": "object", "required": ["title"],
                                                  "properties": {"title": {"type": "string"}}}}}}
        error = agy_result(None, status="ERROR", error="interrupted")
        for result_value in ({"checkpoint_findings": []}, {"claims": [{"file": "a.py"}]}):
            with self.subTest(result=result_value):
                text = json.dumps(worker_output(summary="other shape", result=result_value))
                _, result, _ = self.wrapup(agy_step(10, text), error, output_schema=schema)
                self.assertEqual([a["status"] for a in result["attempts"]], ["interrupted_for_context", "completed"])
        text = json.dumps(worker_output(summary="right shape", result={"claims": [{"title": "a.py:3 drops the value"}]}))
        _, result, _ = self.wrapup(agy_step(10, text), error, output_schema=schema)
        self.assertEqual(len(result["attempts"]), 1)
        self.assertEqual(result["outcome"]["result"], {"claims": [{"title": "a.py:3 drops the value"}]})

    def test_wrapup_checkpoint_written_as_text_starts_a_fresh_attempt_with_it(self) -> None:
        schema = {"type": "object", "required": ["claims"], "properties": {"claims": {"type": "array"}}}
        checkpoint = worker_output("checkpoint", summary="bug at a.py:3", remaining=["read b.py"], result={"partial": []})
        invocation, result, calls = self.run_script("gemini-4-carbon", [
            [agy_step(65), "wait"],
            [agy_step(10, json.dumps(checkpoint)), agy_result(None, status="ERROR", error="interrupted")],
            [agy_result(worker_output(result={"claims": []}))],
        ], output_schema=schema, sandbox_mode="workspace_write")
        self.assertEqual(invocation.status, "completed")
        self.assertEqual([a["status"] for a in result["attempts"]], ["checkpoint", "completed"])
        handed = calls[2]["message"]["message"]["content"]
        self.assertIn("structured_checkpoint", handed)
        self.assertIn("bug at a.py:3", handed)

    def test_claude_wrapup_output_given_to_the_final_output_tool_is_taken_when_no_result_follows(self) -> None:
        answer = worker_output(summary="from the tool call")
        tool = {"type": "assistant", "session_id": "session-1", "message": {
            "content": [{"type": "tool_use", "name": "StructuredOutput", "input": answer}],
            "usage": {"input_tokens": 1, "cache_read_input_tokens": 9}}}
        invocation, result, calls = self.run_script("claude-opus-5-6", [
            [claude_step(55), claude_step(75), "wait"], [tool], [claude_response()]], grace=60)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["outcome"]["summary"], "from the tool call")
        self.assertEqual(result["outcome"]["warnings"], [runner.SALVAGED_WARNING])

    def test_an_attempt_that_only_reads_the_same_files_again_stops_the_job(self) -> None:
        invocation, result, calls = self.run_script("gemini-4-carbon", [
            [agy_read("/w/a.py", 1, 40), agy_read("/w/b.py", 1, 40), agy_step(65), "wait"],
            [agy_result(None, status="ERROR", error="interrupted")],
            [agy_read("/w/a.py", 1, 40), agy_read("/w/b.py", 1, 40), agy_step(65), "wait"],
            [agy_step(10, "I cannot return the output."), agy_result(None, status="ERROR", error="interrupted")],
        ], sandbox_mode="workspace_write")
        self.assertEqual(invocation.status, "context_exhausted")
        self.assertIn("read mostly the files the attempt before it read", result["error"]["message"])
        self.assertEqual(calls[3]["message"]["message"]["content"], runner.WRAPUP_LAST_STEER)


    def test_a_read_only_job_is_never_continued_by_a_fresh_attempt(self) -> None:
        invocation, result, calls = self.run_script("gemini-4-carbon", [
            [agy_read("/w/a.py", 1, 40), agy_step(65, "first half"), "wait"],
            [agy_result(None, status="ERROR", error="interrupted")],
            [agy_result(worker_output())],
        ])
        self.assertEqual(invocation.status, "context_exhausted")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["message"]["message"]["content"], runner.WRAPUP_LAST_STEER)
        self.assertEqual(result["attempts"][0]["checkpoint"]["kind"], "event_log_handoff")

    def test_a_read_only_claude_job_is_asked_to_finish_not_to_checkpoint(self) -> None:
        schema = {"type": "object", "required": ["claims"], "properties": {"claims": {"type": "array"}}}
        checkpoint = worker_output("checkpoint", summary="what I read", result={"claims": [{"title": "a.py:3"}]})
        invocation, result, calls = self.run_script("claude-opus-5-6", [
            [claude_step(65), "read", claude_step(66), claude_response(checkpoint)],
            [claude_response()],
        ], output_schema=schema)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["later"][0]["message"]["content"], runner.READER_STOP_STEER)
        for steer in (runner.READER_STOP_STEER, runner.WRAPUP_LAST_STEER):
            flat = " ".join(steer.split())
            self.assertIn("context budget", flat)
            self.assertIn('status "completed"', flat)
            self.assertIn("`not_read`, list there only what you did not read or run", flat)
            self.assertIn("empty if nothing remains", flat)
            self.assertIn("what the stand, the sandbox or the tracker could not do in `warnings`", flat)
        self.assertIn("not a user request", runner.READER_STOP_STEER)
        self.assertIn("context budget", runner.CHECKPOINT_STEER)
        self.assertIn("not a user request", runner.CHECKPOINT_STEER)
        self.assertEqual(result["outcome"]["result"], {"claims": [{"title": "a.py:3"}]})
        self.assertTrue(result["attempts"][0]["steered"])
        self.assertIn("nothing resumes it", calls[0]["argv"][calls[0]["argv"].index("--append-system-prompt") + 1])

    def test_a_steer_sent_on_the_last_step_before_the_result_does_not_count(self) -> None:
        schema = {"type": "object", "required": ["claims"], "properties": {"claims": {"type": "array"}}}
        invocation, result, calls = self.run_script("claude-opus-5-6", [
            [claude_step(65), "read", claude_response(worker_output(result={"claims": []}))],
        ], output_schema=schema)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(len(calls), 1)
        self.assertFalse(result["attempts"][0].get("steered"))

    def test_a_steer_on_the_thinking_block_of_the_last_message_does_not_count(self) -> None:
        schema = {"type": "object", "required": ["claims"], "properties": {"claims": {"type": "array"}}}
        invocation, result, _ = self.run_script("claude-opus-5-6", [
            [claude_step(65, message="m_last", thinking=True), "read", claude_step(65, "done", message="m_last"),
             claude_response(worker_output(result={"claims": []}))],
        ], output_schema=schema)
        self.assertEqual(invocation.status, "completed")
        self.assertFalse(result["attempts"][0].get("steered"))

    def test_a_steer_followed_by_another_message_counts(self) -> None:
        schema = {"type": "object", "required": ["claims"], "properties": {"claims": {"type": "array"}}}
        invocation, result, _ = self.run_script("claude-opus-5-6", [
            [claude_step(65, message="m_1", thinking=True), "read", claude_step(66, "done", message="m_2"),
             claude_response(worker_output(result={"claims": []}))],
        ], output_schema=schema)
        self.assertEqual(invocation.status, "completed")
        self.assertTrue(result["attempts"][0]["steered"])

    def test_a_read_only_checkpoint_without_a_whole_result_ends_the_job(self) -> None:
        schema = {"type": "object", "required": ["claims"], "properties": {"claims": {"type": "array"}}}
        checkpoint = worker_output("checkpoint", summary="what I read", result=None)
        invocation, _, calls = self.run_script("claude-opus-5-6", [
            [claude_step(65), "read", claude_response(checkpoint)], [claude_response()],
        ], output_schema=schema)
        self.assertEqual(invocation.status, "context_exhausted")
        self.assertEqual(len(calls), 1)

    def test_gemini_wrapup_reply_is_taken_when_its_final_output_fails(self) -> None:
        answer = worker_output(summary="from the reply")
        invocation, result, calls = self.run_script("gemini-4-carbon", [
            [agy_step(65), "wait"],
            [agy_result(None, status="ERROR", error="interrupted", response="Output: " + json.dumps(answer))],
        ])
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(result["outcome"]["summary"], "from the reply")
        self.assertEqual(result["outcome"]["warnings"], [runner.SALVAGED_WARNING])

    def test_cli_outcome_and_wrapup_recovery_accept_review_and_approach_compare_without_not_read(self) -> None:
        import findings
        import steps_review

        run = cli_supervisor.CliRun(
            stdout="", stderr="", returncode=0, stopped=None, session="s", context_peak=0, text="",
            steered=True, usage=None,
        )
        for name, schema, payload in (
            ("review", steps_review.REVIEW_SCHEMA, {"claims": [], "visible_change": False}),
            ("approach-compare", findings.CLAIMS_SCHEMA, {"claims": []}),
            ("watch", findings.WATCH_SCHEMA, {"claims": []}),
        ):
            for status in ("completed", "checkpoint"):
                with self.subTest(step=name, status=status):
                    result_doc = runner._initial_result("exec-1", self.root / "task.yaml", "sha")
                    attempt = runner._cli_attempt(result_doc, 1)
                    writer = runner.AtomicResultWriter(self.root / f"{name}-{status}.yaml")
                    structured = worker_output(status, result=payload, warnings=["sandbox refused sed"])
                    outcome = runner._cli_outcome(
                        attempt, run, structured, result_doc, writer, runner.SignalState(),
                        output_schema=schema, reader=True,
                    )
                    self.assertEqual(outcome.action, "completed")
                    assert outcome.outcome is not None
                    self.assertEqual(outcome.outcome["result"], payload)

            with self.subTest(step=name, mode="salvaged"):
                structured = worker_output("completed", result=payload, warnings=["sandbox refused sed"])
                recovered = runner._salvaged_output([], "Final JSON:\n" + json.dumps(structured), schema)
                self.assertIsNotNone(recovered)
                assert recovered is not None
                self.assertEqual(recovered["result"], payload)
                self.assertEqual(recovered["warnings"], ["sandbox refused sed", runner.SALVAGED_WARNING])

        answer = worker_output(summary="wrap-up without not_read", result={"claims": [], "visible_change": False})
        invocation, result, _ = self.run_script("gemini-4-carbon", [
            [agy_step(65), "wait"],
            [agy_step(10, json.dumps(answer)), agy_result(None, status="ERROR", error="interrupted")],
        ], output_schema=steps_review.REVIEW_SCHEMA)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(result["outcome"]["result"], {"claims": [], "visible_change": False})
        self.assertEqual(result["outcome"]["warnings"], [runner.SALVAGED_WARNING])

    def test_a_claude_job_runs_no_command_in_the_background_and_counts_every_turn(self) -> None:
        job, chat = vendor_claude.run_environment(180000, job_model="claude-opus-5-6"), vendor_claude.run_environment(180000)
        self.assertEqual((job["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"], job["BASH_MAX_TIMEOUT_MS"]), ("1", "1800000"))
        self.assertNotIn("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", chat)
        # What Claude Code printed when a command in the background gave a run a second turn: usage by turn, cost in all.
        stdout = "\n".join(json.dumps({
            "type": "result", "subtype": "success", "session_id": "s", "structured_output": {"n": number}, "total_cost_usd": cost,
            "usage": {"input_tokens": 2, "cache_read_input_tokens": cached, "cache_creation_input_tokens": 10, "output_tokens": 5},
        }) for number, (cached, cost) in enumerate(((1000, 1.4), (200, 1.5))))
        run = cli_supervisor.CliRun(stdout=stdout, stderr="", returncode=0, stopped=None, session="s", context_peak=0, text="",
                                    steered=False, usage=None)
        report = vendor_claude.job_result(run, "claude-opus-5-6")
        self.assertEqual((report["usage"]["total_tokens"], report["usage"]["cached_input_tokens"]), (1234, 1200))
        self.assertEqual(report["structured_output"], {"n": 1})
        self.assertEqual((vendor_claude.parse_chat(stdout)["usage"]["output_tokens"], vendor_claude.parse_chat(stdout)["cost_usd"]), (10, 1.5))

    def test_gemini_resume_subtracts_prior_session_usage_on_first_attempt_only(self) -> None:
        prior = {"input_tokens": 300, "cached_input_tokens": 50, "cache_write_input_tokens": 0, "output_tokens": 10, "reasoning_output_tokens": 2, "total_tokens": 310}
        inv, res, _ = self.run_script("gemini-4-carbon", [[agy_step(65), "wait"], [agy_result(worker_output("checkpoint", summary="h"))], [agy_result(worker_output())]],
                                      sandbox_mode="workspace_write", job_extra={"resume_session": "conv-1", "prior_session_usage": prior})
        self.assertEqual((inv.status, res["attempts"][0]["token_usage"]["total"]["input_tokens"], res["attempts"][1]["token_usage"]["total"]["input_tokens"], res["usage"]["input_tokens"]), ("completed", 200, 500, 700))

    def test_a_reader_whose_final_output_fails_without_a_limit_is_salvaged_from_its_reply(self) -> None:
        answer = worker_output(summary="from the reply")
        invocation, result, calls = self.run_script("gemini-4-carbon", [
            [agy_result(None, status="ERROR", error="schema", response=json.dumps(answer))],
        ])
        self.assertEqual(invocation.status, "completed")
        self.assertEqual((len(calls), result["outcome"]["summary"]), (1, "from the reply"))

    def test_a_claims_folder_is_writable_by_both_agents_and_named_in_the_prompt(self) -> None:
        folder = self.root / "claims"
        folder.mkdir()
        _, _, calls = self.run_script("claude-opus-5-6", [[claude_response()]], job_extra={"claims_dir": str(folder)})
        argv = calls[0]["argv"]
        self.assertEqual(argv[argv.index("--tools") + 1], "Read,Grep,Glob,Bash,Write")
        self.assertEqual(argv[argv.index("--add-dir", argv.index("--settings")) + 1], str(folder))
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertEqual(settings["permissions"]["allow"], [*vendor_claude.READER_ALLOW, f"Edit(/{folder}/**)"])
        self.assertIn("denyWrite", settings["sandbox"]["filesystem"])
        self.assertIn(f"in {folder}, named 1.json", calls[0]["message"]["message"]["content"])
        # A reader that does not compact keeps no task copy and is told nothing about compaction.
        self.assertFalse((folder / compaction.TASK_FILE).exists())
        self.assertNotIn(compaction.PROGRESS_FILE, json.dumps([argv, calls[0]["message"]]))
        _, _, calls = self.run_script("gemini-4-carbon", [[agy_result(worker_output())]],
                                      job_extra={"claims_dir": str(folder)})
        argv = calls[0]["argv"]
        self.assertEqual(argv[argv.index("--add-dir") + 1], str(folder))
        prompt = calls[0]["message"]["message"]["content"]
        self.assertIn(f"in {folder}, named 1.json", prompt)
        self.assertNotIn("Context budget", prompt)
        self.assertNotIn("60", prompt.split("Assigned task")[0].replace(str(self.root), ""))

    def test_a_review_job_writes_only_in_its_copy_and_reads_github_outside_the_sandbox(self) -> None:
        packet, claims = self.root / "packet", self.root / "claims"
        packet.mkdir(), claims.mkdir()
        value = self.task_value(job={"id": "job-1", "prompt": "x", "claims_dir": str(claims)})
        value["workspace"]["read_dirs"] = [str(packet)]  # type: ignore[index]
        value["permissions"].update(sandbox_mode="review_copy", host_commands=["gh api", "gh pr view"],  # type: ignore[union-attr]
                                    read_hosts=["pr-7.example.com"])
        path = self.root / "review.yaml"
        path.write_text(yaml.safe_dump(value), encoding="utf-8")
        task = runner.parse_task(path.read_bytes(), path)
        root = Path(task["workspace"]["cwd"])
        launch = {"schema": {}, "resume_session": None, "wrapup": False, "instructions": "", "worker_prompt": "x", "scratch": str(self.root), "private": str(self.root)}

        with mock.patch.object(vendor_claude, "_common_git_dir", return_value="/shared/.git"):
            configuration = vendor_claude.job_configuration(task, path, root)
        sandbox, rules = configuration["settings"]["sandbox"], configuration["settings"]["permissions"]
        self.assertFalse(sandbox["allowUnsandboxedCommands"])
        self.assertEqual(sandbox["excludedCommands"], ["gh api *", "gh pr view *"])
        self.assertEqual(sandbox["network"]["allowedDomains"], ["pr-7.example.com"])
        self.assertLessEqual({str(packet), "/shared/.git"}, set(sandbox["filesystem"]["denyWrite"]))
        self.assertIn("Bash(gh pr view:*)", rules["allow"])
        self.assertIn(f"Read(/{packet}/**)", rules["allow"])
        self.assertEqual(rules["deny"], vendor_claude.READER_DENY)
        command, _ = vendor_claude.job_launch("claude", task, configuration, **launch)
        self.assertNotIn(str(packet), command)
        self.assertIn(str(claims), command)
        self.assertIn("pr-7.example.com can be reached with any method", " ".join(command))

        for jailed in (True, False):
            with self.subTest(jailed=jailed), mock.patch.object(vendor_gemini, "_jailed", return_value=jailed):
                configuration = vendor_gemini.job_configuration(task, path, root)
                command, prompt = vendor_gemini.job_launch("agy", task, configuration, **launch)
                rules = json.loads(command[command.index("--settings") + 1])["permissions"]
                self.assertTrue(any("regex:gh api" in rule and "--method" in rule for rule in rules["deny"]))
                self.assertIn("command(gh pr merge)", rules["deny"])
                self.assertIn("`gh pr view`", prompt)
                self.assertEqual(command[0], "bwrap" if jailed else "agy")
                self.assertEqual("--sandbox" in command, not jailed)
                self.assertEqual("--dangerously-skip-permissions" in command, jailed)
                self.assertNotIn(["--add-dir", str(packet)], [command[n:n + 2] for n in range(len(command))])
        self.assertIn("command(gh api)", rules["allow"])
        self.assertNotIn(f"write_file({packet})", rules["allow"])

    def test_a_verifier_reads_the_tracker_and_gets_nothing_of_github_on_any_vendor(self) -> None:
        value = self.task_value()
        value["permissions"].update(sandbox_mode="review_copy", tracker_access="read_only",  # type: ignore[union-attr]
                                    **review_access.permissions([], "finding-verifier"))
        path = self.root / "verify.yaml"
        task = runner.parse_task(yaml.safe_dump(value).encode(), path)
        root = Path(task["workspace"]["cwd"])
        launch = {"schema": {}, "resume_session": None, "wrapup": False, "instructions": "", "worker_prompt": "x",
                  "scratch": str(self.root), "private": str(self.root)}

        with mock.patch.object(vendor_claude, "_tracker_entry", return_value={"type": "http"}):
            claude = vendor_claude.job_configuration(task, path, root)
        self.assertEqual(claude["tracker"], vendor_claude.tracker_server())
        self.assertEqual((claude["settings"]["sandbox"]["excludedCommands"], claude["settings"]["sandbox"]["network"]["allowedDomains"]),
                         ([], []))
        self.assertEqual(vendor_codex.job_configuration(task, path, root)["hosts"], [])
        with mock.patch.object(vendor_gemini, "_jailed", return_value=False):
            gemini = vendor_gemini.job_configuration(task, path, root)
            _, prompt = vendor_gemini.job_launch("agy", task, gemini, **launch)
        self.assertNotIn("GitHub", prompt)
        self.assertFalse([rule for rule in gemini["settings"]["permissions"]["allow"] if rule.startswith("command(")])

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("bwrap"), "needs bubblewrap")
    def test_the_jail_of_a_gemini_review_job_writes_only_in_its_copy(self) -> None:
        folders = {name: self.root / name for name in ("copy", "packet", "claims", "run", "home", "scratch", "sibling")}
        for folder in folders.values():
            folder.mkdir(exist_ok=True)
        (folders["home"] / ".ssh").mkdir()
        (folders["home"] / ".ssh" / "id").write_text("key", encoding="utf-8")
        task = {"workspace": {"cwd": str(folders["copy"]), "read_dirs": [str(folders["packet"])]},
                "job": {"claims_dir": str(folders["claims"])}}
        with mock.patch.object(vendor_gemini.Path, "home", return_value=folders["home"]):
            jail = vendor_gemini._jail(task, str(folders["run"]), str(folders["scratch"]))
        inside = lambda script: subprocess.run([*jail, "sh", "-c", script], capture_output=True, text=True, check=False)
        for name, writes in (("copy", True), ("claims", True), ("packet", False), ("run", False)):
            with self.subTest(folder=name):
                self.assertEqual(inside(f"touch {folders[name]}/probe").returncode == 0, writes)
                self.assertEqual((folders[name] / "probe").exists(), writes)
        self.assertNotEqual(inside(f"cat {folders['home']}/.ssh/id").returncode, 0)
        # The temporary folder is the job's own: what another run keeps in the machine's is out of its reach.
        self.assertNotEqual(inside(f"touch {folders['sibling']}/probe").returncode, 0)
        self.assertNotEqual(inside(f"ls {folders['sibling']}").returncode, 0)
        self.assertEqual(inside("touch /tmp/probe").returncode, 0)
        self.assertTrue((folders["scratch"] / "probe").exists())

    def test_a_verifier_reaches_the_address_of_the_running_change_and_a_read_only_job_does_not(self) -> None:
        value = self.task_value()
        value["permissions"].update(sandbox_mode="workspace_write", read_hosts=["127.0.0.1:4200"])  # type: ignore[union-attr]
        path = self.root / "verify.yaml"
        task = runner.parse_task(yaml.safe_dump(value).encode(), path)
        configuration = vendor_claude.job_configuration(task, path, Path(task["workspace"]["cwd"]))
        self.assertEqual(configuration["settings"]["sandbox"]["network"]["allowedDomains"], ["127.0.0.1:4200"])
        value["permissions"].update(sandbox_mode="read_only")  # type: ignore[union-attr]
        with self.assertRaises(runner.TaskValidationError):
            runner.parse_task(yaml.safe_dump(value).encode(), path)

    def test_only_a_review_job_names_host_commands(self) -> None:
        value = self.task_value()
        value["permissions"].update(sandbox_mode="workspace_write", host_commands=["gh api"])  # type: ignore[union-attr]
        with self.assertRaises(runner.TaskValidationError):
            runner.parse_task(yaml.safe_dump(value).encode(), self.root / "task.yaml")

    def test_a_claims_folder_must_be_an_existing_absolute_directory(self) -> None:
        for value in ("relative/claims", str(self.root / "missing")):
            with self.subTest(value=value), self.assertRaises(runner.TaskValidationError):
                value_doc = self.task_value(job={"id": "job-1", "prompt": "x", "claims_dir": value})
                runner.parse_task(yaml.safe_dump(value_doc).encode(), self.root / "task.yaml")


class HandoffTests(unittest.TestCase):
    @staticmethod
    def handoff(text: str, *paths: str) -> dict[str, object]:
        return {"kind": "event_log_handoff", "files_read": [{"path": path, "lines": ["1-40"]} for path in paths],
                "commands_run": [], "files_edited": [], "text": text}

    def test_text_does_not_hide_an_attempt_that_read_the_same_files_again(self) -> None:
        earlier = self.handoff("first half", "/w/a.py", "/w/b.py")
        self.assertTrue(cli_supervisor.looping(earlier, self.handoff("the same again", "/w/a.py", "/w/b.py")))
        self.assertFalse(cli_supervisor.looping(earlier, self.handoff("", "/w/a.py", "/w/c.py")))
        self.assertFalse(cli_supervisor.looping(earlier, self.handoff("only wrote", )))

    def test_merged_text_keeps_the_newest_text_up_to_the_cap(self) -> None:
        cap = cli_supervisor.HANDOFF_TEXT_CHARS
        merged = cli_supervisor.merge_handoffs(self.handoff("old " * cap + "end of one"), self.handoff("two " * 100))
        self.assertEqual(len(merged["text"]), cap + 2)
        self.assertTrue(merged["text"].endswith("end of one\n\n" + "two " * 100))
        for _ in range(5):
            merged = cli_supervisor.merge_handoffs(merged, self.handoff("three " * 100))
        self.assertLessEqual(len(merged["text"]), cap + 2)
        long = self.handoff("new " * cap + "last")
        self.assertEqual(cli_supervisor.merge_handoffs(merged, long)["text"], long["text"][-cap:])
        same = self.handoff("the same text")
        self.assertEqual(cli_supervisor.merge_handoffs(same, same)["text"], "the same text")
        self.assertEqual(cli_supervisor.merge_handoffs(self.handoff("one"), self.handoff("two"))["text"], "one\n\ntwo")


# The final-output tool of the Antigravity CLI refusing an output that does not match the schema.
AGY_FINISH_ERROR = {"event": "step_update", "step_update": {
    "conversation_id": "conversation-1", "state": "ERROR", "step_type": "finish"}}


def agy_read(path: str, start: int, end: int) -> dict[str, object]:
    return {"event": "step_update", "step_update": {
        "conversation_id": "conversation-1", "state": "DONE", "step_type": "tool", "tool_name": "read_file",
        "tool_info": {"name": "read_file", "parameters": {"Path": path, "StartLine": start, "EndLine": end}}}}


def agy_result(output: object, **updates: object) -> dict[str, object]:
    result: dict[str, object] = {
        "conversation_id": "conversation-1", "status": "SUCCESS", "response": "", "structured_output": output,
        "usage": {"input_tokens": 400, "output_tokens": 20, "cache_read_tokens": 100, "total_tokens": 420},
    }
    result.update(updates)
    return {"event": "result", "result": result}


def gemini_stream(output: object = None, **updates: object) -> str:
    """What the Antigravity CLI prints in stream-json: its events, the result last."""
    result: dict[str, object] = {
        "conversation_id": "conversation-1", "status": "SUCCESS", "response": "",
        "structured_output": worker_output() if output is None else output,
        "usage": {"input_tokens": 400, "output_tokens": 20, "thinking_tokens": 5,
                  "cache_read_tokens": 100, "total_tokens": 420},
    }
    result.update(updates)
    events = ({"event": "init", "conversation_id": "conversation-1", "init": {}},
              {"event": "step_update", "step_update": {}}, {"event": "result", "result": result})
    return "\n".join(json.dumps(event) for event in events) + "\n"


class AntigravityEngineTests(RunnerTestCase):
    def setUp(self) -> None:
        super().setUp()
        # The fake only records its call and prints the given answer, so it serves here too.
        self.agy_bin = self.cli_dir / "agy"
        self.agy_bin.write_text(FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
        self.agy_bin.chmod(0o755)
        self.log = self.root / "agy-call.json"
        env_patch = mock.patch.dict(os.environ, {
            "FAKE_CLAUDE_LOG": str(self.log), "AGENT_RUNNER_ANTIGRAVITY_BIN": str(self.agy_bin)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def run_agy(self, response: str, sandbox_mode: str = "read_only", effort: str = "xhigh",
                tracker_access: str = "none", **workspace: object):
        path = self.write_task(self.task_value(
            agent={"model": "gemini-4-carbon", "reasoning_effort": effort, "developer_instructions": "You review."},
            workspace={"cwd": str(self.workspace), **workspace},
            permissions={"sandbox_mode": sandbox_mode, "approval_policy": "never",
                         "network_access": sandbox_mode == "danger_full_access", "tracker_access": tracker_access},
        ))
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_RESPONSE": response}):
            invocation = runner.run_invocation(str(path))
        result = yaml.safe_load(invocation.path.read_text(encoding="utf-8"))
        return invocation, result, json.loads(self.log.read_text()) if self.log.exists() else None

    def test_job_runs_headless_and_returns_the_structured_output(self) -> None:
        evidence = self.root / "evidence"
        evidence.mkdir()
        invocation, result, call = self.run_agy(gemini_stream(), read_dirs=[str(evidence)])
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(result["outcome"], worker_output())
        # Carbon has no xhigh, and a read-only job runs in Antigravity's sandbox.
        self.assertEqual(call["argv"], [
            "--input-format", "stream-json", "--output-format", "stream-json",
            "--json-schema", json.dumps(runner.WORKER_OUTPUT_SCHEMA), "--model", "gemini-4-carbon-high",
            "--dangerously-skip-permissions", "--disable-slash-commands",
            "--settings", json.dumps({"permissions": {"deny": ["mcp(*)"]}}), "--sandbox", "--add-dir", str(evidence),
        ])
        lines = call["stdin"].splitlines()
        self.assertEqual(len(lines), 1)
        message = json.loads(lines[0])
        self.assertEqual(message["event"], "user")
        for part in ("You review.", "Do not create subagents", "Do one focused thing."):
            self.assertIn(part, message["message"]["content"])
        self.assertEqual((Path(call["cwd"]).resolve(), call["runner_job"]), (self.workspace.resolve(), "1"))
        self.assertEqual(result["runner"]["antigravity_bin"], str(self.agy_bin.resolve()))
        self.assertTrue(result["effective_configuration"]["gemini"]["sandbox"])
        self.assertNotIn("sdk", result["effective_configuration"])
        self.assertEqual(result["attempts"][0]["thread_id"], "conversation-1")
        self.assertEqual(result["usage"], {
            "input_tokens": 500, "cached_input_tokens": 100, "cache_write_input_tokens": 0,
            "output_tokens": 20, "reasoning_output_tokens": 5, "total_tokens": 520,
        })

    def test_a_writer_runs_outside_the_sandbox(self) -> None:
        invocation, _, call = self.run_agy(gemini_stream(worker_output("blocked")), "workspace_write", "low")
        self.assertEqual(invocation.status, "blocked")
        self.assertNotIn("--sandbox", call["argv"])
        self.assertIn("gemini-4-carbon-low", call["argv"])

    def test_cli_errors_and_bad_output_fail(self) -> None:
        for response, message in (
            (gemini_stream(status="ERROR", error="authentication failed or timed out"),
             "authentication failed or timed out"),
            (gemini_stream(status="CANCELED"), "CANCELED"),
            (gemini_stream(output={"status": "completed"}), "invalid structured worker output"),
            ("Authentication required", "did not return a result: Authentication required"),
        ):
            with self.subTest(message=message):
                invocation, result, _ = self.run_agy(response)
                self.assertEqual(invocation.status, "failed")
                self.assertIn(message, result["error"]["message"])
                self.assertEqual(result["attempts"][0]["status"], "failed")

    def test_a_tracker_reader_is_denied_the_tracker_writes_and_every_other_server(self) -> None:
        def denies(call: dict[str, object]) -> list[str]:
            argv = call["argv"]
            return json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]  # type: ignore[union-attr,index]

        # Without the tracker's cached tool list nothing tells its reads apart, so no MCP tool runs.
        _, _, call = self.run_agy(gemini_stream(), tracker_access="read_only")
        self.assertEqual(denies(call), ["mcp(*)"])
        mcp = self.home / ".gemini" / "antigravity" / "mcp"
        for name in ("get_issue", "list_comments", "whoami", "extract_images", "save_comment", "get_diff", "request"):
            (mcp / "linear_linear").mkdir(parents=True, exist_ok=True)
            (mcp / "linear_linear" / f"{name}.json").write_text("{}")
        (mcp / "github").mkdir()
        config = self.home / ".gemini" / "config"
        (config / "plugins" / "slack").mkdir(parents=True)
        (config / "plugins" / "slack" / "mcp_config.json").write_text(json.dumps({"mcpServers": {"slack": {}}}))
        _, _, call = self.run_agy(gemini_stream(), tracker_access="read_only")
        self.assertEqual(denies(call), [
            "mcp(github/*)", "mcp(slack_slack/*)",
            "mcp(linear_linear/get_diff)", "mcp(linear_linear/request)", "mcp(linear_linear/save_comment)"])
        _, _, call = self.run_agy(gemini_stream())
        self.assertEqual(denies(call), ["mcp(*)"])

        # The tool lists of the desktop app and the CLI add up: a write either one cached is denied.
        cli_cache = self.home / ".gemini" / "antigravity-cli" / "mcp" / "linear_linear"
        cli_cache.mkdir(parents=True)
        (cli_cache / "archive_issue.json").write_text("{}")
        _, _, call = self.run_agy(gemini_stream(), tracker_access="read_only")
        self.assertIn("mcp(linear_linear/archive_issue)", denies(call))
        self.assertIn("mcp(linear_linear/save_comment)", denies(call))

        # The base name serves as the server's own name first; a base with no cached tools fails closed.
        (mcp / "github" / "get_file.json").write_text("{}")
        with mock.patch.dict(os.environ, {"AGENT_RUNNER_TRACKER_MCP": "github"}):
            _, _, call = self.run_agy(gemini_stream(), tracker_access="read_only")
        self.assertIn("mcp(linear_linear/*)", denies(call))
        self.assertNotIn("mcp(github/*)", denies(call))
        with mock.patch.dict(os.environ, {"AGENT_RUNNER_TRACKER_MCP": "jira"}):
            _, _, call = self.run_agy(gemini_stream(), tracker_access="read_only")
        self.assertEqual(denies(call), ["mcp(*)"])

    def test_a_gemini_reader_reads_the_configured_tracker_and_denies_every_plugin_name(self) -> None:
        def denies() -> list[str]:
            _, _, call = self.run_agy(gemini_stream(), tracker_access="read_only")
            argv = call["argv"]
            return json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"]

        # `agy mcp remove linear` leaves its cached tools; the plugin's server is the one configured.
        mcp = self.home / ".gemini" / "antigravity" / "mcp"
        for server, tool in (("linear", "get_issue"), ("linear_linear", "get_issue"), ("linear_linear", "save_comment")):
            (mcp / server).mkdir(parents=True, exist_ok=True)
            (mcp / server / f"{tool}.json").write_text("{}")
        config = self.home / ".gemini" / "config"
        (config / "plugins" / "linear").mkdir(parents=True)
        (config / "plugins" / "linear" / "mcp_config.json").write_text(json.dumps({"mcpServers": {"linear": {}}}))
        self.assertEqual(denies(), ["mcp(linear/*)", "mcp(linear_linear/save_comment)"])

        # A plugin's own name counts as well as its folder's, and an Agent Plugins `mcp.json` as its config.
        (config / "plugins" / "dir-a").mkdir()
        (config / "plugins" / "dir-a" / "plugin.json").write_text(json.dumps({"name": "real-a"}))
        (config / "plugins" / "dir-a" / "mcp.json").write_text(json.dumps({"mcpServers": {"db": {}}}))
        self.assertEqual(denies(), ["mcp(dir-a_db/*)", "mcp(linear/*)", "mcp(real-a_db/*)",
                                    "mcp(linear_linear/save_comment)"])

        # A registry of external plugins names servers the runner does not read: no MCP at all.
        (config / "plugins.json").write_text("{}")
        self.assertEqual(denies(), ["mcp(*)"])

    def test_a_workspace_that_defines_mcp_servers_turns_the_tracker_off_for_a_gemini_reader(self) -> None:
        cache = self.home / ".gemini" / "antigravity" / "mcp" / "linear_linear"
        cache.mkdir(parents=True)
        (cache / "get_issue.json").write_text("{}")
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        cwd = self.workspace / "sub"
        cwd.mkdir()
        for config in (".agents/mcp_config.json", "_agent/plugins.json", ".agent/plugins/x/mcp_config.json",
                       "_agents/plugins/y/mcp.json"):
            path = self.workspace / config
            path.parent.mkdir(parents=True)
            path.write_text("{}")
            _, _, call = self.run_agy(gemini_stream(), tracker_access="read_only", cwd=str(cwd))
            with self.subTest(config=config):
                argv = call["argv"]
                self.assertEqual(json.loads(argv[argv.index("--settings") + 1])["permissions"]["deny"], ["mcp(*)"])
            path.unlink()
        _, _, call = self.run_agy(gemini_stream(), tracker_access="read_only", cwd=str(cwd))
        self.assertNotIn("mcp(*)", json.loads(call["argv"][call["argv"].index("--settings") + 1])["permissions"]["deny"])

    def test_missing_cli_fails(self) -> None:
        # Hide any real CLI, which would otherwise run the job for real.
        with mock.patch.dict(os.environ, {"PATH": str(self.root), "AGENT_RUNNER_ANTIGRAVITY_BIN": ""}):
            invocation, result, call = self.run_agy(gemini_stream())
        self.assertEqual(invocation.status, "failed")
        self.assertIn("Antigravity CLI not found", result["error"]["message"])
        self.assertIsNone(call)

    def test_the_cli_wins_over_the_launcher_of_the_desktop_application(self) -> None:
        home = self.root / "home"
        launcher, own = home / ".antigravity" / "antigravity" / "bin" / "agy", home / ".local" / "bin" / "agy"
        for path in (launcher, own):
            path.parent.mkdir(parents=True)
            path.write_text("#!/bin/sh\n")
            path.chmod(0o755)
        with mock.patch.object(Path, "home", return_value=home), \
                mock.patch.dict(os.environ, {"AGENT_RUNNER_ANTIGRAVITY_BIN": "", "PATH": str(launcher.parent)}):
            self.assertEqual(vendor_gemini.binary(), str(own))
            with mock.patch.dict(os.environ, {"PATH": str(self.cli_dir)}):
                self.assertEqual(vendor_gemini.binary(), str(self.agy_bin))
            own.unlink()
            self.assertEqual(vendor_gemini.binary(), str(launcher))
            with mock.patch.dict(os.environ, {"AGENT_RUNNER_ANTIGRAVITY_BIN": "/named/agy"}):
                self.assertEqual(vendor_gemini.binary(), "/named/agy")

    def test_gemini_resume_session_passes_conversation_and_omits_repeated_instructions(self) -> None:
        path = self.write_task(self.task_value(
            job={"id": "002-implementation", "prompt": "Apply reduction cuts.", "persist_session": True, "resume_session": "conv-prev-42"},
            agent={"model": "gemini-4-neon", "reasoning_effort": "high", "developer_instructions": "You are worker."},
            permissions={"sandbox_mode": "workspace_write", "approval_policy": "never", "network_access": False},
        ))
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_RESPONSE": gemini_stream(conversation_id="conv-prev-42")}):
            invocation = runner.run_invocation(str(path))
        self.assertEqual(invocation.status, "completed")
        call = json.loads(self.log.read_text())
        self.assertIn("--conversation", call["argv"])
        self.assertEqual(call["argv"][call["argv"].index("--conversation") + 1], "conv-prev-42")
        message = json.loads(call["stdin"].splitlines()[0])["message"]["content"]
        self.assertIn("Apply reduction cuts.", message)
        self.assertNotIn("You are worker.", message)

    @unittest.skipUnless(sys.platform == "linux", "PR_SET_PDEATHSIG is Linux-only")
    def test_sigkill_on_parent_kills_agent_runner_and_its_detached_cli_child(self) -> None:
        cli_pid_file = self.root / "cli.pid"
        runner_pid_file = self.root / "runner.pid"
        slow_cli = self.root / "slow-claude"
        slow_cli.write_text(
            f"#!{sys.executable}\n"
            "import os, pathlib, time\n"
            f"pathlib.Path({str(cli_pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        slow_cli.chmod(0o755)
        task_path = self.write_task(self.task_value())
        parent_script = self.root / "parent.py"
        runner_script = Path(__file__).resolve().parents[1] / "agent_runner.py"
        parent_script.write_text(
            f"import pathlib, subprocess, sys\n"
            f"child = subprocess.Popen([sys.executable, {str(runner_script)!r}, {str(task_path)!r}])\n"
            f"pathlib.Path({str(runner_pid_file)!r}).write_text(str(child.pid), encoding='utf-8')\n"
            "child.wait()\n",
            encoding="utf-8",
        )
        env = {**os.environ, "AGENT_RUNNER_CLAUDE_BIN": str(slow_cli)}
        parent = subprocess.Popen([sys.executable, str(parent_script)], env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 10.0
            while (not cli_pid_file.is_file() or not runner_pid_file.is_file()) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(cli_pid_file.is_file())
            cli_pid = int(cli_pid_file.read_text(encoding="utf-8").strip())
            runner_pid = int(runner_pid_file.read_text(encoding="utf-8").strip())
            parent.kill()
            parent.wait(timeout=5)
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                alive = []
                for pid in (runner_pid, cli_pid):
                    try:
                        os.kill(pid, 0)
                        alive.append(pid)
                    except ProcessLookupError:
                        pass
                if not alive:
                    break
                time.sleep(0.05)
            for pid in (runner_pid, cli_pid):
                with self.assertRaises(ProcessLookupError, msg=f"pid {pid} survived parent SIGKILL"):
                    os.kill(pid, 0)
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait()
            for stream in (parent.stdout, parent.stderr):
                if stream is not None:
                    stream.close()
            for pid_file in (runner_pid_file, cli_pid_file):
                if pid_file.is_file():
                    with contextlib.suppress(ValueError, ProcessLookupError, OSError):
                        os.kill(int(pid_file.read_text(encoding="utf-8").strip()), signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
