from __future__ import annotations

import hashlib
import io
import itertools
import json
import os
import shutil
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_models
import agent_vendors
import run_dispatch
import run_manifest
import temp_folder

FAKE_RUNNER = """#!{python}
import hashlib, json, os, sys, yaml
from pathlib import Path
task_path = Path(sys.argv[1])
task = yaml.safe_load(task_path.read_text())
results = task_path.parent / "results"
results.mkdir()
result = results / "exec-1.yaml"
value = {{
    "kind": "agent-result", "schema_version": 1,
    "execution": {{"id": "exec-1", "status": "completed"}},
    "task": {{"path": str(task_path), "sha256": hashlib.sha256(task_path.read_bytes()).hexdigest(),
              "job_id": task["job"]["id"]}},
    "runner": {{}}, "effective_configuration": {{"agent": {{"model": task["agent"]["model"]}}}},
    "attempts": [*({{"checkpoint": checkpoint, **({{"steered": True}} if os.environ.get("FAKE_EARLY_STEERED") else {{}})}}
                   for checkpoint in json.loads(os.environ.get("FAKE_CHECKPOINTS", "[]"))),
                 {{"number": 1, "thread_id": os.environ.get("FAKE_THREAD_ID", "sess-worker-1"),
                  "context_peak_tokens": int(os.environ.get("FAKE_CONTEXT_PEAK", "50000")),
                  **({{"steered": True}} if os.environ.get("FAKE_STEERED") else {{}}),
                  **({{"wrapup": True}} if os.environ.get("FAKE_WRAPUP") else {{}})}}],
    "usage": {{"input_tokens": 100, "cached_input_tokens": 60, "cache_write_input_tokens": 10,
               "output_tokens": 7, "reasoning_output_tokens": 2, "total_tokens": 107}},
    "outcome": {{"status": "completed", "summary": "done",
                 "report": os.environ.get("FAKE_REPORT", "Decision: proceed"),
                 **({{"result": {{"echo": sorted(task["job"]["output_schema"])}}}}
                    if "output_schema" in task["job"] else {{}})}},
    "approval": {{}}, "error": None,
}}
if os.environ.get("FAKE_REFUSE") and task["agent"]["model"].startswith("claude-fable-"):
    value.update(
        execution={{"id": "exec-1", "status": "failed"}}, outcome=None,
        error={{"type": "refusal", "message": "a safety refusal stopped the Claude run"}},
    )
if os.environ.get("FAKE_FABLE_LIMIT") and task["agent"]["model"].startswith("claude-fable-"):
    value.update(
        execution={{"id": "exec-1", "status": "failed"}}, outcome=None,
        error={{"type": "worker_turn", "message": "You've hit your Fable limit · resets Nov 29, 6am (UTC)."}},
    )
if "FAKE_COMPACTIONS" in os.environ:
    value["compactions"] = json.loads(os.environ["FAKE_COMPACTIONS"])
result.write_text(yaml.safe_dump(value))
print(result)
"""


