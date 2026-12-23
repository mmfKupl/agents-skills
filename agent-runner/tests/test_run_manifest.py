from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_models
import agent_vendors
import main_chat
import run_manifest
import vendor_claude


class RunManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.job_dir = self.root / "jobs" / "001-preflight"
        self.job_dir.mkdir(parents=True)
        self.task_path = self.job_dir / "task.yaml"
        self.task_path.write_text("kind: agent-task\n", encoding="utf-8")
        self.manifest_path = self.root / "run.yaml"
        self.write_manifest()
        environment = patch.dict(os.environ, {"AGENT_PROJECTS_HOME": str(self.root / "agent-projects")})
        environment.start()
        self.addCleanup(environment.stop)
        for name in agent_vendors.SESSION_VARS:
            os.environ.pop(name, None)
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.root / "claude-home")
        os.environ["ANTIGRAVITY_APP_DATA_DIR"] = str(self.root / "agy-data")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def manifest_value(self) -> dict[str, object]:
        return {
            "kind": "develop-task-run",
            "schema_version": 1,
            "run": {
                "id": "run-1",
                "backend": "runner",
                "workspace": str(self.root),
                "status": "running",
                "started_at": "2026-08-22T10:00:00.000Z",
                "finished_at": None,
            },
            "jobs": [
                {
                    "id": "001-preflight",
                    "role": "preflight-review",
                    "contract_revision": 1,
                    "approved_by_preflight": None,
                    "task_path": str(self.task_path),
                    "result_path": None,
                    "status": "pending",
                    "model": "claude-opus-5-6",
                    "reasoning_effort": "high",
                }
            ],
        }

    def write_manifest(self, value: dict[str, object] | None = None) -> None:
        self.manifest_path.write_text(
            yaml.safe_dump(value or self.manifest_value(), sort_keys=False), encoding="utf-8"
        )

    def write_task_source(
        self,
        job_id: str = "002-implementation",
        *,
        workspace: Path | None = None,
        model: str = "claude-haiku-5-5",
    ) -> Path:
        source_path = self.root / f"{job_id}-draft.yaml"
        task = {
            "kind": "agent-task",
            "schema_version": 2,
            "job": {"id": job_id, "prompt": "Perform the bounded job."},
            "workspace": {"cwd": str(workspace or self.root)},
            "agent": {"model": model, "reasoning_effort": "medium"},
            "permissions": {
                "sandbox_mode": "workspace_write",
                "approval_policy": "never",
                "network_access": False,
            },
            "supervision": {
                "context": {
                    "soft_limit_tokens": 155000,
                    "hard_limit_tokens": 180000,
                    "checkpoint_grace_seconds": 20,
                },
                "max_attempts": 2,
            },
        }
        source_path.write_text(yaml.safe_dump(task, sort_keys=False), encoding="utf-8")
        return source_path

    def write_result(
        self,
        status: str = "completed",
        *,
        task_hash: str | None = None,
        execution_id: str = "execution-1",
    ) -> Path:
        result_dir = self.job_dir / "results"
        result_dir.mkdir(exist_ok=True)
        result_path = result_dir / f"{execution_id}.yaml"
        result = {
            "kind": "agent-result",
            "schema_version": 1,
            "execution": {
                "id": execution_id,
                "status": status,
                "pid": 123,
                "started_at": "2026-08-22T10:00:01.000Z",
                "finished_at": "2026-08-22T10:00:02.000Z",
                "heartbeat_at": "2026-08-22T10:00:02.000Z",
            },
            "task": {
                "path": str(self.task_path),
                "sha256": task_hash or hashlib.sha256(self.task_path.read_bytes()).hexdigest(),
                "job_id": "001-preflight",
            },
            "runner": {},
            "effective_configuration": {},
            "attempts": [],
            "usage": {"total_tokens": 42},
            "outcome": {},
            "approval": {},
            "error": None,
        }
        result_path.write_text(yaml.safe_dump(result, sort_keys=False), encoding="utf-8")
        return result_path.resolve()

    def read_manifest(self) -> dict[str, object]:
        return yaml.safe_load(self.manifest_path.read_text(encoding="utf-8"))

    def init_run(self, **kwargs: str) -> Path:
        path = run_manifest.init_manifest(str(self.root), **kwargs)
        self.addCleanup(shutil.rmtree, path.parent)
        return path

    def read_run(self, path: Path) -> dict:
        return yaml.safe_load(path.read_text(encoding="utf-8"))

    def write_claude_session(self, entries: list[dict[str, object]]) -> None:
        transcript = self.root / "claude-home" / "projects" / "-repo" / "claude-session.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
        os.environ.update({"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "claude-session"})

    def claude_user(self, content: object, uuid: str, **extra: object) -> dict[str, object]:
        return {"type": "user", "uuid": uuid, "message": {"content": content}, **extra}

    def claude_assistant(self, model: str, **extra: object) -> dict[str, object]:
        return {"type": "assistant", "message": {"model": model}, **extra}

    def claude_queued(self, prompt: str, uuid: str, kind: str = "human") -> dict[str, object]:
        return {"type": "attachment", "uuid": uuid, "attachment": {
            "type": "queued_command", "prompt": prompt, "commandMode": "prompt",
            "origin": {"kind": kind},
        }}

    def test_reconcile_marks_job_pending_without_result(self) -> None:
        run_manifest.reconcile_manifest(str(self.manifest_path))
        job = self.read_manifest()["jobs"][0]  # type: ignore[index]
        self.assertEqual(job["status"], "pending")
        self.assertIsNone(job["result_path"])
        self.assertIsNone(job["execution_id"])
        self.assertIsNone(job["usage"])

    def test_reconcile_copies_verified_execution_fields(self) -> None:
        result_path = self.write_result()
        run_manifest.reconcile_manifest(str(self.manifest_path))
        job = self.read_manifest()["jobs"][0]  # type: ignore[index]
        self.assertEqual(job["status"], "completed")
        self.assertEqual(job["result_path"], str(result_path))
        self.assertEqual(job["execution_id"], "execution-1")
        self.assertEqual(job["usage"], {"total_tokens": 42})
        self.assertEqual(list(self.root.glob(".run.yaml.*.tmp")), [])

    def test_reconcile_rejects_tampered_task_hash_without_rewriting_manifest(self) -> None:
        self.write_result(task_hash="0" * 64)
        original = self.manifest_path.read_bytes()
        with self.assertRaisesRegex(agent_models.RunnerError, "hash"):
            run_manifest.reconcile_manifest(str(self.manifest_path))
        self.assertEqual(self.manifest_path.read_bytes(), original)

    def test_reconcile_rejects_multiple_executions_for_one_job(self) -> None:
        self.write_result(execution_id="execution-1")
        self.write_result(execution_id="execution-2")
        with self.assertRaisesRegex(agent_models.RunnerError, "new job directory"):
            run_manifest.reconcile_manifest(str(self.manifest_path))

    def test_reconcile_records_invalid_task_without_worker_job_id(self) -> None:
        result_path = self.write_result(status="invalid_task")
        result = yaml.safe_load(result_path.read_text(encoding="utf-8"))
        result["task"]["job_id"] = None
        result_path.write_text(yaml.safe_dump(result, sort_keys=False), encoding="utf-8")
        run_manifest.reconcile_manifest(str(self.manifest_path))
        job = self.read_manifest()["jobs"][0]  # type: ignore[index]
        self.assertEqual(job["status"], "invalid_task")
        self.assertEqual(job["result_path"], str(result_path))

    def test_new_job_validates_creates_and_registers_task(self) -> None:
        source_path = self.write_task_source()
        task_path = run_manifest.new_job_manifest(
            str(self.manifest_path),
            str(source_path),
            "implementation-worker",
            1,
            "001-preflight",
        )

        expected = (self.root / "jobs" / "002-implementation" / "task.yaml").resolve()
        self.assertEqual(task_path, expected)
        self.assertEqual(task_path.read_bytes(), source_path.read_bytes())
        job = self.read_manifest()["jobs"][1]  # type: ignore[index]
        self.assertEqual(job["id"], "002-implementation")
        self.assertEqual(job["role"], "implementation-worker")
        self.assertEqual(job["requirements_revision"], 1)
        self.assertEqual(job["approved_by_preflight"], "001-preflight")
        self.assertEqual(job["task_path"], str(expected))
        self.assertEqual(job["status"], "pending")
        self.assertEqual(job["model"], "claude-haiku-5-5")
        self.assertEqual(job["requested_model"], "claude-haiku-5-5")
        self.assertEqual(job["selected_model"], "claude-haiku-5-5")
        self.assertIsNone(job["limited_by"])
        self.assertEqual(job["reasoning_effort"], "medium")

    def test_amendments_preserve_history_and_stamp_later_jobs(self) -> None:
        result_path = self.write_result()
        original_task = self.task_path.read_bytes()
        original_result = result_path.read_bytes()
        first = {
            "requirement_id": "R1",
            "before": "Temporary report files are permitted with cleanup.",
            "after": "Generate the report only in memory.",
            "source": "Developer message 12: generate it only in memory.",
            "reason": "Developer requested no temporary report files.",
        }
        run_manifest.amend_requirement_manifest(str(self.manifest_path), **first)
        source = self.write_task_source()
        task_path = run_manifest.new_job_manifest(
            str(self.manifest_path), str(source), "implementation-worker", 3, "001-preflight"
        )
        second = {
            **first,
            "requirement_id": "R2",
            "before": "Export CSV.",
            "after": "Export XLSX.",
            "source": "Developer message 13: use XLSX instead of CSV.",
        }
        run_manifest.amend_requirement_manifest(str(self.manifest_path), **second)

        manifest = self.read_manifest()
        self.assertEqual(
            manifest["run"]["requirements"],  # type: ignore[index]
            {"revision": 3, "amendments": [{**first, "revision": 2}, {**second, "revision": 3}]},
        )
        job = manifest["jobs"][1]  # type: ignore[index]
        self.assertEqual(job["requirements_revision"], 2)
        self.assertEqual(job["contract_revision"], 3)
        self.assertEqual(task_path.read_bytes(), source.read_bytes())
        self.assertEqual(self.task_path.read_bytes(), original_task)
        self.assertEqual(result_path.read_bytes(), original_result)

    def test_amendment_requires_a_source_without_rewriting_manifest(self) -> None:
        original = self.manifest_path.read_bytes()
        with self.assertRaisesRegex(agent_models.RunnerError, "source"):
            run_manifest.amend_requirement_manifest(
                str(self.manifest_path), "R1", "Before", "After", "", "Reason"
            )
        self.assertEqual(self.manifest_path.read_bytes(), original)

    def test_requirements_survive_finish_and_resume(self) -> None:
        self.write_result()
        run_manifest.amend_requirement_manifest(
            str(self.manifest_path), "R1", "Before", "After", "Developer message", "Reason"
        )
        requirements = self.read_manifest()["run"]["requirements"]  # type: ignore[index]
        run_manifest.finish_manifest(str(self.manifest_path), "needs_user_input")
        with self.assertRaisesRegex(agent_models.RunnerError, "resume it first"):
            run_manifest.amend_requirement_manifest(
                str(self.manifest_path), "R1", "After", "Later", "Developer message", "Reason"
            )
        run_manifest.resume_manifest(str(self.manifest_path))
        self.assertEqual(
            self.read_manifest()["run"]["requirements"], requirements  # type: ignore[index]
        )

    def test_reconcile_rejects_incomplete_requirements_history(self) -> None:
        for requirements in (
            {"revision": 2, "amendments": []},
            {"revision": 1, "amendments": "not a list"},
            {"revision": 2, "amendments": [{"revision": 2}]},
        ):
            with self.subTest(requirements=requirements):
                manifest = self.manifest_value()
                manifest["run"]["requirements"] = requirements  # type: ignore[index]
                self.write_manifest(manifest)
                original = self.manifest_path.read_bytes()
                with self.assertRaises(agent_models.RunnerError):
                    run_manifest.reconcile_manifest(str(self.manifest_path))
                self.assertEqual(self.manifest_path.read_bytes(), original)

    def test_reconcile_rejects_job_with_unrecorded_requirements_revision(self) -> None:
        manifest = self.manifest_value()
        manifest["jobs"][0]["requirements_revision"] = 2  # type: ignore[index]
        self.write_manifest(manifest)
        with self.assertRaisesRegex(agent_models.RunnerError, "recorded revision"):
            run_manifest.reconcile_manifest(str(self.manifest_path))

    def test_new_job_applies_explicit_ceiling_to_immutable_task(self) -> None:
        manifest = self.manifest_value()
        manifest["run"]["model_policy"] = {  # type: ignore[index]
            "mode": "explicit_ceiling",
            "maximum_model": "claude-opus-5-6",
        }
        manifest["jobs"][0]["model"] = "claude-opus-5-6"  # type: ignore[index]
        self.write_manifest(manifest)
        source_path = self.write_task_source(model="claude-fable-5-2")

        task_path = run_manifest.new_job_manifest(
            str(self.manifest_path),
            str(source_path),
            "implementation-worker",
            1,
            "001-preflight",
        )

        source = yaml.safe_load(source_path.read_text(encoding="utf-8"))
        task = yaml.safe_load(task_path.read_text(encoding="utf-8"))
        self.assertEqual(source["agent"]["model"], "claude-fable-5-2")
        self.assertEqual(task["agent"]["model"], "claude-opus-5-6")
        job = self.read_manifest()["jobs"][1]  # type: ignore[index]
        self.assertEqual(job["model"], "claude-opus-5-6")
        self.assertEqual(job["requested_model"], "claude-fable-5-2")
        self.assertEqual(job["selected_model"], "claude-opus-5-6")
        self.assertEqual(job["limited_by"], "explicit_ceiling")

    def test_new_job_applies_main_ceiling_without_requesting_a_change(self) -> None:
        manifest = self.manifest_value()
        manifest["run"]["model_policy"] = {  # type: ignore[index]
            "mode": "main_ceiling",
            "maximum_model": "claude-haiku-5-5",
        }
        manifest["jobs"][0]["model"] = "claude-haiku-5-5"  # type: ignore[index]
        self.write_manifest(manifest)
        source_path = self.write_task_source(model="claude-fable-5-2")

        run_manifest.new_job_manifest(
            str(self.manifest_path),
            str(source_path),
            "implementation-worker",
            1,
            "001-preflight",
        )

        job = self.read_manifest()["jobs"][1]  # type: ignore[index]
        self.assertEqual(job["selected_model"], "claude-haiku-5-5")
        self.assertEqual(job["limited_by"], "main_ceiling")

    def test_init_outside_a_chat_starts_an_adaptive_run(self) -> None:
        first, second = self.init_run(), self.init_run()
        self.assertNotEqual(first, second)
        self.assertEqual(stat.S_IMODE(first.parent.stat().st_mode), 0o700)
        document = self.read_run(first)
        self.assertEqual(document["jobs"], [])
        self.assertEqual(document["run"]["workspace"], str(self.root))
        self.assertEqual(document["run"]["model_policy"], {"mode": "adaptive", "maximum_model": None})
        self.assertIsNone(document["run"]["main_chat"])
        self.assertEqual(document["run"]["requirements"], {"revision": 1, "amendments": []})

    def test_init_takes_the_ceiling_from_its_arguments(self) -> None:
        for arguments, policy in (
            ({"maximum_model": "sonnet"}, {"mode": "explicit_ceiling", "maximum_model": "claude-sonnet-5-6"}),
            ({"maximum_model": "T3"}, {"mode": "explicit_ceiling", "maximum_model": "claude-opus-5-6"}),
            (
                {"mode": "main_ceiling", "main_model": "gemini-4-neon-high"},
                {"mode": "main_ceiling", "maximum_model": "gemini-4-neon"},
            ),
            ({"mode": "adaptive"}, {"mode": "adaptive", "maximum_model": None}),
        ):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.read_run(self.init_run(**arguments))["run"]["model_policy"], policy)

    def test_init_rejects_a_ceiling_it_cannot_apply_before_creating_the_run(self) -> None:
        with patch.object(run_manifest.tempfile, "mkdtemp") as mkdtemp:
            for arguments, message in (
                ({"mode": "adaptive", "maximum_model": "opus"}, "must be null in adaptive mode"),
                ({"maximum_model": "gpt-6.2-sol"}, "maximum_model must be one of"),
                ({"mode": "main_ceiling"}, "was not started from a Claude Code, Antigravity or Codex chat"),
                (
                    {"mode": "main_ceiling", "maximum_model": "opus", "main_model": "sonnet"},
                    "claude-opus-5-6 is not the main chat's model, claude-sonnet-5-6",
                ),
            ):
                with self.subTest(arguments=arguments), self.assertRaisesRegex(agent_models.RunnerError, message):
                    run_manifest.init_manifest(str(self.root), **arguments)
        mkdtemp.assert_not_called()

    def test_init_in_a_claude_chat_records_the_chat_and_reads_its_model_for_main_ceiling(self) -> None:
        self.write_claude_session([
            self.claude_user("look at the ticket", "u1"),
            self.claude_assistant("claude-haiku-5-5"),
            self.claude_assistant("claude-sonnet-5-6"),
            self.claude_assistant("<synthetic>"),
            self.claude_assistant("claude-opus-5-6", isSidechain=True),
        ])
        run = self.read_run(self.init_run(mode="main_ceiling"))["run"]
        self.assertEqual(run["model_policy"], {"mode": "main_ceiling", "maximum_model": "claude-sonnet-5-6"})
        self.assertEqual(run["main_chat"], {"vendor": "claude", "session_id": "claude-session"})

    def test_current_model_cli_prints_the_model_of_the_chat(self) -> None:
        self.write_claude_session([self.claude_assistant("claude-opus-5-6")])
        completed = subprocess.run(
            [sys.executable, str(Path(run_manifest.__file__).resolve()), "current-model"],
            check=False, capture_output=True, text=True,
        )
        self.assertEqual((completed.returncode, completed.stdout, completed.stderr), (0, "claude-opus-5-6\n", ""))

    def test_antigravity_conversation_is_a_session_without_a_claude_transcript(self) -> None:
        transcript = self.root / "claude-home" / "projects" / "-repo" / "agy-session.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps(self.claude_assistant("claude-opus-5-6")) + "\n", encoding="utf-8")
        with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "agy-session"}):
            self.assertEqual(agent_vendors.session_id(), ("gemini", "agy-session"))
            with self.assertRaisesRegex(agent_models.RunnerError, "cannot find the Antigravity transcript"):
                main_chat.model_info()

    def test_only_what_the_person_wrote_is_read_from_a_claude_transcript(self) -> None:
        self.write_claude_session([
            self.claude_user(
                "<command-message>develop-task</command-message>\n"
                "<command-name>/develop-task</command-name>\n"
                "<command-args>UIB-1 fix</command-args>", "u1",
            ),
            self.claude_user([{"type": "text", "text": "Base directory: develop-task"}], "u2", isMeta=True),
            self.claude_user([{"type": "tool_result", "content": "/develop-task"}], "u3"),
            self.claude_user("earlier the person wrote /develop-task", "u4", isCompactSummary=True),
            self.claude_user("<task-notification>develop-task</task-notification>", "u5",
                             origin={"kind": "task-notification"}),
            self.claude_queued("/develop-task", "q1", kind="task-notification"),
            {"type": "attachment", "uuid": "a1", "attachment": {
                "type": "skill_mention", "skillName": "develop-task",
            }},
            self.claude_queued("и добавь тест", "q2"),
            self.claude_user("спасибо", "u6", origin={"kind": "human"}),
        ])
        self.assertEqual(vendor_claude.human_messages("claude-session"), [
            ("u1", "/develop-task UIB-1 fix"), ("q2", "и добавь тест"), ("u6", "спасибо"),
        ])

    def test_verbatim_request_starts_at_the_call_and_not_at_a_quoted_or_path_mention(self) -> None:
        call = (
            "/develop-task сделай кнопку сохранения в форме профиля: она отправляет данные, "
            "показывает ошибку под полем и закрывает окно после ответа сервера"
        )
        self.write_claude_session([
            self.claude_user("посмотри тикет", "u1"),
            self.claude_user(call, "u2"),
            self.claude_user("what does `/develop-task` do?", "u3"),
            self.claude_user("see skills/develop-task/SKILL.md", "u4"),
        ])
        self.assertEqual(main_chat.verbatim_request(), (
            f"Triggering message:\n{call}\n\n"
            "Subsequent developer messages in this chat (verbatim):\n"
            "what does `/develop-task` do?\n\n---\n\nsee skills/develop-task/SKILL.md"
        ))

    def test_verbatim_request_includes_earlier_messages_for_a_short_call(self) -> None:
        transcript = self.root / "agy-data" / "brain" / "conversation-1" / ".system_generated" / "logs" / "transcript.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("".join(json.dumps(entry) + "\n" for entry in (
            {"type": "USER_INPUT", "content": "<USER_REQUEST>\nсделай кнопку квадратной и синей\n</USER_REQUEST>"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-hydrogen-medium"},
            {"type": "USER_INPUT", "content": "<USER_REQUEST>\nотлично. делай через /develop-task\n</USER_REQUEST>"},
            {"type": "USER_INPUT", "content": "<USER_REQUEST>\nВариант A, и кнопку 32x32 с синим бордером\n</USER_REQUEST>"},
        )), encoding="utf-8")
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1", "ANTIGRAVITY_CONVERSATION_ID": "conversation-1"}):
            self.assertEqual(main_chat.verbatim_request(), (
                "Earlier developer messages in this chat (verbatim):\nсделай кнопку квадратной и синей\n\n"
                "Triggering message:\nотлично. делай через /develop-task\n\n"
                "Subsequent developer messages in this chat (verbatim):\nВариант A, и кнопку 32x32 с синим бордером"
            ))
            self.assertEqual(main_chat.model_info()["model"], "gemini-4-hydrogen")

    def test_verbatim_request_is_missing_outside_a_chat(self) -> None:
        self.assertIsNone(main_chat.verbatim_request())

    def test_new_job_caps_all_roles_and_preserves_reasoning_and_requested_model(self) -> None:
        path = self.init_run(maximum_model="haiku")
        for index, role in enumerate(("preflight-review", "implementation-worker", "postflight-review")):
            source = self.write_task_source(job_id=f"job-{index}", model="claude-fable-5-2")
            task_path = run_manifest.new_job_manifest(str(path), str(source), role, 1, None)
            task = self.read_run(task_path)
            self.assertEqual(task["agent"], {"model": "claude-haiku-5-5", "reasoning_effort": "medium"})
            job = self.read_run(path)["jobs"][-1]
            self.assertEqual(job["requested_model"], "claude-fable-5-2")
            self.assertEqual(job["selected_model"], "claude-haiku-5-5")
            self.assertEqual(job["limited_by"], "explicit_ceiling")

    def test_ceiling_caps_each_vendor_to_its_own_equivalent_model(self) -> None:
        for ceiling, requested, selected in (
            ("sonnet", "claude-opus-5-6", "claude-sonnet-5-6"),
            ("sonnet", "gemini-4-neon", "gemini-helium"),
            ("sonnet", "claude-haiku-5-5", "claude-haiku-5-5"),
            ("haiku", "claude-fable-5-2", "claude-haiku-5-5"),
            ("opus", "claude-fable-5-2", "claude-opus-5-6"),
            ("opus", "gemini-4-neon", "gemini-4-neon"),
            ("fable", "claude-fable-5-2", "claude-fable-5-2"),
            ("claude-fable-5-1", "claude-fable-5-2", "claude-fable-5-2"),
            ("hydrogen", "claude-opus-5-6", "claude-sonnet-5-6"),
            ("carbon", "gemini-4-neon", "gemini-4-neon"),
            ("neon", "gemini-4-carbon", "gemini-4-neon"),
            ("opus", "gemini-4-carbon", "gemini-4-neon"),
            ("neon", "claude-fable-5-2", "claude-opus-5-6"),
        ):
            with self.subTest(ceiling=ceiling, requested=requested):
                path = self.init_run(maximum_model=ceiling)
                source = self.write_task_source(model=requested)
                task_path = run_manifest.new_job_manifest(
                    str(path), str(source), "postflight-review", 1, None,
                )
                self.assertEqual(self.read_run(task_path)["agent"]["model"], selected)
                job = self.read_run(path)["jobs"][-1]
                self.assertEqual(job["requested_model"], requested)
                self.assertEqual(
                    job["limited_by"], None if selected == requested else "explicit_ceiling"
                )

    def test_new_job_keeps_the_requested_model_without_a_ceiling(self) -> None:
        for model in ("claude-fable-5-2", "gemini-4-neon"):
            with self.subTest(model=model):
                path = self.init_run()
                source = self.write_task_source(model=model)
                task_path = run_manifest.new_job_manifest(str(path), str(source), "postflight-review", 1, None)
                self.assertEqual(self.read_run(task_path)["agent"]["model"], model)
                self.assertIsNone(self.read_run(path)["jobs"][0]["limited_by"])

    def test_new_job_rejects_a_model_the_runner_does_not_support(self) -> None:
        source_path = self.write_task_source(model="gpt-6.2-sol")
        original = self.manifest_path.read_bytes()

        with self.assertRaisesRegex(agent_models.RunnerError, "not a model the runner supports: gpt-6.2-sol"):
            run_manifest.new_job_manifest(
                str(self.manifest_path),
                str(source_path),
                "implementation-worker",
                1,
                "001-preflight",
            )

        self.assertEqual(self.manifest_path.read_bytes(), original)
        self.assertFalse((self.root / "jobs" / "002-implementation").exists())

    def test_a_run_made_while_the_ceiling_was_read_from_the_chat_still_reconciles(self) -> None:
        manifest = self.manifest_value()
        source = {"thread_id": "claude-session", "turn_id": "u1"}
        manifest["run"].update({  # type: ignore[attr-defined]
            "model_policy": {"mode": "main_ceiling", "maximum_model": "claude-opus-5-6"},
            "model_policy_source": source,
            "routing_matrix": "default",
        })
        self.write_manifest(manifest)
        result_path = self.write_result()

        run_manifest.reconcile_manifest(str(self.manifest_path))

        document = self.read_manifest()
        self.assertEqual(document["jobs"][0]["result_path"], str(result_path))  # type: ignore[index]
        self.assertEqual(document["run"]["model_policy_source"], source)  # type: ignore[index]

    def test_init_cli_prints_only_absolute_manifest_path(self) -> None:
        completed = subprocess.run(
            [
                sys.executable, str(Path(run_manifest.__file__).resolve()),
                "init", "--workspace", str(self.root), "--maximum-model", "opus",
            ],
            check=False, capture_output=True, text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stderr, "")
        path = Path(completed.stdout.strip())
        self.addCleanup(shutil.rmtree, path.parent)
        self.assertTrue(path.is_absolute())
        self.assertEqual(self.read_run(path)["run"]["model_policy"], {
            "mode": "explicit_ceiling", "maximum_model": "claude-opus-5-6",
        })

    def test_resume_preserves_model_policy(self) -> None:
        manifest = self.manifest_value()
        manifest["run"]["model_policy"] = {  # type: ignore[index]
            "mode": "explicit_ceiling",
            "maximum_model": "claude-opus-5-6",
        }
        manifest["jobs"][0]["model"] = "claude-opus-5-6"  # type: ignore[index]
        self.write_manifest(manifest)
        self.write_result()
        run_manifest.finish_manifest(str(self.manifest_path), "completed")

        run_manifest.resume_manifest(str(self.manifest_path))

        resumed = self.read_manifest()
        self.assertEqual(
            resumed["run"]["model_policy"],  # type: ignore[index]
            {
                "mode": "explicit_ceiling",
                "maximum_model": "claude-opus-5-6",
            },
        )

    def test_new_job_rejects_invalid_task_without_changing_manifest(self) -> None:
        source_path = self.root / "invalid-draft.yaml"
        source_path.write_text("kind: agent-task\n", encoding="utf-8")
        original = self.manifest_path.read_bytes()

        with self.assertRaisesRegex(agent_models.RunnerError, "invalid task source"):
            run_manifest.new_job_manifest(
                str(self.manifest_path),
                str(source_path),
                "implementation-worker",
                1,
                "001-preflight",
            )

        self.assertEqual(self.manifest_path.read_bytes(), original)
        self.assertFalse((self.root / "jobs" / "002-implementation").exists())

    def test_finish_refuses_active_jobs(self) -> None:
        with self.assertRaisesRegex(agent_models.RunnerError, "active jobs"):
            run_manifest.finish_manifest(str(self.manifest_path), "completed")
        self.assertEqual(self.read_manifest()["run"]["status"], "running")  # type: ignore[index]

    def test_finish_refuses_unregistered_task_file(self) -> None:
        self.write_result()
        unregistered_dir = self.root / "jobs" / "002-unregistered"
        unregistered_dir.mkdir()
        (unregistered_dir / "task.yaml").write_text("kind: agent-task\n", encoding="utf-8")

        with self.assertRaisesRegex(agent_models.RunnerError, "unregistered task files"):
            run_manifest.finish_manifest(str(self.manifest_path), "completed")

        self.assertEqual(self.read_manifest()["run"]["status"], "running")  # type: ignore[index]

    def test_finish_and_resume_update_run_lifecycle(self) -> None:
        self.write_result()
        run_manifest.finish_manifest(str(self.manifest_path), "completed")
        finished = self.read_manifest()
        self.assertEqual(finished["run"]["status"], "completed")  # type: ignore[index]
        self.assertIsNotNone(finished["run"]["finished_at"])  # type: ignore[index]

        run_manifest.resume_manifest(str(self.manifest_path))
        resumed = self.read_manifest()
        self.assertEqual(resumed["run"]["status"], "running")  # type: ignore[index]
        self.assertIsNone(resumed["run"]["finished_at"])  # type: ignore[index]

    def test_cli_prints_only_absolute_manifest_path(self) -> None:
        completed = subprocess.run(
            [
                sys.executable,
                str(Path(run_manifest.__file__).resolve()),
                "reconcile",
                str(self.manifest_path),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), str(self.manifest_path))
        self.assertEqual(completed.stderr, "")

    def test_new_job_cli_prints_only_absolute_task_path(self) -> None:
        source_path = self.write_task_source()
        completed = subprocess.run(
            [
                sys.executable,
                str(Path(run_manifest.__file__).resolve()),
                "new-job",
                str(self.manifest_path),
                str(source_path),
                "--role",
                "implementation-worker",
                "--contract-revision",
                "1",
                "--approved-by-preflight",
                "001-preflight",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        expected = self.root / "jobs" / "002-implementation" / "task.yaml"
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), str(expected))
        self.assertEqual(completed.stderr, "")

    def test_amendment_cli_preserves_exact_text(self) -> None:
        before = "Seven sheets.\nKeep their original names."
        after = "Eight sheets.\nAdd Credit Ledger."
        source = "Developer message 42: Добавь восьмой лист Credit Ledger."
        completed = subprocess.run(
            [
                sys.executable,
                str(Path(run_manifest.__file__).resolve()),
                "amend-requirement",
                str(self.manifest_path),
                "R1",
                "--before", before,
                "--after", after,
                "--source", source,
                "--reason", "The developer requested a complete ledger.",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), str(self.manifest_path))
        self.assertEqual(completed.stderr, "")
        amendment = self.read_manifest()["run"]["requirements"]["amendments"][0]  # type: ignore[index]
        self.assertEqual(amendment["before"], before)
        self.assertEqual(amendment["after"], after)
        self.assertEqual(amendment["source"], source)

if __name__ == "__main__":
    unittest.main()
