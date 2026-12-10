from __future__ import annotations

import hashlib
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_runner as runner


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


def event(method: str, payload: object) -> SimpleNamespace:
    return SimpleNamespace(method=method, payload=payload)


def usage_event(
    last_total: int,
    window: int | None = 100,
    input_tokens: int | None = None,
    accumulated_total: int | None = None,
) -> SimpleNamespace:
    last_breakdown = SimpleNamespace(
        input_tokens=last_total if input_tokens is None else input_tokens,
        cached_input_tokens=0,
        cache_write_input_tokens=0,
        output_tokens=0,
        reasoning_output_tokens=0,
        total_tokens=last_total,
    )
    total = last_total if accumulated_total is None else accumulated_total
    total_breakdown = SimpleNamespace(
        input_tokens=total if input_tokens is None else input_tokens,
        cached_input_tokens=0,
        cache_write_input_tokens=0,
        output_tokens=0,
        reasoning_output_tokens=0,
        total_tokens=total,
    )
    usage = SimpleNamespace(
        last=last_breakdown,
        total=total_breakdown,
        model_context_window=window,
    )
    return event("thread/tokenUsage/updated", SimpleNamespace(token_usage=usage))


def message_event(value: dict[str, object]) -> SimpleNamespace:
    item = SimpleNamespace(
        root=SimpleNamespace(type="agentMessage", phase="final_answer", text=json.dumps(value))
    )
    return event("item/completed", SimpleNamespace(item=item))


def delta_event(text: str) -> SimpleNamespace:
    return event("item/agentMessage/delta", SimpleNamespace(delta=text))


def completed_event(status: str = "completed", error: str | None = None) -> SimpleNamespace:
    error_value = SimpleNamespace(message=error) if error else None
    turn = SimpleNamespace(status=SimpleNamespace(value=status), error=error_value)
    return event("turn/completed", SimpleNamespace(turn=turn))


class FakeTurn:
    def __init__(
        self,
        turn_id: str,
        events: list[SimpleNamespace],
        *,
        stall: bool = False,
        complete_on_interrupt: bool = False,
        on_stream: object = None,
    ) -> None:
        self.id = turn_id
        self.events = events
        self.stall = stall
        self.complete_on_interrupt = complete_on_interrupt
        self.on_stream = on_stream
        self.steer_inputs: list[str] = []
        self.interrupt_count = 0

    async def steer(self, value: str) -> None:
        self.steer_inputs.append(value)

    async def interrupt(self) -> None:
        self.interrupt_count += 1

    async def stream(self):
        if self.on_stream:
            self.on_stream()
        for item in self.events:
            yield item
        if self.complete_on_interrupt:
            while self.interrupt_count == 0:
                await asyncio.sleep(0.001)
            yield completed_event("interrupted")
        if self.stall:
            await asyncio.Event().wait()


class FakeThread:
    def __init__(self, thread_id: str, turn: FakeTurn, owner: "FakeCodex") -> None:
        self.id = thread_id
        self._turn = turn
        self._owner = owner

    async def turn(self, prompt: str, **kwargs: object) -> FakeTurn:
        self._owner.turn_calls.append((prompt, kwargs))
        return self._turn


class FakeCodex:
    def __init__(
        self,
        config: object,
        scenarios: list[dict[str, object]],
        *,
        enter_error: Exception | None = None,
        on_enter: object = None,
    ) -> None:
        self.config = config
        self.scenarios = list(scenarios)
        self.enter_error = enter_error
        self.on_enter = on_enter
        self.thread_calls: list[dict[str, object]] = []
        self.resume_calls: list[tuple[str, dict[str, object]]] = []
        self.turn_calls: list[tuple[str, dict[str, object]]] = []
        self.turns: list[FakeTurn] = []
        self.closed = False

    async def __aenter__(self) -> "FakeCodex":
        if self.on_enter:
            self.on_enter()
        if self.enter_error:
            raise self.enter_error
        return self

    async def thread_start(self, **kwargs: object) -> FakeThread:
        index = len(self.thread_calls) + len(self.resume_calls) + 1
        self.thread_calls.append(kwargs)
        scenario = self.scenarios.pop(0)
        turn = FakeTurn(
            f"turn-{index}",
            scenario.get("events", []),
            stall=bool(scenario.get("stall", False)),
            complete_on_interrupt=bool(scenario.get("complete_on_interrupt", False)),
            on_stream=scenario.get("on_stream"),
        )
        self.turns.append(turn)
        return FakeThread(f"thread-{index}", turn, self)

    async def thread_resume(self, thread_id: str, **kwargs: object) -> FakeThread:
        index = len(self.thread_calls) + len(self.resume_calls) + 1
        self.resume_calls.append((thread_id, kwargs))
        scenario = self.scenarios.pop(0)
        turn = FakeTurn(
            f"turn-{index}",
            scenario.get("events", []),
            stall=bool(scenario.get("stall", False)),
            complete_on_interrupt=bool(scenario.get("complete_on_interrupt", False)),
            on_stream=scenario.get("on_stream"),
        )
        self.turns.append(turn)
        return FakeThread(thread_id, turn, self)

    async def close(self) -> None:
        self.closed = True