class RouteTests(unittest.TestCase):
    def setUp(self) -> None:
        clean = {key: "" for key in agent_vendors.SESSION_VARS}
        env = patch.dict(os.environ, clean)
        env.start()
        self.addCleanup(env.stop)

    def test_matrix(self) -> None:
        cases = {
            ("implementation-worker", "fast"): ("claude-sonnet-5-6", "medium"),
            ("implementation-worker", "standard"): ("claude-sonnet-5-6", "high"),
            ("implementation-worker", "deep"): ("claude-opus-5-6", "high"),
            ("finding-verifier", "fast"): ("claude-opus-5-6", "low"),
            ("finding-verifier", "standard"): ("claude-opus-5-6", "medium"),
            ("finding-verifier", "deep"): ("claude-opus-5-6", "high"),
            ("finding-verifier", "critical"): ("claude-opus-5-6", "xhigh"),
            ("reader", "fast"): ("claude-opus-5-6", "low"),
            ("reader", "standard"): ("claude-opus-5-6", "medium"),
            ("reader", "critical"): ("claude-opus-5-6", "xhigh"),
            ("reader", "exceptional"): ("claude-fable-5-2", "high"),
            ("project-check", "fast"): ("claude-haiku-5-5", "low"),
            ("project-check", "critical"): ("claude-haiku-5-5", "low"),
        }
        for (role, profile), expected in cases.items():
            self.assertEqual(run_dispatch.route(role, profile)[:2], expected, (role, profile))
        for retired in ("preflight-review", "postflight-review", "diff-review", "draft-review",
                        "repo-practice-review", "best-practice-review", "developer-stand-in",
                        "first-read-check", "visual-review"):
            with self.assertRaises(agent_models.RunnerError):
                run_dispatch.route(retired, "standard")

    def test_slices(self) -> None:
        route = run_dispatch.route
        self.assertEqual(route("implementation-worker", "deep", slice_kind="visual")[:2],
                         ("claude-sonnet-5-6", "high"))
        self.assertEqual(route("implementation-worker", "exceptional", slice_kind="exceptional")[:2],
                         ("claude-fable-5-2", "high"))
        for bad in ({"slice_kind": "visual"}, {"slice_kind": "critical-combined"}):
            with self.assertRaises(agent_models.RunnerError):
                route("implementation-worker", "standard", **bad)
        with self.assertRaises(agent_models.RunnerError):
            route("reader", "deep", slice_kind="visual")

    def test_route_command(self) -> None:
        with patch.dict(os.environ, {"CLAUDECODE": "1", "ANTIGRAVITY_AGENT": "", "AGENT_RUNNER_CROSS_VENDOR": ""}), patch("builtins.print") as printed:
            code = run_manifest.main(["route", "--role", "finding-verifier", "--profile", "standard",
                                      "--vendor", "cross"])
            self.assertEqual(code, 0)
            self.assertEqual(printed.call_args[0][0], "gemini-4-neon medium (standard finding verification; gemini vendor)")
            # Antigravity has the ranks of its Claude peers, so a ceiling named any way caps it.
            for ceiling, capped in (("Sonnet", "gemini-helium"), ("Haiku", "gemini-helium"), ("carbon", "gemini-4-neon"), ("neon", "gemini-4-neon")):
                run_manifest.main(["route", "--role", "finding-verifier", "--profile", "standard",
                                   "--vendor", "gemini", "--ceiling", ceiling])
                self.assertEqual(printed.call_args[0][0], f"{capped} medium (standard finding verification; gemini vendor)")
            # The old vendor name still parses and means gemini.
            run_manifest.main(["route", "--role", "finding-verifier", "--profile", "standard", "--vendor", "antigravity"])
            self.assertEqual(printed.call_args[0][0], "gemini-4-neon medium (standard finding verification; gemini vendor)")
            run_manifest.main(["route", "--role", "reader", "--profile", "deep", "--ceiling", "carbon"])
            self.assertEqual(printed.call_args[0][0], "claude-opus-5-6 high (deep reader; claude vendor)")
            run_manifest.main(["route", "--role", "reader", "--profile", "deep", "--ceiling", "Sonnet"])
            self.assertEqual(printed.call_args[0][0], "claude-sonnet-5-6 high (deep reader; claude vendor)")
            run_manifest.main(["route", "--role", "reader", "--profile", "deep", "--ceiling", "Hydrogen"])
            self.assertEqual(printed.call_args[0][0], "claude-sonnet-5-6 high (deep reader; claude vendor)")
            self.assertEqual(agent_models.model_id("T2"), "claude-sonnet-5-6")
            self.assertEqual(agent_models.model_id("gemini-4-neon-xhigh"), "gemini-4-neon")
            self.assertEqual(agent_models.model_id("gemini-pro-orchestrator-neon"), "gemini-4-neon")
            self.assertEqual(agent_models.model_id("gemini-pro-orchestrator"), "gemini-4-carbon")
            run_manifest.main(["route", "--role", "reader", "--profile", "deep", "--vendor", "gemini",
                               "--model", "t4", "--effort", "xhigh", "--reason", "check"])
            self.assertEqual(printed.call_args[0][0], "gemini-4-carbon high (override: check; gemini vendor)")
            for known in agent_models.BY_ID:
                self.assertEqual(agent_models.model_id(f"{known}-tiered-xhigh"), known)

    def test_claude_takes_fable_for_opus_xhigh_within_the_ceiling(self) -> None:
        adaptive = agent_models.ceiling_policy(None)
        critical = run_dispatch.route("reader", "critical")
        self.assertEqual(run_dispatch.resolve(*critical, "claude", adaptive)[:2], ("claude-fable-5-2", "high"))
        self.assertEqual(run_dispatch.resolve(*critical, "gemini", adaptive)[:2], ("gemini-4-neon", "xhigh"))
        for ceiling in ("Opus", "Neon", "Sonnet"):
            model, effort, _ = run_dispatch.resolve(*critical, "claude", agent_models.ceiling_policy(ceiling))
            self.assertEqual((run_dispatch.capped(model, ceiling), effort),
                             (run_dispatch.capped("claude-opus-5-6", ceiling), "xhigh"))
        deep = run_dispatch.route("reader", "deep")
        self.assertEqual(run_dispatch.resolve(*deep, "claude", adaptive)[:2], ("claude-opus-5-6", "high"))
        exceptional = run_dispatch.route("reader", "exceptional")
        self.assertEqual(run_dispatch.resolve(*exceptional, "claude", adaptive)[:2], ("claude-fable-5-2", "high"))
        self.assertEqual(run_dispatch.resolve(*exceptional, "gemini", adaptive)[:2], ("gemini-4-carbon", "high"))
        with patch.dict(os.environ, {"CLAUDECODE": "1"}), patch("builtins.print") as printed:
            run_manifest.main(["route", "--role", "reader", "--profile", "critical"])
            self.assertEqual(printed.call_args[0][0], "claude-fable-5-2 high "
                             "(critical reader; Fable in place of Opus xhigh; claude vendor)")
            run_manifest.main(["route", "--role", "reader", "--profile", "critical", "--ceiling", "Opus"])
            self.assertEqual(printed.call_args[0][0], "claude-opus-5-6 xhigh (critical reader; claude vendor)")

    def test_vendor(self) -> None:
        with patch.dict(os.environ, {"CLAUDECODE": "1", "ANTIGRAVITY_AGENT": "", "AGENT_RUNNER_CROSS_VENDOR": ""}):
            self.assertEqual(run_dispatch.target_vendor("finding-verifier", "auto"), "claude")
            self.assertEqual(run_dispatch.target_vendor("reader", "auto"), "claude")
            self.assertEqual(run_dispatch.target_vendor("finding-verifier", "cross"), "gemini")
            self.assertEqual(run_dispatch.target_vendor("reader", "cross"), "gemini")
            self.assertEqual(run_dispatch.target_vendor("implementation-worker", "cross"), "claude")
            self.assertEqual(run_dispatch.target_vendor("project-check", "cross"), "claude")
            self.assertEqual(run_dispatch.target_vendor("implementation-worker", "gemini"), "gemini")
            self.assertEqual(run_dispatch.target_vendor("implementation-worker", "codex"), "codex")
            # One variable names the vendor of cross review; it cannot be Claude's own.
            with patch.dict(os.environ, {"AGENT_RUNNER_CROSS_VENDOR": "antigravity"}):
                self.assertEqual(run_dispatch.target_vendor("finding-verifier", "cross"), "gemini")
            with patch.dict(os.environ, {"AGENT_RUNNER_CROSS_VENDOR": "claude"}):
                with self.assertRaisesRegex(agent_models.RunnerError, "must be one of: gemini"):
                    run_dispatch.target_vendor("finding-verifier", "cross")
            # Outside any chat the runner is at home on Claude.
            with patch.dict(os.environ, {"CLAUDECODE": ""}):
                self.assertEqual(run_dispatch.target_vendor("finding-verifier", "auto"), "claude")
                self.assertEqual(run_dispatch.target_vendor("finding-verifier", "cross"), "gemini")
                self.assertEqual(run_dispatch.target_vendor("reader", "claude"), "claude")
            # A runner that the Antigravity CLI started is at home there, and its cross review is Claude's.
            with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
                self.assertEqual(run_dispatch.target_vendor("finding-verifier", "auto"), "gemini")
                self.assertEqual(run_dispatch.target_vendor("finding-verifier", "cross"), "claude")

    def test_peer_gives_each_vendor_its_own_model_from_any_naming(self) -> None:
        tiers = (
            ("claude-haiku-5-5", "gemini-helium"),
            ("claude-opus-5-6", "gemini-4-neon"),
            ("claude-fable-5-2", "gemini-4-carbon"),
        )
        for tier in tiers:
            for named in tier:
                self.assertEqual(tuple(agent_models.peer(named, vendor) for vendor in ("claude", "gemini")), tier, named)
        # Sonnet's peer on Antigravity is Helium.
        self.assertEqual(agent_models.peer("claude-sonnet-5-6", "gemini"), "gemini-helium")
        # A name no row has stays as named, for the caller to refuse.
        self.assertEqual(agent_models.peer("gpt-6.2-sol", "claude"), "gpt-6.2-sol")
        self.assertEqual(agent_models.model_id("Neon"), "gemini-4-neon")

    def test_helium_serves_gemini_t1_t2_and_hydrogen_keeps_t2_ceiling(self) -> None:
        self.assertEqual(agent_models.model_id("gemini-helium-high"), "gemini-helium")
        self.assertEqual(agent_models.model_id("helium"), "gemini-helium")
        self.assertEqual(agent_models.peer("claude-sonnet-5-6", "gemini"), "gemini-helium")
        self.assertEqual(agent_models.cheapest("gemini"), "gemini-helium")
        hydrogen_chat = {"mode": "main_ceiling", "maximum_model": "gemini-4-hydrogen"}
        self.assertEqual(agent_models.cap("claude-opus-5-6", hydrogen_chat), ("claude-sonnet-5-6", "main_ceiling"))
        self.assertEqual(agent_models.cap("gemini-4-neon", hydrogen_chat), ("gemini-helium", "main_ceiling"))

    def test_gemini_takes_the_effort_in_the_model_name(self) -> None:
        self.assertEqual(agent_models.slug("gemini-4-neon", "xhigh"), "gemini-4-neon-xhigh")
        self.assertEqual(agent_models.slug("gemini-helium", "low"), "gemini-helium-low")
        self.assertEqual(agent_models.slug("gemini-4-carbon", "xhigh"), "gemini-4-carbon-high")
        self.assertEqual(agent_models.slug("gemini-4-carbon", "medium"), "gemini-4-carbon-medium")


class DispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = temp_folder.make(self, "dispatch-test-").resolve()
        self.workspace = self.root / "repo"
        self.workspace.mkdir()
        codex_home = self.root / "codex-home"
        (codex_home / "agents").mkdir(parents=True)
        for role in run_dispatch.ROLES:
            (codex_home / "agents" / f"{role}.toml").write_text(
                f'name = "{role}"\ndeveloper_instructions = """\nYou are {role}.\n"""\n'
            )
        claude_home = self.root / "claude-home"
        transcript = claude_home / "projects" / "repo" / "session-1.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(json.dumps({"type": "assistant", "message": {
            "id": "message-1", "stop_reason": "end_turn", "usage": {
                "input_tokens": 100, "cache_read_input_tokens": 400, "cache_creation_input_tokens": 0,
                "output_tokens": 9, "output_tokens_details": {"thinking_tokens": 3},
            },
        }}) + "\n")
        environment = patch.dict(os.environ, {
            **{key: "" for key in agent_vendors.SESSION_VARS},
            "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "session-1", "CLAUDE_CONFIG_DIR": str(claude_home),
            "CODEX_HOME": str(codex_home), "AGENT_RUNNER_CROSS_VENDOR": "",
            "CODEX_AGENT_RUNNER": "", "AGENT_PROJECTS_HOME": str(self.root / "agent-projects"),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.runner = self.root / "fake-runner"
        self.runner.write_text(FAKE_RUNNER.format(python=sys.executable))
        self.runner.chmod(0o755)
        self.prompt = self.root / "packet.md"
        self.prompt.write_text("Goal: fix it.\n")
        self.run_path = run_manifest.init_manifest(str(self.workspace), maximum_model="Sonnet")
        self.addCleanup(shutil.rmtree, self.run_path.parent)

    def dispatch(self, **kwargs: object) -> tuple[int, dict[str, object]]:
        code, output = run_dispatch.dispatch(
            prompt_file=str(self.prompt), runner=str(self.runner), **kwargs
        )
        return code, yaml.safe_load(output)

    def test_dispatch_routes_caps_registers_runs_and_reconciles(self) -> None:
        code, summary = self.dispatch(
            role="reader", profile="standard", run_manifest=str(self.run_path),
            contract_revision=1,
        )
        self.assertEqual(code, 0)
        self.assertEqual(summary["job"], "001-reader")
        self.assertEqual(summary["requested_model"], "claude-opus-5-6")
        self.assertEqual(summary["model"], "claude-sonnet-5-6")
        self.assertEqual(summary["report"], "Decision: proceed")
        task = yaml.safe_load(Path(summary["task"]).read_text())
        self.assertEqual(task["permissions"]["sandbox_mode"], "read_only")
        self.assertEqual(task["permissions"]["tracker_access"], "read_only")
        self.assertEqual(task["supervision"]["max_attempts"], 3)
        self.assertIn("You are reader.", task["agent"]["developer_instructions"])
        self.assertIn("universal structured output", task["agent"]["developer_instructions"])
        self.assertIn("complete required role response inside the\nuniversal `report` string",
                      task["agent"]["developer_instructions"])
        self.assertTrue(task["job"]["prompt"].startswith("Routing: standard profile, reader, claude-sonnet-5-6"))
        job = yaml.safe_load(self.run_path.read_text())["jobs"][0]
        self.assertEqual((job["status"], job["limited_by"]), ("completed", "explicit_ceiling"))

        # implementation-worker runs directly without requiring --approved-by-preflight
        code, summary = self.dispatch(
            role="implementation-worker", profile="standard", run_manifest=str(self.run_path),
            contract_revision=1,
        )
        task = yaml.safe_load(Path(summary["task"]).read_text())
        self.assertEqual(summary["job"], "002-implementation")
        self.assertEqual(task["permissions"]["sandbox_mode"], "workspace_write")
        self.assertEqual(task["permissions"]["tracker_access"], "none")
        self.assertTrue(task["job"]["persist_session"])
        self.assertEqual(summary["session_id"], "sess-worker-1")
        self.assertEqual(summary["context_peak_tokens"], 50000)
        self.assertIn("universal `completed`", task["agent"]["developer_instructions"])

        table = run_dispatch.usage_table(str(self.run_path))
        self.assertIn("| 001-reader | T2 medium (claude-sonnet-5-6), capped from T3 (claude-opus-5-6) | completed | 1 | 30 | 60 | 10 | 7 (2) |", table)
        self.assertIn("| Total: 2 jobs | | | 2 |", table)
        self.assertIn("| main | | | | 100 | 400 | 0 | 9 (3) |", table)

        # Carbon has no xhigh: dispatch records high in task.yaml, run.yaml, summary, and usage_table.
        adaptive_run = run_manifest.init_manifest(str(self.workspace))
        self.addCleanup(shutil.rmtree, adaptive_run.parent)
        code, carbon_summary = self.dispatch(
            role="reader", profile="deep", run_manifest=str(adaptive_run), contract_revision=1,
            vendor="gemini", model="t4", effort="xhigh", reason="carbon check",
        )
        self.assertEqual((code, carbon_summary["effort"]), (0, "high"))
        self.assertEqual(yaml.safe_load(Path(carbon_summary["task"]).read_text())["agent"]["reasoning_effort"], "high")
        self.assertIn("T4 high (gemini-4-carbon)", run_dispatch.usage_table(str(adaptive_run)))
        code, no_manifest_carbon = self.dispatch(
            role="reader", profile="deep", workspace=str(self.workspace),
            vendor="gemini", model="t4", effort="xhigh", reason="carbon check",
        )
        self.assertEqual((code, no_manifest_carbon["effort"]), (0, "high"))
        self.assertEqual(yaml.safe_load(Path(no_manifest_carbon["task"]).read_text())["agent"]["reasoning_effort"], "high")

    def test_reader_job_carries_its_output_schema_and_returns_the_result(self) -> None:
        schema = {"type": "object", "properties": {"claims": {"type": "array"}}}
        code, summary = self.dispatch(
            role="reader", profile="standard", workspace=str(self.workspace),
            model="sonnet", effort="high", reason="scheme step", output_schema=schema,
        )
        self.assertEqual(code, 0)
        task = yaml.safe_load(Path(summary["task"]).read_text())
        self.assertEqual(task["job"]["output_schema"], schema)
        self.assertEqual(task["permissions"]["sandbox_mode"], "read_only")
        # The answer is asked for once: in `result`, not also as a whole `report`.
        instructions = task["agent"]["developer_instructions"]
        self.assertIn("inside the universal\n`result` field", instructions)
        self.assertIn("do not repeat `result`", instructions)
        self.assertNotIn("complete required role response", instructions)
        self.assertIn("The universal status describes job execution", instructions)
        self.assertEqual(summary["output"], {"echo": ["properties", "type"]})
        self.assertNotIn("checkpoint_outputs", summary)

        checkpoints = [{"status": "checkpoint", "result": {"claims": [1]}}, {"status": "checkpoint", "result": None},
                       {"kind": "event_log_handoff", "files_read": []}]
        with patch.dict(os.environ, {"FAKE_CHECKPOINTS": json.dumps(checkpoints)}):
            code, summary = self.dispatch(
                role="reader", profile="standard", workspace=str(self.workspace),
                model="sonnet", effort="high", reason="scheme step", output_schema=schema,
            )
        self.assertEqual(summary["checkpoint_outputs"], [{"claims": [1]}])
        self.assertNotIn("stopped_at_limit", summary)

        with patch.dict(os.environ, {"FAKE_STEERED": "1"}):
            code, summary = self.dispatch(
                role="reader", profile="standard", workspace=str(self.workspace),
                model="sonnet", effort="high", reason="scheme step", output_schema=schema,
            )
        self.assertTrue(summary["stopped_at_limit"])
        self.assertEqual(summary["stopped_how"], "steered")

        for env in ({"FAKE_WRAPUP": "1"}, {"FAKE_STEERED": "1", "FAKE_WRAPUP": "1"}):
            with patch.dict(os.environ, env):
                code, summary = self.dispatch(
                    role="reader", profile="standard", workspace=str(self.workspace),
                    model="sonnet", effort="high", reason="scheme step", output_schema=schema,
                )
            self.assertTrue(summary["stopped_at_limit"])
            self.assertEqual(summary["stopped_how"], "wrapup")

        # An earlier attempt stopped at its limit, and the last one finished the reading.
        with patch.dict(os.environ, {"FAKE_CHECKPOINTS": json.dumps(checkpoints[:1]), "FAKE_EARLY_STEERED": "1"}):
            code, summary = self.dispatch(
                role="reader", profile="standard", workspace=str(self.workspace),
                model="sonnet", effort="high", reason="scheme step", output_schema=schema,
            )
        self.assertNotIn("stopped_at_limit", summary)
        self.assertNotIn("stopped_how", summary)

    def test_worker_resume_job_reuses_session_under_the_soft_limit_and_falls_back_over_it_or_rev_change(self) -> None:
        code1, first = self.dispatch(
            role="implementation-worker", profile="standard", run_manifest=str(self.run_path),
            contract_revision=1,
        )
        self.assertEqual(code1, 0)
        self.assertEqual(first["job"], "001-implementation")

        # Follow-up in same revision under the soft limit resumes live session
        code2, second = self.dispatch(
            role="implementation-worker", profile="standard", run_manifest=str(self.run_path),
            contract_revision=1, resume_job="001-implementation",
        )
        self.assertEqual(code2, 0)
        self.assertEqual(second["resumed_from"]["session_id"], "sess-worker-1")
        task2 = yaml.safe_load(Path(second["task"]).read_text())
        self.assertEqual(task2["job"]["resume_session"], "sess-worker-1")

        # Revision bump falls back cleanly to fresh session
        code3, third = self.dispatch(
            role="implementation-worker", profile="standard", run_manifest=str(self.run_path),
            contract_revision=2, resume_job="001-implementation", session_task="The Scope.",
        )
        self.assertEqual(code3, 0)
        self.assertNotIn("resumed_from", third)
        self.assertIn("contract revision changed", third["resume_fallback_reason"])
        task3 = yaml.safe_load(Path(third["task"]).read_text())
        self.assertNotIn("resume_session", task3["job"])
        self.assertEqual(task3["job"]["session_task"], "The Scope.")

        # Prior job at or past the soft limit of its budget falls back cleanly to fresh session
        with patch.dict(os.environ, {"FAKE_CONTEXT_PEAK": "600000", "FAKE_THREAD_ID": "sess-heavy"}):
            code4, fourth = self.dispatch(
                role="implementation-worker", profile="standard", run_manifest=str(self.run_path),
                contract_revision=2,
            )
            self.assertEqual(code4, 0)
        code5, fifth = self.dispatch(
            role="implementation-worker", profile="standard", run_manifest=str(self.run_path),
            contract_revision=2, resume_job=str(fourth["job"]),
        )
        self.assertEqual(code5, 0)
        self.assertNotIn("resumed_from", fifth)
        self.assertIn("600,000 >= 600,000", fifth["resume_fallback_reason"])

        with self.assertRaisesRegex(agent_models.RunnerError, "--resume-job applies only to implementation-worker"):
            self.dispatch(role="reader", profile="standard", run_manifest=str(self.run_path),
                          contract_revision=2, resume_job="001-implementation")

    def test_read_dirs_are_forwarded_only_when_requested(self) -> None:
        evidence = self.root / "evidence"
        evidence.mkdir()
        code, summary = self.dispatch(
            role="reader", profile="standard", run_manifest=str(self.run_path),
            contract_revision=1, read_dirs=[str(evidence)],
        )
        self.assertEqual(code, 0)
        self.assertEqual(summary["job"], "001-reader")
        task = yaml.safe_load(Path(summary["task"]).read_text())
        self.assertEqual(task["workspace"]["read_dirs"], [str(evidence)])
        self.assertEqual(task["permissions"]["sandbox_mode"], "read_only")
        self.assertIn("You are reader.", task["agent"]["developer_instructions"])

        code, summary = self.dispatch(
            role="reader", profile="standard", run_manifest=str(self.run_path),
            contract_revision=1,
        )
        task = yaml.safe_load(Path(summary["task"]).read_text())
        self.assertNotIn("read_dirs", task["workspace"])

    def test_finding_verifier_writes_only_in_a_disposable_copy(self) -> None:
        copy = self.root / "pr-copy"
        copy.mkdir()
        code, summary = self.dispatch(role="finding-verifier", profile="standard", workspace=str(copy))
        self.assertEqual(code, 0)
        self.assertEqual(summary["job"], "verifier")
        task = yaml.safe_load(Path(summary["task"]).read_text())
        self.assertEqual(task["workspace"]["cwd"], str(copy))
        self.assertEqual(task["permissions"]["sandbox_mode"], "review_copy")
        self.assertFalse(task["permissions"]["network_access"])
        self.assertEqual(task["permissions"]["tracker_access"], "read_only")
        self.assertNotIn("host_commands", task["permissions"])
        self.assertIn("You are finding-verifier.", task["agent"]["developer_instructions"])
        self.assertNotIn("universal `completed`", task["agent"]["developer_instructions"])

        with self.assertRaisesRegex(agent_models.RunnerError, "disposable copy"):
            self.dispatch(role="finding-verifier", profile="standard",
                          run_manifest=str(self.run_path), contract_revision=1)
        with self.assertRaisesRegex(agent_models.RunnerError, "disposable copy"):
            self.dispatch(role="finding-verifier", profile="standard")
        for inside in (copy, copy / "front"):
            with patch("run_dispatch.Path.cwd", return_value=inside):
                with self.assertRaisesRegex(agent_models.RunnerError, "not the checkout you are in"):
                    self.dispatch(role="finding-verifier", profile="standard", workspace=str(copy))
        with self.assertRaisesRegex(agent_models.RunnerError, "only to implementation-worker"):
            self.dispatch(role="finding-verifier", profile="standard", workspace=str(copy),
                          unrestricted=True)
        self.assertEqual(yaml.safe_load(self.run_path.read_text())["jobs"], [])

    def test_a_reviewer_works_in_a_disposable_copy_and_reads_the_tracker_and_github(self) -> None:
        copy = self.root / "pr-copy"
        copy.mkdir()
        code, summary = self.dispatch(role="reviewer", profile="standard", workspace=str(copy),
                                      read_hosts=["pr-7.example.com"])
        self.assertEqual((code, summary["job"]), (0, "reviewer"))
        permissions = yaml.safe_load(Path(summary["task"]).read_text())["permissions"]
        self.assertEqual((permissions["sandbox_mode"], permissions["tracker_access"], permissions["network_access"]),
                         ("review_copy", "read_only", False))
        self.assertIn("gh api", permissions["host_commands"])
        self.assertEqual(permissions["read_hosts"], ["pr-7.example.com"])
        with self.assertRaisesRegex(agent_models.RunnerError, "disposable copy"):
            self.dispatch(role="reviewer", profile="standard")

    def test_a_verifier_gets_the_address_of_the_running_change_and_nothing_else(self) -> None:
        copy = self.root / "verify-copy"
        copy.mkdir()
        for hosts in (["127.0.0.1:4200"], []):
            _, summary = self.dispatch(role="finding-verifier", profile="standard", workspace=str(copy), read_hosts=hosts)
            permissions = yaml.safe_load(Path(summary["task"]).read_text())["permissions"]
            self.assertEqual(permissions.get("read_hosts", []), hosts)
            self.assertNotIn("host_commands", permissions)

    def test_project_check_is_read_only_cheap_and_reports_its_outcome(self) -> None:
        report = "outcome: review_feedback\nreason: the author asked for changes on the PR"
        with patch.dict(os.environ, {"FAKE_REPORT": report}):
            code, summary = self.dispatch(role="project-check", profile="fast", workspace=str(self.workspace))
        self.assertEqual(code, 0)
        self.assertEqual((summary["job"], summary["requested_model"], summary["effort"]),
                         ("check", "claude-haiku-5-5", "low"))
        self.assertEqual(summary["check_outcome"], "review_feedback")
        task = yaml.safe_load(Path(summary["task"]).read_text())
        self.assertEqual(task["permissions"]["sandbox_mode"], "read_only")
        self.assertFalse(task["permissions"]["network_access"])
        self.assertEqual(task["permissions"]["tracker_access"], "none")

        # A trigger names its model the short way and on the vendor of its project.
        code, summary = self.dispatch(
            role="project-check", profile="fast", workspace=str(self.workspace), vendor="claude",
            model="Haiku", effort="low", reason="trigger my progress",
        )
        self.assertEqual(summary["requested_model"], "claude-haiku-5-5")
        self.assertIsNone(summary["check_outcome"])
        code, summary = self.dispatch(
            role="project-check", profile="fast", workspace=str(self.workspace), vendor="gemini",
            model="sonnet", effort="medium", reason="trigger my progress",
        )
        self.assertEqual(summary["requested_model"], "gemini-helium")

    def test_check_outcome_reads_the_outcome_line(self) -> None:
        self.assertEqual(run_dispatch.check_outcome("outcome: noise\nreason: a bot wrote it"), "noise")
        self.assertEqual(run_dispatch.check_outcome("Some preface\n**Outcome:** `new_work_small`\n"), "new_work_small")
        self.assertIsNone(run_dispatch.check_outcome("reason: no outcome line"))
        self.assertIsNone(run_dispatch.check_outcome("outcome:"))
        self.assertIsNone(run_dispatch.check_outcome(None))

    def test_dispatch_rejects_bad_override_and_missing_args(self) -> None:
        with self.assertRaisesRegex(agent_models.RunnerError, "reason"):
            self.dispatch(role="reader", profile="fast", run_manifest=str(self.run_path),
                          contract_revision=1, model="claude-fable-5-2", effort="high")
        with self.assertRaisesRegex(agent_models.RunnerError, "contract-revision"):
            self.dispatch(role="reader", profile="fast", run_manifest=str(self.run_path))
        with self.assertRaisesRegex(agent_models.RunnerError, "ceiling"):
            self.dispatch(role="reader", profile="fast", run_manifest=str(self.run_path),
                          contract_revision=1, ceiling="Haiku")
        with self.assertRaisesRegex(agent_models.RunnerError, "executable agent-runner"):
            run_dispatch.dispatch(prompt_file=str(self.prompt), runner="/nonexistent",
                                  role="reader", profile="fast",
                                  run_manifest=str(self.run_path), contract_revision=1)
        self.assertEqual(yaml.safe_load(self.run_path.read_text())["jobs"], [])

    def test_dispatch_without_manifest_applies_ceiling_and_vendor(self) -> None:
        with patch.dict(os.environ, {"CLAUDECODE": "1", "ANTIGRAVITY_AGENT": "", "AGENT_RUNNER_CROSS_VENDOR": ""}):
            code, summary = self.dispatch(
                role="reader", profile="deep", workspace=str(self.workspace),
                ceiling="Sonnet", vendor="cross",
            )
            self.assertEqual(code, 0)
            self.assertEqual((summary["vendor"], summary["model"]), ("gemini", "gemini-helium"))
            code, summary = self.dispatch(
                role="reader", profile="critical", workspace=str(self.workspace),
                ceiling="Sonnet", vendor="gemini",
            )
        self.assertEqual(code, 0)
        self.assertEqual(summary["vendor"], "gemini")
        self.assertEqual(summary["model"], "gemini-helium")
        self.assertEqual(Path(summary["task"]).parent.stat().st_mode & 0o777, 0o700)

    def test_refused_fable_job_reruns_on_opus_xhigh(self) -> None:
        with patch.dict(os.environ, {"CLAUDECODE": "1", "FAKE_REFUSE": "1"}):
            code, summary = self.dispatch(
                role="reader", profile="critical", workspace=str(self.workspace),
            )
        self.assertEqual(code, 0)
        self.assertEqual((summary["model"], summary["effort"]), ("claude-opus-5-6", "xhigh"))
        self.assertEqual(summary["outcome_status"], "completed")
        self.assertEqual(summary["refused"]["model"], "claude-fable-5-2")
        task = yaml.safe_load(Path(summary["task"]).read_text())
        self.assertIn("stopped on a safety refusal", task["job"]["prompt"])
        self.assertIn("Goal: fix it.", task["job"]["prompt"])
        self.assertEqual(task["permissions"]["tracker_access"], "read_only")

    def test_no_tracker_reader_stays_off_the_tracker_also_on_its_fable_rerun(self) -> None:
        with patch.dict(os.environ, {"CLAUDECODE": "1", "FAKE_REFUSE": "1"}):
            code, summary = self.dispatch(
                role="reader", profile="critical", workspace=str(self.workspace), tracker=False,
            )
        self.assertEqual((code, summary["model"]), (0, "claude-opus-5-6"))
        task = yaml.safe_load(Path(summary["task"]).read_text())
        self.assertEqual(task["permissions"]["tracker_access"], "none")
        args = run_manifest._argument_parser().parse_args(
            ["dispatch", "--no-manifest", "--role", "reader", "--profile", "fast", "--prompt-file", "p", "--no-tracker"])
        self.assertTrue(args.no_tracker)

    def test_fable_job_stopped_by_its_usage_limit_reruns_on_opus_xhigh(self) -> None:
        with patch.dict(os.environ, {"CLAUDECODE": "1", "FAKE_FABLE_LIMIT": "1"}):
            code, summary = self.dispatch(
                role="reader", profile="critical", workspace=str(self.workspace),
            )
        self.assertEqual(code, 0)
        self.assertEqual((summary["model"], summary["outcome_status"]), ("claude-opus-5-6", "completed"))
        self.assertIn("hit your Fable limit", summary["fable_limit"]["error"])
        task = yaml.safe_load(Path(summary["task"]).read_text())
        self.assertIn("stopped on Fable's usage limit", task["job"]["prompt"])

    def test_large_report_is_saved_to_disk_and_attached_without_stdout_bloat(self) -> None:
        big = "Decision: proceed\nRouting status: confirmed\n\n" + ("Detail line.\n" * 300)
        req_file = self.root / "scope-reqs.md"
        req_file.write_text("- R1: enforce token cleanup\n", encoding="utf-8")
        with patch.dict(os.environ, {"FAKE_REPORT": big}):
            code, first = self.dispatch(
                role="reader", profile="standard", run_manifest=str(self.run_path),
                contract_revision=1, requirements_file=str(req_file),
            )
        self.assertEqual(code, 0)
        self.assertTrue(first["report_truncated"])
        self.assertEqual(first["decisions"], {"decision": "proceed", "routing_status": "confirmed"})
        self.assertEqual(Path(str(first["report_path"])).read_text(encoding="utf-8").strip(), big.strip())
        first_task = yaml.safe_load(Path(str(first["task"])).read_text(encoding="utf-8"))
        self.assertIn("R1: enforce token cleanup", first_task["job"]["prompt"])

        code, second = self.dispatch(
            role="implementation-worker", profile="standard", run_manifest=str(self.run_path),
            contract_revision=1, approved_by_preflight="001-reader",
            attach_reports=["001-reader"],
        )
        self.assertEqual(code, 0)
        second_task = yaml.safe_load(Path(str(second["task"])).read_text(encoding="utf-8"))
        self.assertIn("## Attached Report (001-reader)", second_task["job"]["prompt"])
        self.assertIn("Detail line.", second_task["job"]["prompt"])

    def test_include_diff_and_ephemeral_copy_work_on_uncommitted_repo(self) -> None:
        import subprocess
        git = ["git", "-C", str(self.workspace), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        (self.workspace / "app.ts").write_text("export const x = 1;\n", encoding="utf-8")
        subprocess.run([*git, "add", "app.ts"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
        (self.workspace / "app.ts").write_text("export const x = 2;\n", encoding="utf-8")
        (self.workspace / "new.ts").write_text("export const y = 3;\n", encoding="utf-8")
        (self.workspace / "package-lock.json").write_text('{"lock": 1}\n', encoding="utf-8")

        code, summary = self.dispatch(
            role="reader", profile="standard", workspace=str(self.workspace),
            include_diff="HEAD",
        )
        self.assertEqual(code, 0)
        task = yaml.safe_load(Path(str(summary["task"])).read_text(encoding="utf-8"))
        self.assertIn("export const x = 2;", task["job"]["prompt"])
        self.assertIn("export const y = 3;", task["job"]["prompt"])
        self.assertNotIn('"lock": 1', task["job"]["prompt"])

        code, ver = self.dispatch(
            role="finding-verifier", profile="standard", workspace=str(self.workspace),
            ephemeral_copy=True,
        )
        self.assertEqual(code, 0)
        ver_task = yaml.safe_load(Path(str(ver["task"])).read_text(encoding="utf-8"))
        self.assertNotEqual(Path(ver_task["workspace"]["cwd"]).resolve(), self.workspace.resolve())
        self.assertFalse(Path(ver_task["workspace"]["cwd"]).exists())

    def test_cross_vendor_falls_back_to_home_when_peer_is_below_reserve(self) -> None:
        import usage_limits
        low_info = {"vendor": "claude", "model": "claude-opus-5-6", "left": 4.0, "window": "seven_day",
                    "resets": None, "reserve": 15}
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}), \
                patch.object(usage_limits, "below_reserve", return_value=low_info):
            code, summary = self.dispatch(
                role="reader", profile="standard", workspace=str(self.workspace),
                vendor="cross",
            )
        self.assertEqual(code, 0)
        self.assertEqual(summary["vendor"], "gemini")
        self.assertEqual(summary["cross_reserve_fallback"]["left"], 4.0)

    def test_ephemeral_copy_handles_unicode_untracked_and_dangling_probe_symlinks_without_leaking_worktree(self) -> None:
        import subprocess
        git = ["git", "-C", str(self.workspace), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        (self.workspace / "base.ts").write_text("export const a = 1;\n", encoding="utf-8")
        subprocess.run([*git, "add", "base.ts"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
        (self.workspace / "отчёт.ts").write_text("export const ru = 'ok';\n", encoding="utf-8")

        preserve_dir = self.root / "saved-probes"
        with run_dispatch._ephemeral_worktree_copy(self.workspace, preserve_dir) as copy_dir:
            self.assertTrue((copy_dir / "отчёт.ts").is_file())
            (copy_dir / "probes").mkdir()
            (copy_dir / "probes" / "check.js").write_text("console.log(1);\n", encoding="utf-8")
            (copy_dir / "probes" / "dangling").symlink_to("/nonexistent/target")
            (copy_dir / "tmp" / "probes").mkdir(parents=True)
            (copy_dir / "tmp" / "probes" / "check.js").write_text("console.log(2);\n", encoding="utf-8")
            ephem_path = copy_dir

        self.assertFalse(ephem_path.exists())
        wt_list = subprocess.run([*git, "worktree", "list"], capture_output=True, text=True, check=True).stdout
        self.assertNotIn(str(ephem_path), wt_list)
        self.assertEqual((preserve_dir / "check.js").read_text(encoding="utf-8"), "console.log(1);\n")
        self.assertEqual((preserve_dir / "tmp-probes" / "check.js").read_text(encoding="utf-8"), "console.log(2);\n")

        diff_body, _ = run_dispatch._build_diff_attachment(self.workspace, "HEAD", self.root / "diff-store")
        self.assertIn("отчёт.ts", diff_body)

    def test_critical_cross_dispatch_checks_upgraded_fable_reserve_window_and_respect_reserve_flag(self) -> None:
        import usage_limits
        seen_models: list[str] = []

        def fake_below(vendor: str, model: str, reserve: int | None = None):
            seen_models.append(model)
            if "fable" in model:
                return {"vendor": vendor, "model": model, "left": 3.0, "window": "model",
                        "window_model": "Fable", "resets": None, "reserve": 15}
            return None

        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}), \
                patch.object(usage_limits, "below_reserve", side_effect=fake_below):
            code, summary = self.dispatch(
                role="reader", profile="critical", workspace=str(self.workspace),
                vendor="cross",
            )
            self.assertEqual((code, summary["vendor"]), (0, "gemini"))
            self.assertEqual(seen_models[-1], "claude-fable-5-2")

            seen_models.clear()
            code2, summary2 = self.dispatch(
                role="reader", profile="critical", workspace=str(self.workspace),
                vendor="claude", respect_reserve=True,
            )
            self.assertEqual((code2, summary2["vendor"]), (0, "gemini"))
            self.assertEqual(seen_models[-1], "claude-fable-5-2")

    def test_a_review_and_a_worker_of_any_size_compact_at_one_point_and_no_other_job_does(self) -> None:
        import agent_runner

        def supervision(vendor_name: str, role: str, profile: str) -> dict:
            _, summary = self.dispatch(role=role, profile=profile, workspace=str(self.workspace), vendor=vendor_name)
            path = Path(str(summary["task"]))
            return agent_runner.parse_task(path.read_bytes(), path)["supervision"]

        for vendor_name, window, finish, limits in (
            ("claude", 500000, 430000, (600000, 680000)),
            ("gemini", 650000, 600000, (760000, 860000)),
            ("codex", 210000, 210000, (210000, 240000)),
        ):
            for role, profile in itertools.product(("reviewer", "implementation-worker"), run_dispatch.PROFILES):
                with self.subTest(vendor=vendor_name, role=role, profile=profile):
                    given = supervision(vendor_name, role, profile)
                    self.assertEqual(given["compaction"], {"window_tokens": window, "finish_tokens": finish})
                    context = given["context"]
                    self.assertEqual((context["soft_limit_tokens"], context["hard_limit_tokens"]), limits)
            for role in ("reader", "finding-verifier"):
                with self.subTest(vendor=vendor_name, role=role):
                    self.assertNotIn("compaction", supervision(vendor_name, role, "deep"))
        # A last answer with many claims takes Claude two minutes.
        for profile in run_dispatch.PROFILES:
            self.assertGreaterEqual(run_dispatch.budget_for(profile, "claude-opus-5-6", "reviewer")[2], 120, profile)
        # A verifier answers for a group of claims, so its context is a reader's.
        self.assertEqual(run_dispatch.budget_for("standard", "claude-opus-5-6", "finding-verifier"),
                         run_dispatch.budget_for("standard", "claude-opus-5-6", "reader"))

        # The count, or that it is not known, comes back with the job.
        for count in (3, None):
            with patch.dict(os.environ, {"FAKE_COMPACTIONS": json.dumps(count)}):
                code, summary = self.dispatch(role="reviewer", profile="fast", workspace=str(self.workspace))
            self.assertEqual((code, summary["compactions"]), (0, count))

    def test_readers_get_wider_budgets_with_the_profile(self) -> None:
        import agent_runner

        for vendor_name, expected_fast, expected_std, expected_deep in (
            ("claude", (155000, 180000), (340000, 400000), (420000, 480000)),
            ("gemini", (225000, 260000), (340000, 400000), (420000, 480000)),
        ):
            prev = (0, 0)
            for prof in run_dispatch.PROFILES:
                _, res = self.dispatch(
                    role="reader", profile=prof, workspace=str(self.workspace),
                    vendor=vendor_name,
                )
                task_path = Path(str(res["task"]))
                task_doc = agent_runner.parse_task(task_path.read_bytes(), task_path)
                limits = (
                    task_doc["supervision"]["context"]["soft_limit_tokens"],
                    task_doc["supervision"]["context"]["hard_limit_tokens"],
                )
                self.assertGreaterEqual(limits[0], prev[0], (vendor_name, prof))
                self.assertGreaterEqual(limits[1], prev[1], (vendor_name, prof))
                prev = limits
                if prof == "fast":
                    self.assertEqual(limits, expected_fast)
                if prof == "standard":
                    self.assertEqual(limits, expected_std)
                if prof == "deep":
                    self.assertEqual(limits, expected_deep)

    def test_include_diff_keeps_prod_inline_when_large_tests_spill(self) -> None:
        import subprocess
        git = ["git", "-C", str(self.workspace), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        (self.workspace / "service.ts").write_text("export const v = 1;\n", encoding="utf-8")
        subprocess.run([*git, "add", "service.ts"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)

        (self.workspace / "service.ts").write_text("export const v = 42;\n", encoding="utf-8")
        big_spec = "\n".join(f"it('case {i}', () => expect({i}).toBe({i}));" for i in range(1600)) + "\n"
        (self.workspace / "service.spec.ts").write_text(big_spec, encoding="utf-8")

        store = self.root / "split-diff"
        body, extra_dir = run_dispatch._build_diff_attachment(self.workspace, "HEAD", store)
        self.assertIsNotNone(extra_dir)
        self.assertIn("### Production Diff (inline,", body)
        self.assertIn("export const v = 42;", body)
        self.assertIn("test-diff.patch", body)
        self.assertNotIn("case 1599", body)
        self.assertTrue((store / "test-diff.patch").is_file())
        self.assertIn("case 1599", (store / "test-diff.patch").read_text(encoding="utf-8"))

    def test_ephemeral_copy_supports_explicit_ref_and_links_front_dist_and_version_json(self) -> None:
        import subprocess
        git = ["git", "-C", str(self.workspace), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        (self.workspace / ".gitignore").write_text("front/dist/\nfront/version.json\n", encoding="utf-8")
        (self.workspace / "front").mkdir()
        (self.workspace / "front" / "code.ts").write_text("export const rev = 1;\n", encoding="utf-8")
        subprocess.run([*git, "add", ".gitignore", "front/code.ts"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "r1"], check=True)
        r1 = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()

        (self.workspace / "front" / "code.ts").write_text("export const rev = 2;\n", encoding="utf-8")
        subprocess.run([*git, "add", "front/code.ts"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "r2"], check=True)
        (self.workspace / "front" / "dist" / "bakery").mkdir(parents=True)
        (self.workspace / "front" / "dist" / "bakery" / "index.js").write_text("module.exports = 'ok';\n", encoding="utf-8")
        (self.workspace / "front" / "dist" / "types.js").write_text("module.exports = {};\n", encoding="utf-8")
        (self.workspace / "front" / "dist" / "test-out").mkdir()
        (self.workspace / "front" / "dist" / "test-out" / "donor.txt").write_text("donor\n", encoding="utf-8")
        (self.workspace / "front" / "dist" / "out-tsc").mkdir()
        (self.workspace / "front" / "dist" / "out-tsc" / "donor.js").write_text("donor\n", encoding="utf-8")
        (self.workspace / "front" / "version.json").write_text('{"version":"3.210.0"}\n', encoding="utf-8")

        with run_dispatch._ephemeral_worktree_copy(self.workspace, self.root / "p", ref=r1) as copy_dir:
            self.assertEqual((copy_dir / "front" / "code.ts").read_text(encoding="utf-8"), "export const rev = 1;\n")
            copy_dist = copy_dir / "front" / "dist"
            self.assertTrue(copy_dist.is_dir())
            self.assertFalse(copy_dist.is_symlink())
            self.assertEqual((copy_dist / "bakery" / "index.js").read_text(encoding="utf-8"), "module.exports = 'ok';\n")
            self.assertEqual((copy_dist / "types.js").read_text(encoding="utf-8"), "module.exports = {};\n")
            self.assertFalse((copy_dist / "test-out").exists())
            self.assertFalse((copy_dist / "out-tsc").exists())
            # Karma writing into front/dist/test-out stays strictly inside the ephemeral copy.
            (copy_dist / "test-out").mkdir()
            (copy_dist / "test-out" / "karma.spec.js").write_text("local\n", encoding="utf-8")
            self.assertFalse((self.workspace / "front" / "dist" / "test-out" / "karma.spec.js").exists())
            self.assertTrue((copy_dir / "front" / "version.json").is_file())

    def test_ephemeral_copy_falls_back_to_parent_checkout_dependencies_from_bare_subworktree(self) -> None:
        import subprocess
        git = ["git", "-C", str(self.workspace), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        (self.workspace / ".gitignore").write_text("front/node_modules/\nfront/version.json\n", encoding="utf-8")
        (self.workspace / "front").mkdir()
        (self.workspace / "front" / "code.ts").write_text("export const x = 1;\n", encoding="utf-8")
        subprocess.run([*git, "add", ".gitignore", "front/code.ts"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)

        (self.workspace / "front" / "node_modules" / "karma").mkdir(parents=True)
        (self.workspace / "front" / "node_modules" / "karma" / "index.js").write_text("ok\n", encoding="utf-8")
        (self.workspace / "front" / "version.json").write_text('{"version":"3.210.0"}\n', encoding="utf-8")

        bare_sub = self.workspace / ".claude" / "worktrees" / "review-sub"
        subprocess.run([*git, "worktree", "add", "-b", "worktree-review-sub", str(bare_sub)], check=True, capture_output=True)
        self.assertFalse((bare_sub / "front" / "node_modules").exists())

        with run_dispatch._ephemeral_worktree_copy(bare_sub, self.root / "p2") as copy_dir:
            self.assertTrue((copy_dir / "front" / "node_modules").is_symlink())
            self.assertEqual((copy_dir / "front" / "node_modules" / "karma" / "index.js").read_text(encoding="utf-8"), "ok\n")
            self.assertTrue((copy_dir / "front" / "version.json").is_file())

    def test_usage_table_prefers_the_recorded_main_chat_and_route_accepts_overrides(self) -> None:
        agy_dir = self.root / "agy-app"
        owner_cid = "owner-conv-1111"
        caller_cid = "caller-conv-2222"
        for cid, unc, cached, out in ((owner_cid, 12345, 67890, 444), (caller_cid, 999999, 888888, 777)):
            tp = agy_dir / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
            tp.parent.mkdir(parents=True)
            tp.write_text(
                json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": unc, "cache_read_tokens": cached, "output_tokens": out}) + "\n",
                encoding="utf-8",
            )
        doc = yaml.safe_load(self.run_path.read_text(encoding="utf-8"))
        doc["run"]["main_chat"] = {"vendor": "gemini", "session_id": owner_cid}
        self.run_path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")

        with patch.dict(os.environ, {"ANTIGRAVITY_APP_DATA_DIR": str(agy_dir), "ANTIGRAVITY_CONVERSATION_ID": caller_cid}):
            table = run_dispatch.usage_table(str(self.run_path))
        self.assertIn("| main | | | | 12,345 | 67,890 | 0 | 444 (0) |", table)
        self.assertNotIn("999,999", table)

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = run_manifest.main([
                "route", "--role", "finding-verifier", "--profile", "standard",
                "--vendor", "gemini", "--model", "claude-opus-5-6", "--effort", "high",
                "--reason", "review-task verifier at review model",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(
            buf.getvalue().strip(),
            "gemini-4-neon high (override: review-task verifier at review model; gemini vendor)",
        )

    def test_format_tier_maps_all_vendors_and_falls_back(self) -> None:
        self.assertEqual(agent_models.format_tier("claude-haiku-5-5", "low"), "T1 low (claude-haiku-5-5)")
        self.assertEqual(agent_models.format_tier("claude-sonnet-5-6", "high"), "T2 high (claude-sonnet-5-6)")
        self.assertEqual(agent_models.format_tier("claude-opus-5-6", "high"), "T3 high (claude-opus-5-6)")
        self.assertEqual(agent_models.format_tier("claude-fable-5-2", "high"), "T4 high (claude-fable-5-2)")
        self.assertEqual(
            agent_models.format_tier("gemini-helium", "low", role="project-check"),
            "T1 low (gemini-helium)",
        )
        self.assertEqual(
            agent_models.format_tier("gemini-helium", "high", role="implementation-worker"),
            "T2 high (gemini-helium)",
        )
        self.assertEqual(
            agent_models.format_tier("gemini-4-hydrogen", "low", role="project-check"),
            "T1 low (gemini-4-hydrogen)",
        )
        self.assertEqual(
            agent_models.format_tier("gemini-4-hydrogen", "high", role="implementation-worker"),
            "T2 high (gemini-4-hydrogen)",
        )
        self.assertEqual(agent_models.format_tier("gemini-4-neon", "high"), "T3 high (gemini-4-neon)")
        self.assertEqual(agent_models.format_tier("gemini-4-neon", "xhigh"), "T3 xhigh (gemini-4-neon)")
        self.assertEqual(agent_models.format_tier("gemini-4-carbon", "high"), "T4 high (gemini-4-carbon)")
        self.assertEqual(agent_models.format_tier("custom-model", "medium"), "custom-model medium")

    def test_home_vendor_recognizes_antigravity_conversation_id_and_dispatch_returns_usage(self) -> None:
        with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "conv-child-1", "ANTIGRAVITY_AGENT": "", "CLAUDECODE": ""}):
            self.assertEqual(agent_vendors.home_vendor(), "gemini")

        prompt_file = self.root / "p-usage.md"
        prompt_file.write_text("hello\n", encoding="utf-8")
        code, out_yaml = run_dispatch.dispatch(
            role="reader",
            profile="standard",
            prompt_file=str(prompt_file),
            run_manifest=str(self.run_path),
            contract_revision=1,
            runner=str(self.runner),
        )
        self.assertEqual(code, 0)
        parsed = yaml.safe_load(out_yaml)
        self.assertEqual(parsed["usage"]["input_tokens"], 100)
        self.assertEqual(parsed["usage"]["output_tokens"], 7)

    def test_populate_worktree_dependencies_prefers_lockfile_matching_donor_and_skips_stale(self) -> None:
        import subprocess
        repo = self.root / "lock-repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "dev"], check=True)
        front = repo / "front"
        front.mkdir()
        target_lock = {
            "lockfileVersion": 3,
            "packages": {
                "": {"name": "front"},
                "projects/chat": {"version": "1.0.0"},
                "node_modules/bowser": {"version": "2.11.0"},
                "node_modules/bundled-dep": {"version": "1.0.0", "inBundle": True},
                "node_modules/darwin-only": {"version": "1.0.0", "optional": True},
            },
        }
        (front / "package-lock.json").write_text(json.dumps(target_lock), encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "front/package-lock.json"], check=True)
        subprocess.run(
            ["git", "-C", str(repo), "-c", "user.email=t@e.com", "-c", "user.name=t", "commit", "-q", "-m", "init"],
            check=True,
        )
        # Main checkout has STALE front/node_modules (old bowser 1.0.0)
        stale_nm = front / "node_modules"
        stale_nm.mkdir()
        (stale_nm / ".package-lock.json").write_text(
            json.dumps({"packages": {"node_modules/bowser": {"version": "1.0.0"}}}),
            encoding="utf-8",
        )
        (stale_nm / "marker.txt").write_text("stale", encoding="utf-8")

        # Target ephemeral checkout when ONLY stale donor exists -> MUST NOT link stale node_modules
        target_only_stale = self.root / "ephem-1"
        (target_only_stale / "front").mkdir(parents=True)
        (target_only_stale / "front" / "package-lock.json").write_text(json.dumps(target_lock), encoding="utf-8")
        run_dispatch.populate_worktree_dependencies(repo, target_only_stale)
        self.assertFalse((target_only_stale / "front" / "node_modules").exists())

        # Add a FRESH sibling worktree whose .package-lock.json matches required packages (omitting optional darwin-only)
        fresh_wt = self.root / "fresh-wt"
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(fresh_wt)], check=True)
        fresh_nm = fresh_wt / "front" / "node_modules"
        fresh_nm.mkdir()
        (fresh_nm / ".package-lock.json").write_text(
            json.dumps({"packages": {"node_modules/bowser": {"version": "2.11.0"}}}),
            encoding="utf-8",
        )
        (fresh_nm / "marker.txt").write_text("fresh", encoding="utf-8")

        target_with_fresh = self.root / "ephem-2"
        (target_with_fresh / "front").mkdir(parents=True)
        (target_with_fresh / "front" / "package-lock.json").write_text(json.dumps(target_lock), encoding="utf-8")
        run_dispatch.populate_worktree_dependencies(repo, target_with_fresh)
        self.assertTrue((target_with_fresh / "front" / "node_modules").is_symlink())
        self.assertEqual((target_with_fresh / "front" / "node_modules" / "marker.txt").read_text(encoding="utf-8"), "fresh")

    def test_a_sub_project_that_front_links_gets_the_dependencies_its_lockfile_asks_for(self) -> None:
        import subprocess
        repo, fresh = self.root / "linked-sub", self.root / "linked-sub-fresh"
        sub = "front/projects/ds"
        (repo / sub).mkdir(parents=True)
        lock = {version: json.dumps({"packages": {"node_modules/dep": {"version": version}}}) for version in ("1.0.0", "2.0.0")}
        (repo / sub / "package-lock.json").write_text(lock["2.0.0"], encoding="utf-8")
        git = ["git", "-C", str(repo), "-c", "user.email=t@e.com", "-c", "user.name=t"]
        for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "i"], ["worktree", "add", "-q", "--detach", str(fresh)]):
            subprocess.run([*git, *args], check=True)
        # The install of the checkout the copy is made from is stale; another one has what the lockfile asks for.
        for folder, version in ((repo, "1.0.0"), (fresh, "2.0.0")):
            (folder / sub / "node_modules").mkdir(parents=True)
            (folder / sub / "node_modules/.package-lock.json").write_text(lock[version], encoding="utf-8")
        (repo / "front/node_modules").mkdir()
        (repo / "front/node_modules/ds").symlink_to("../projects/ds")
        with run_dispatch._ephemeral_worktree_copy(repo, self.root / "p", ref="HEAD") as copy:
            self.assertEqual((copy / sub / "node_modules").resolve(), fresh / sub / "node_modules")

    def test_resolve_worker_resume_uses_max_peak_and_usage_across_session_jobs(self) -> None:
        r1, r2 = self.root / "r1.yaml", self.root / "r2.yaml"
        r1.write_text(yaml.safe_dump({"attempts": [{"thread_id": "s1", "context_peak_tokens": 1000, "token_usage": {"last": {"input_tokens": 1000}}}]}))
        r2.write_text(yaml.safe_dump({"attempts": [{"thread_id": "s1", "context_peak_tokens": 2000, "token_usage": {"last": {"input_tokens": 2500}}}]}))
        doc = {"jobs": [{"id": f"00{i}", "role": "implementation-worker", "contract_revision": 1, "model": "gemini-4-carbon", "result_path": str(p)}
                        for i, p in ((1, r1), (2, r2))]}
        self.assertEqual(run_dispatch._resolve_worker_resume(doc, "001", contract_revision=1, selected_model="gemini-4-carbon", profile="standard"),
                         ("s1", 2000, None, {"input_tokens": 2500}))
        r2.write_text(yaml.safe_dump({"attempts": [{"thread_id": "s1", "context_peak_tokens": 999_999}]}))
        self.assertEqual(run_dispatch._resolve_worker_resume(doc, "001", contract_revision=1, selected_model="gemini-4-carbon", profile="standard")[:2], (None, 999_999))

    def test_parallel_ephemeral_worktree_copies_do_not_race(self) -> None:
        import concurrent.futures, subprocess
        repo = self.root / "parallel-wt"; repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
        (repo / "a.txt").write_text("b\n"); subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@e.com", "-c", "user.name=t", "commit", "-qm", "i"], check=True)
        def copy_name(i: int) -> str:
            with run_dispatch._ephemeral_worktree_copy(repo, self.root / f"p-{i}") as d: return d.name
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            names = list(pool.map(copy_name, range(6)))
        self.assertEqual((len(set(names)), subprocess.run(["git", "-C", str(repo), "worktree", "list", "--porcelain"], capture_output=True, text=True, check=True).stdout.count("worktree ")), (6, 1))


if __name__ == "__main__":
    unittest.main()