class Factory:
    def __init__(self, scenarios: list[dict[str, object]], **kwargs: object) -> None:
        self.scenarios = scenarios
        self.kwargs = kwargs
        self.instances: list[FakeCodex] = []

    def __call__(self, config: object) -> FakeCodex:
        instance = FakeCodex(config, self.scenarios, **self.kwargs)
        self.instances.append(instance)
        return instance


class RunnerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.cli_dir = self.root / "bin"
        self.cli_dir.mkdir()
        self.codex_bin = self.cli_dir / "codex"
        self.codex_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.codex_bin.chmod(0o755)
        path_patch = mock.patch.dict(
            os.environ, {"PATH": f"{self.cli_dir}{os.pathsep}{os.environ.get('PATH', '')}"}
        )
        path_patch.start()
        self.addCleanup(path_patch.stop)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def task_value(self, **updates: object) -> dict[str, object]:
        value: dict[str, object] = {
            "kind": "agent-task",
            "schema_version": 2,
            "job": {"id": "job-1", "prompt": "Do one focused thing."},
            "workspace": {"cwd": str(self.workspace)},
            "agent": {"model": "gpt-test", "reasoning_effort": "high"},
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

    def run_with(self, scenarios: list[dict[str, object]], **kwargs: object):
        path = self.write_task(kwargs.pop("task", None))
        factory = Factory(scenarios, **kwargs)
        invocation = runner.run_invocation(str(path), sdk_factory=factory)
        result = yaml.safe_load(invocation.path.read_text(encoding="utf-8"))
        return invocation, result, factory.instances[0], path


class ValidationTests(RunnerTestCase):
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


class ResultAndSdkTests(RunnerTestCase):
    def test_installed_codex_is_passed_to_sdk_and_recorded(self) -> None:
        invocation, result, codex, _ = self.run_with(
            [{"events": [message_event(worker_output()), completed_event()]}]
        )
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(codex.config.codex_bin, str(self.codex_bin.resolve()))
        self.assertEqual(result["runner"]["codex_bin"], codex.config.codex_bin)

    def test_missing_codex_fails_without_starting_bundled_runtime(self) -> None:
        path = self.write_task()
        factory = Factory([])
        with mock.patch.dict(os.environ, {"PATH": str(self.workspace)}):
            invocation = runner.run_invocation(str(path), sdk_factory=factory)
        result = yaml.safe_load(invocation.path.read_text(encoding="utf-8"))
        self.assertEqual(invocation.status, "failed")
        self.assertIn("Codex CLI not found on PATH", result["error"]["message"])
        self.assertEqual(factory.instances, [])
        self.assertIsNone(result["runner"]["codex_bin"])

    def test_agent_message_deltas_use_rate_limited_result_heartbeats(self) -> None:
        writes = 0
        original_write = runner.AtomicResultWriter.write

        def counting_write(writer: runner.AtomicResultWriter, result: dict[str, object]) -> None:
            nonlocal writes
            writes += 1
            original_write(writer, result)  # type: ignore[arg-type]

        events = [delta_event("x") for _ in range(100)]
        events.extend([message_event(worker_output()), completed_event()])
        with mock.patch.object(runner.AtomicResultWriter, "write", new=counting_write):
            invocation, _, _, _ = self.run_with([{"events": events}])
        self.assertEqual(invocation.status, "completed")
        self.assertLess(writes, 20)

    def test_task_hash_nonmutation_unique_results_and_early_running(self) -> None:
        path = self.write_task()
        original = path.read_bytes()
        observed_statuses: list[str] = []

        def on_enter() -> None:
            result_paths = list((self.root / "results").glob("*.yaml"))
            observed_statuses.append(yaml.safe_load(result_paths[-1].read_text())["execution"]["status"])

        scenario = [{"events": [message_event(worker_output()), completed_event()]}]
        first_factory = Factory(scenario, on_enter=on_enter)
        first = runner.run_invocation(str(path), sdk_factory=first_factory)
        second_factory = Factory(
            [{"events": [message_event(worker_output()), completed_event()]}]
        )
        second = runner.run_invocation(str(path), sdk_factory=second_factory)
        self.assertNotEqual(first.path, second.path)
        self.assertEqual(observed_statuses, ["running"])
        self.assertEqual(path.read_bytes(), original)
        first_result = yaml.safe_load(first.path.read_text())
        self.assertEqual(first_result["task"]["sha256"], hashlib.sha256(original).hexdigest())
        self.assertFalse(list((self.root / "results").glob(".*.tmp")))

    def test_exact_read_only_sdk_mapping_and_deny_all_at_both_boundaries(self) -> None:
        invocation, result, codex, _ = self.run_with(
            [{"events": [message_event(worker_output()), completed_event()]}]
        )
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(codex.config.config_overrides, ("agents.enabled=false",))
        self.assertEqual(len(codex.thread_calls), 1)
        thread_call = codex.thread_calls[0]
        self.assertIs(thread_call["approval_mode"], runner.ApprovalMode.deny_all)
        self.assertIs(thread_call["sandbox"], runner.Sandbox.read_only)
        self.assertTrue(thread_call["ephemeral"])
        self.assertTrue(invocation.path.with_suffix(".events.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(thread_call["model"], "gpt-test")
        self.assertEqual(thread_call["cwd"], str(self.workspace))
        self.assertIn("Do not create subagents", thread_call["developer_instructions"])
        prompt, turn_call = codex.turn_calls[0]
        self.assertIn("Do one focused thing", prompt)
        self.assertIs(turn_call["approval_mode"], runner.ApprovalMode.deny_all)
        self.assertIs(turn_call["sandbox"], runner.Sandbox.read_only)
        self.assertEqual(turn_call["effort"], "high")
        self.assertIs(turn_call["output_schema"], runner.WORKER_OUTPUT_SCHEMA)
        self.assertEqual(result["approval"]["requested"], False)
        self.assertTrue(codex.closed)

    def test_workspace_and_full_access_mappings(self) -> None:
        workspace_task = self.task_value()
        workspace_task["permissions"].update(  # type: ignore[union-attr]
            {"sandbox_mode": "workspace_write", "network_access": False}
        )
        _, _, codex, _ = self.run_with(
            [{"events": [message_event(worker_output()), completed_event()]}],
            task=workspace_task,
        )
        self.assertEqual(codex.config.config_overrides, ("agents.enabled=false",))
        self.assertIs(codex.thread_calls[0]["sandbox"], runner.Sandbox.workspace_write)

        full_task = self.task_value()
        full_task["permissions"].update(  # type: ignore[union-attr]
            {"sandbox_mode": "danger_full_access", "network_access": True}
        )
        _, _, full_codex, _ = self.run_with(
            [{"events": [message_event(worker_output()), completed_event()]}],
            task=full_task,
        )
        self.assertEqual(full_codex.config.config_overrides, ("agents.enabled=false",))
        self.assertIs(full_codex.thread_calls[0]["sandbox"], runner.Sandbox.full_access)

    def test_invalid_task_still_has_structurally_valid_result_without_sdk(self) -> None:
        path = self.write_task({"kind": "wrong"})
        factory = Factory([])
        invocation = runner.run_invocation(str(path), sdk_factory=factory)
        result = yaml.safe_load(invocation.path.read_text())
        self.assertEqual(invocation.status, "invalid_task")
        self.assertEqual(result["kind"], "agent-result")
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["execution"]["status"], "invalid_task")
        self.assertIsNotNone(result["execution"]["finished_at"])
        self.assertEqual(factory.instances, [])


class SupervisionTests(RunnerTestCase):
    def test_only_last_turn_usage_controls_context_pressure(self) -> None:
        scenarios = [
            {
                "events": [
                    usage_event(50, accumulated_total=95),
                    message_event(worker_output()),
                    completed_event(),
                ]
            }
        ]
        invocation, result, codex, _ = self.run_with(scenarios)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(result["attempts"][0]["context_peak_tokens"], 50)
        self.assertEqual(result["attempts"][0]["context_peak_percent"], 50.0)
        self.assertEqual(codex.turns[0].steer_inputs, [])
        self.assertEqual(codex.turns[0].interrupt_count, 0)

    def test_checkpoint_rotates_to_fresh_ephemeral_thread_with_only_handoff(self) -> None:
        checkpoint = worker_output(
            "checkpoint", summary="checkpoint summary", remaining=["finish it"]
        )
        scenarios = [
            {
                "events": [
                    usage_event(75),
                    message_event(checkpoint),
                    completed_event(),
                ]
            },
            {
                "events": [
                    usage_event(20),
                    message_event(worker_output()),
                    completed_event(),
                ]
            },
        ]
        invocation, result, codex, _ = self.run_with(scenarios)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual([call["ephemeral"] for call in codex.thread_calls], [True, True])
        self.assertEqual([a["thread_id"] for a in result["attempts"]], ["thread-1", "thread-2"])
        self.assertEqual(codex.turns[0].steer_inputs, [runner.CHECKPOINT_STEER])
        second_prompt = codex.turn_calls[1][0]
        self.assertIn("structured_checkpoint", second_prompt)
        self.assertIn("checkpoint summary", second_prompt)
        self.assertNotIn("dialogue history", json.dumps(checkpoint))
        self.assertEqual(result["attempts"][0]["checkpoint"]["status"], "checkpoint")

    def test_hard_limit_interrupts_then_rotates_after_terminal(self) -> None:
        scenarios = [
            {
                "events": [
                    delta_event("partial durable work"),
                    usage_event(95, window=None),
                    completed_event("interrupted"),
                ]
            },
            {"events": [message_event(worker_output()), completed_event()]},
        ]
        invocation, result, codex, _ = self.run_with(scenarios)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(codex.turns[0].interrupt_count, 1)
        self.assertEqual(codex.turns[0].steer_inputs, [runner.CHECKPOINT_STEER])
        self.assertEqual(result["attempts"][0]["context_peak_tokens"], 95)
        self.assertEqual(result["attempts"][0]["context_peak_percent"], 0.0)
        self.assertEqual(result["attempts"][0]["status"], "interrupted_for_context")
        self.assertIn("partial durable work", codex.turn_calls[1][0])

    def test_failed_terminal_status_overrides_valid_completed_output(self) -> None:
        scenarios = [
            {
                "events": [
                    message_event(worker_output()),
                    completed_event("failed", "terminal failure"),
                ]
            }
        ]
        invocation, result, _, _ = self.run_with(scenarios)
        self.assertEqual(invocation.status, "failed")
        self.assertIsNone(result["outcome"])
        self.assertEqual(result["attempts"][0]["status"], "failed")
        self.assertIn("terminal failure", result["error"]["message"])

    def test_unexpected_interrupted_status_overrides_completed_output(self) -> None:
        scenarios = [
            {"events": [message_event(worker_output()), completed_event("interrupted")]}
        ]
        invocation, result, _, _ = self.run_with(scenarios)
        self.assertEqual(invocation.status, "interrupted")
        self.assertIsNone(result["outcome"])
        self.assertEqual(result["attempts"][0]["status"], "interrupted")

    def test_context_interrupted_completed_output_is_only_fallback_carry(self) -> None:
        task = self.task_value()
        task["supervision"]["max_attempts"] = 1  # type: ignore[index]
        scenarios = [
            {
                "events": [
                    usage_event(95),
                    message_event(worker_output()),
                    completed_event("interrupted"),
                ]
            }
        ]
        invocation, result, _, _ = self.run_with(scenarios, task=task)
        self.assertEqual(invocation.status, "context_exhausted")
        self.assertIsNone(result["outcome"])
        self.assertEqual(
            result["attempts"][0]["checkpoint"]["kind"],
            "fallback_partial_agent_output",
        )

    def test_context_interrupted_checkpoint_is_rotation_carry_only(self) -> None:
        checkpoint = worker_output(
            "checkpoint", summary="safe handoff", remaining=["continue"]
        )
        scenarios = [
            {
                "events": [
                    usage_event(95),
                    message_event(checkpoint),
                    completed_event("interrupted"),
                ]
            },
            {"events": [message_event(worker_output()), completed_event()]},
        ]
        invocation, result, codex, _ = self.run_with(scenarios)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(result["attempts"][0]["status"], "interrupted_for_context")
        self.assertEqual(result["attempts"][0]["checkpoint"]["status"], "checkpoint")
        self.assertIn("safe handoff", codex.turn_calls[1][0])
        self.assertEqual(result["outcome"]["status"], "completed")

    def test_checkpoint_grace_interrupts_and_waits_for_terminal_before_rotation(self) -> None:
        task = self.task_value()
        task["supervision"]["context"]["checkpoint_grace_seconds"] = 0.02  # type: ignore[index]
        scenarios = [
            {"events": [usage_event(65)], "complete_on_interrupt": True},
            {"events": [message_event(worker_output()), completed_event()]},
        ]
        invocation, result, codex, _ = self.run_with(scenarios, task=task)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(codex.turns[0].interrupt_count, 1)
        self.assertEqual(result["attempts"][0]["status"], "interrupted_for_context")
        self.assertEqual(len(codex.thread_calls), 2)

    def test_nonterminal_context_interrupt_does_not_start_next_attempt(self) -> None:
        scenarios = [
            {"events": [usage_event(95)]},
            {"events": [message_event(worker_output()), completed_event()]},
        ]
        invocation, result, codex, _ = self.run_with(scenarios)
        self.assertEqual(invocation.status, "failed")
        self.assertEqual(len(codex.thread_calls), 1)
        self.assertEqual(result["attempts"][0]["status"], "failed")

    def test_max_attempts_yields_context_exhausted(self) -> None:
        task = self.task_value()
        task["supervision"]["max_attempts"] = 2  # type: ignore[index]
        scenarios = [
            {"events": [usage_event(95), completed_event("interrupted")]},
            {"events": [usage_event(95), completed_event("interrupted")]},
        ]
        invocation, result, codex, _ = self.run_with(scenarios, task=task)
        self.assertEqual(invocation.status, "context_exhausted")
        self.assertEqual(len(result["attempts"]), 2)
        self.assertEqual(len(codex.thread_calls), 2)
        self.assertEqual(result["error"]["type"], "context_exhausted")

    def test_usage_is_aggregated_from_final_attempt_totals(self) -> None:
        first = worker_output("checkpoint", remaining=["continue"])
        scenarios = [
            {"events": [usage_event(40, input_tokens=40), message_event(first), completed_event()]},
            {"events": [usage_event(30, input_tokens=30), message_event(worker_output()), completed_event()]},
        ]
        _, result, _, _ = self.run_with(scenarios)
        self.assertEqual(result["usage"]["input_tokens"], 70)
        self.assertEqual(result["usage"]["total_tokens"], 70)
        self.assertEqual(result["attempts"][0]["context_peak_tokens"], 40)
        self.assertEqual(result["attempts"][0]["context_peak_percent"], 40.0)

    def test_signal_interrupts_active_turn_and_closes_sdk(self) -> None:
        state = runner.SignalState()

        def trigger() -> None:
            state.triggered = "SIGTERM"

        path = self.write_task()
        factory = Factory([{"events": [], "stall": True, "on_stream": trigger}])
        invocation = runner.run_invocation(str(path), sdk_factory=factory, signals=state)
        result = yaml.safe_load(invocation.path.read_text())
        codex = factory.instances[0]
        self.assertEqual(invocation.status, "interrupted")
        self.assertEqual(result["error"]["message"], "received SIGTERM")
        self.assertEqual(codex.turns[0].interrupt_count, 1)
        self.assertTrue(codex.closed)

    def test_sdk_initialization_error_closes_and_finalizes(self) -> None:
        path = self.write_task()
        factory = Factory([], enter_error=RuntimeError("no auth"))
        invocation = runner.run_invocation(str(path), sdk_factory=factory)
        result = yaml.safe_load(invocation.path.read_text())
        self.assertEqual(invocation.status, "failed")
        self.assertIn("no auth", result["error"]["message"])
        self.assertTrue(factory.instances[0].closed)

    def test_sdk_factory_constructor_error_finalizes_existing_result(self) -> None:
        path = self.write_task()

        def broken_factory(_config: object) -> FakeCodex:
            raise RuntimeError("constructor failed")

        invocation = runner.run_invocation(str(path), sdk_factory=broken_factory)
        result = yaml.safe_load(invocation.path.read_text())
        self.assertEqual(invocation.status, "failed")
        self.assertEqual(result["execution"]["status"], "failed")
        self.assertIn("constructor failed", result["error"]["message"])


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
        fixture = Path(__file__).with_name("subprocess_fixture.py")
        process = subprocess.Popen(
            [sys.executable, str(fixture), "signal", str(path), str(ready)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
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
                "hold-lock",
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

    def test_write_lock_contention_never_starts_sdk(self) -> None:
        task = self.task_value()
        task["permissions"].update(  # type: ignore[union-attr]
            {"sandbox_mode": "workspace_write", "network_access": False}
        )
        path = self.write_task(task)
        held = runner.WorktreeLock(str(self.workspace))
        self.assertTrue(held.acquire())
        try:
            factory = Factory([])
            invocation = runner.run_invocation(str(path), sdk_factory=factory)
        finally:
            held.release()
        result = yaml.safe_load(invocation.path.read_text())
        self.assertEqual(invocation.status, "worktree_locked")
        self.assertEqual(factory.instances, [])
        self.assertFalse((self.workspace / "run.yaml").exists())

    def test_read_only_does_not_acquire_lock(self) -> None:
        path = self.write_task()
        factory = Factory([{"events": [message_event(worker_output()), completed_event()]}])
        with mock.patch.object(runner.WorktreeLock, "acquire", side_effect=AssertionError("lock")):
            invocation = runner.run_invocation(str(path), sdk_factory=factory)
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


FAKE_CLAUDE = """#!{python}
import json, os, signal, sys, time
from pathlib import Path

time.sleep(float(os.environ.get("FAKE_CLAUDE_DELAY", "0")))
Path(os.environ["FAKE_CLAUDE_LOG"]).write_text(json.dumps(
    {{"argv": sys.argv[1:], "stdin": sys.stdin.readline(), "cwd": os.getcwd(),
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
        "modelUsage": {"claude-opus-5-5": {"contextWindow": 1000000}},
    }
    value.update(updates)
    return value


class ClaudeEngineTests(RunnerTestCase):
    def setUp(self) -> None:
        super().setUp()
        claude_bin = self.cli_dir / "claude"
        claude_bin.write_text(FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
        claude_bin.chmod(0o755)
        self.claude_bin = claude_bin
        self.log = self.root / "claude-call.json"
        env_patch = mock.patch.dict(os.environ, {"FAKE_CLAUDE_LOG": str(self.log)})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        os.environ.pop("AGENT_RUNNER_CLAUDE_BIN", None)

    def claude_task(self, sandbox_mode: str = "read_only") -> dict[str, object]:
        return self.task_value(
            agent={"model": "claude-opus-5-5", "reasoning_effort": "high"},
            permissions={
                "sandbox_mode": sandbox_mode,
                "approval_policy": "never",
                "network_access": sandbox_mode == "danger_full_access",
            },
        )

    def run_claude(self, response: object, task: dict[str, object] | None = None, **kwargs: object):
        path = self.write_task(task or self.claude_task())
        factory = Factory([])
        payload = response if isinstance(response, str) else json.dumps(response)
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_RESPONSE": payload}):
            invocation = runner.run_invocation(str(path), sdk_factory=factory, **kwargs)
        self.assertEqual(factory.instances, [])
        result = yaml.safe_load(invocation.path.read_text(encoding="utf-8"))
        call = json.loads(self.log.read_text()) if self.log.exists() else None
        return invocation, result, call

    @staticmethod
    def option(argv: list[str], name: str) -> str:
        return argv[argv.index(name) + 1]

    def test_read_only_job_runs_sandboxed_headless_claude(self) -> None:
        invocation, result, call = self.run_claude(claude_response())
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(result["outcome"], worker_output())
        argv = call["argv"]
        self.assertEqual(argv[0], "-p")
        self.assertEqual(self.option(argv, "--model"), "claude-opus-5-5")
        self.assertEqual(self.option(argv, "--effort"), "high")
        self.assertEqual(self.option(argv, "--tools"), "Read,Grep,Glob,Bash")
        self.assertEqual(self.option(argv, "--permission-mode"), "default")
        self.assertEqual(self.option(argv, "--permission-prompts"), "none")
        self.assertEqual(json.loads(self.option(argv, "--json-schema")), runner.WORKER_OUTPUT_SCHEMA)
        self.assertIn("Do not create subagents", self.option(argv, "--append-system-prompt"))
        self.assertIn("without `$?`", self.option(argv, "--append-system-prompt"))
        self.assertIn("--strict-mcp-config", argv)
        self.assertIn("--no-session-persistence", argv)
        self.assertIn("--disable-slash-commands", argv)
        self.assertEqual(call["runner_job"], "1")
        sandbox = json.loads(self.option(argv, "--settings"))["sandbox"]
        self.assertEqual(sandbox["filesystem"], {"denyWrite": [str(self.workspace.resolve())]})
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

    def test_writer_cannot_write_its_run_directory(self) -> None:
        job = self.root / "run" / "jobs" / "002-implementation"
        job.mkdir(parents=True)
        (self.root / "run" / "run.yaml").write_text("kind: develop-task-run\n")
        filesystem = runner._writer_sandbox_filesystem(job / "task.yaml")
        self.assertIn(str((self.root / "run").resolve()), filesystem["denyWrite"])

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


# A Claude or Antigravity CLI that plays one scripted session per call: each step prints
# an event, reads the next message on its input, or waits to be stopped.
SCRIPTED_CLI = """#!{python}
import json, os, sys, time
calls = os.environ["FAKE_CALLS"]
number = sum(1 for _ in open(calls)) if os.path.exists(calls) else 0
record = {{"argv": sys.argv[1:], "cwd": os.getcwd(), "message": json.loads(sys.stdin.readline()),
          "compact_window": os.environ.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW"), "later": []}}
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


def claude_step(context: int, text: str = "", session: str = "session-1") -> dict[str, object]:
    return {"type": "assistant", "session_id": session, "message": {
        "content": [{"type": "text", "text": text}] if text else [],
        "usage": {"input_tokens": 1, "cache_read_input_tokens": context - 1}}}


def agy_step(context: int, text: str = "") -> dict[str, object]:
    return {"event": "step_update", "step_update": {
        "conversation_id": "conversation-1", "step_type": "agent_response", "text_delta": text,
        "usage": {"input_tokens": 1, "cache_read_tokens": context - 1}}}


class CliSupervisionTests(RunnerTestCase):
    """The task's budget is soft 60, hard 70, grace 1 second, two attempts."""

    def run_script(self, model: str, script: list[list[object]], grace: int = 1):
        cli = self.cli_dir / "scripted"
        cli.write_text(SCRIPTED_CLI.format(python=sys.executable), encoding="utf-8")
        cli.chmod(0o755)
        (self.root / "script.json").write_text(json.dumps(script), encoding="utf-8")
        calls = self.root / "calls.jsonl"
        path = self.write_task(self.task_value(
            agent={"model": model, "reasoning_effort": "high"},
            supervision={"context": {"soft_limit_tokens": 60, "hard_limit_tokens": 70, "checkpoint_grace_seconds": grace},
                         "max_attempts": 2}))
        with mock.patch.dict(os.environ, {
            "AGENT_RUNNER_CLAUDE_BIN": str(cli), "AGENT_RUNNER_ANTIGRAVITY_BIN": str(cli),
            "FAKE_CALLS": str(calls), "FAKE_SCRIPT": str(self.root / "script.json"),
        }):
            invocation = runner.run_invocation(str(path), sdk_factory=Factory([]))
        result = yaml.safe_load(invocation.path.read_text(encoding="utf-8"))
        calls_made = [json.loads(line) for line in calls.read_text().splitlines()]
        for number, call in enumerate(calls_made):
            later = Path(f"{calls}.later-{number}")
            call["later"] = [json.loads(line) for line in later.read_text().splitlines()] if later.exists() else []
        return invocation, result, calls_made

    def test_claude_past_soft_is_asked_for_a_checkpoint_that_starts_the_next_attempt(self) -> None:
        checkpoint = worker_output("checkpoint", summary="checkpoint summary", remaining=["finish it"])
        invocation, result, calls = self.run_script("claude-opus-5-5", [
            [claude_step(65), "read", claude_response(checkpoint)],
            [claude_step(20), claude_response()],
        ])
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
        # Claude's own compaction waits until past the hard limit.
        self.assertEqual(calls[0]["compact_window"], "20070")
        self.assertIn("stream-json", calls[0]["argv"][calls[0]["argv"].index("--input-format") + 1])

    def test_claude_past_hard_without_a_checkpoint_is_stopped_and_its_progress_carried(self) -> None:
        # The grace after the steer is longer than the test, so only the hard limit stops it.
        invocation, result, calls = self.run_script("claude-opus-5-5", [
            [claude_step(55, "partial durable work"), claude_step(75), "wait"],
            [claude_response()],
        ], grace=60)
        self.assertEqual(invocation.status, "completed")
        self.assertEqual(result["attempts"][0]["status"], "interrupted_for_context")
        self.assertEqual(result["attempts"][0]["checkpoint"]["kind"], "fallback_partial_agent_output")
        self.assertGreater(result["attempts"][0]["token_usage"]["total"]["input_tokens"], 0)
        self.assertIn("partial durable work", calls[1]["message"]["message"]["content"])

    def test_gemini_readonly_past_hard_with_empty_output_stops_without_blind_retries(self) -> None:
        invocation, result, calls = self.run_script("gemini-4-carbon", [
            [agy_step(75, ""), "wait"],
            [agy_step(75, "should not run"), "wait"],
        ])
        self.assertEqual(invocation.status, "context_exhausted")
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(result["attempts"]), 1)
        self.assertEqual(result["attempts"][0]["token_usage"]["total"]["input_tokens"], 75)

    def test_gemini_gets_no_steer_and_runs_out_of_attempts_past_hard(self) -> None:
        invocation, result, calls = self.run_script("gemini-4-carbon", [
            [agy_step(65, "first half"), "read", agy_step(75), "wait"],
            [agy_step(75), "wait"],
        ])
        self.assertEqual(invocation.status, "context_exhausted")
        self.assertEqual([a["status"] for a in result["attempts"]], ["interrupted_for_context"] * 2)
        self.assertEqual([call["later"] for call in calls], [[], []])
        self.assertIn("first half", calls[1]["message"]["message"]["content"])
        self.assertEqual(result["attempts"][0]["thread_id"], "conversation-1")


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

    def run_agy(self, response: str, sandbox_mode: str = "read_only", effort: str = "xhigh", **workspace: object):
        path = self.write_task(self.task_value(
            agent={"model": "gemini-4-carbon", "reasoning_effort": effort, "developer_instructions": "You review."},
            workspace={"cwd": str(self.workspace), **workspace},
            permissions={"sandbox_mode": sandbox_mode, "approval_policy": "never",
                         "network_access": sandbox_mode == "danger_full_access"},
        ))
        factory = Factory([])
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_RESPONSE": response}):
            invocation = runner.run_invocation(str(path), sdk_factory=factory)
        self.assertEqual(factory.instances, [])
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
            "--dangerously-skip-permissions", "--disable-slash-commands", "--sandbox", "--add-dir", str(evidence),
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

    def test_missing_cli_fails(self) -> None:
        home = self.root / "home"
        home.mkdir()
        # Hide any real CLI, which would otherwise run the job for real.
        with mock.patch.dict(os.environ, {"PATH": str(self.root), "AGENT_RUNNER_ANTIGRAVITY_BIN": ""}), \
                mock.patch.object(Path, "home", return_value=home):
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
            self.assertEqual(runner.run_manifest.antigravity_binary(), str(own))
            with mock.patch.dict(os.environ, {"PATH": str(self.cli_dir)}):
                self.assertEqual(runner.run_manifest.antigravity_binary(), str(self.agy_bin))
            own.unlink()
            self.assertEqual(runner.run_manifest.antigravity_binary(), str(launcher))
            with mock.patch.dict(os.environ, {"AGENT_RUNNER_ANTIGRAVITY_BIN": "/named/agy"}):
                self.assertEqual(runner.run_manifest.antigravity_binary(), "/named/agy")

    def test_gemini_resume_session_passes_conversation_and_omits_repeated_instructions(self) -> None:
        path = self.write_task(self.task_value(
            job={"id": "002-implementation", "prompt": "Apply reduction cuts.", "persist_session": True, "resume_session": "conv-prev-42"},
            agent={"model": "gemini-4-neon", "reasoning_effort": "high", "developer_instructions": "You are worker."},
            permissions={"sandbox_mode": "workspace_write", "approval_policy": "never", "network_access": False},
        ))
        factory = Factory([])
        with mock.patch.dict(os.environ, {"FAKE_CLAUDE_RESPONSE": gemini_stream(conversation_id="conv-prev-42")}):
            invocation = runner.run_invocation(str(path), sdk_factory=factory)
        self.assertEqual(invocation.status, "completed")
        call = json.loads(self.log.read_text())
        self.assertIn("--conversation", call["argv"])
        self.assertEqual(call["argv"][call["argv"].index("--conversation") + 1], "conv-prev-42")
        message = json.loads(call["stdin"].splitlines()[0])["message"]["content"]
        self.assertIn("Apply reduction cuts.", message)
        self.assertNotIn("You are worker.", message)


class WorkerSessionResumeTests(RunnerTestCase):
    def test_codex_persist_and_resume_session_uses_thread_resume_and_non_ephemeral(self) -> None:
        first_task = self.write_task(self.task_value(
            job={"id": "001-implementation", "prompt": "Initial edit.", "persist_session": True},
        ))
        factory1 = Factory([{"events": [message_event(worker_output()), completed_event()]}])
        inv1 = runner.run_invocation(str(first_task), sdk_factory=factory1)
        self.assertEqual(inv1.status, "completed")
        self.assertFalse(factory1.instances[0].thread_calls[0]["ephemeral"])
        res1 = yaml.safe_load(inv1.path.read_text(encoding="utf-8"))
        self.assertFalse(res1["effective_configuration"]["sdk"]["ephemeral_threads"])

        second_task = self.write_task(self.task_value(
            job={"id": "002-implementation", "prompt": "Follow-up fix.", "persist_session": True, "resume_session": "thread-1"},
        ))
        factory2 = Factory([{"events": [message_event(worker_output()), completed_event()]}])
        inv2 = runner.run_invocation(str(second_task), sdk_factory=factory2)
        self.assertEqual(inv2.status, "completed")
        self.assertEqual(len(factory2.instances[0].resume_calls), 1)
        self.assertEqual(factory2.instances[0].resume_calls[0][0], "thread-1")
        self.assertEqual(factory2.instances[0].thread_calls, [])

    def test_claude_persist_and_resume_session_passes_resume_flag_and_keeps_persistence(self) -> None:
        claude_bin = self.cli_dir / "claude"
        claude_bin.write_text(FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
        claude_bin.chmod(0o755)
        log = self.root / "claude-resume.json"
        path = self.write_task(self.task_value(
            job={"id": "002-implementation", "prompt": "Fix lint.", "persist_session": True, "resume_session": "sess-99"},
            agent={"model": "claude-sonnet-5-5", "reasoning_effort": "high", "developer_instructions": "You are worker."},
            permissions={"sandbox_mode": "workspace_write", "approval_policy": "never", "network_access": False},
        ))
        response = json.dumps({
            "type": "result", "subtype": "success", "is_error": False,
            "session_id": "sess-99", "structured_output": worker_output(),
            "usage": {"input_tokens": 10, "output_tokens": 5},
        })
        with mock.patch.dict(os.environ, {
            "FAKE_CLAUDE_LOG": str(log), "AGENT_RUNNER_CLAUDE_BIN": str(claude_bin), "FAKE_CLAUDE_RESPONSE": response,
        }):
            invocation = runner.run_invocation(str(path), sdk_factory=Factory([]))
        self.assertEqual(invocation.status, "completed")
        call = json.loads(log.read_text())
        self.assertIn("--resume", call["argv"])
        self.assertEqual(call["argv"][call["argv"].index("--resume") + 1], "sess-99")
        self.assertNotIn("--no-session-persistence", call["argv"])
        res = yaml.safe_load(invocation.path.read_text(encoding="utf-8"))
        self.assertTrue(res["effective_configuration"]["claude"]["session_persistence"])


if __name__ == "__main__":
    unittest.main()
