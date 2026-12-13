from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_projects
import blueprint_workflow as bw
import project_messages
import project_watch
import run_chat
import run_manifest as manifest
import workflow_context as wctx


class BlueprintWorkflowAndWatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "dev")
        (self.repo / "app.py").write_text("x = 1\n", encoding="utf-8")
        self.git("add", "app.py")
        self.git("commit", "-q", "-m", "chore: init")
        self.projects_home = self.root / "agent-projects"
        self.projects_home.mkdir()
        (self.projects_home / "tickets").mkdir()
        (self.projects_home / "triggers").mkdir()

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
            check=True,
            capture_output=True,
            text=True,
        )

    def test_run_manifest_blueprint_outside_session_and_no_ceiling_bypass_inside_session(self) -> None:
        # 1. Outside any live chat session, blueprint_run_id initializes and verifies cleanly.
        with patch.dict(os.environ, {}, clear=True):
            path = manifest.init_manifest(
                str(self.repo),
                mode="explicit_ceiling",
                maximum_model="sonnet",
                blueprint_run_id="bp-1",
                blueprint_main_model="gemini-4-hydrogen",
            )
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertEqual(doc["run"]["model_policy"]["mode"], "explicit_ceiling")
            self.assertEqual(doc["run"]["model_policy"]["maximum_model"], "claude-sonnet-5-5")
            # Re-verify succeeds via existing _verify_model_policy!
            manifest._verify_model_policy(doc["run"])

        # 2. Inside a live Claude session invoked with `/develop-task E Haiku`, blueprint_run_id
        #    MUST NOT bypass the transcript ceiling!
        claude_dir = self.root / ".claude"
        proj_dir = claude_dir / "projects" / "test"
        proj_dir.mkdir(parents=True)
        session_id = "claude-sess-1"
        (proj_dir / f"{session_id}.jsonl").write_text(
            json.dumps({
                "type": "user",
                "uuid": "u1",
                "message": {"content": "/develop-task E Haiku fix auth"},
            }) + "\n",
            encoding="utf-8",
        )
        env = {"CLAUDE_CONFIG_DIR": str(claude_dir), "CLAUDE_CODE_SESSION_ID": session_id, "CLAUDECODE": "1"}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(manifest.ManifestError):
                manifest.init_manifest(
                    str(self.repo),
                    mode="adaptive",
                    blueprint_run_id="bp-bypass-attempt",
                )
            # Passing matching policy succeeds and keeps Haiku ceiling!
            valid = manifest.init_manifest(str(self.repo), blueprint_run_id="bp-ok")
            vdoc = yaml.safe_load(valid.read_text(encoding="utf-8"))
            self.assertEqual(vdoc["run"]["model_policy"]["maximum_model"], "claude-haiku-5-5")

        # 3. Inside Antigravity with NO transcript on disk, blueprint_run_id MUST fail closed (no bypass!).
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1", "ANTIGRAVITY_CONVERSATION_ID": "missing-conv"}, clear=True):
            with self.assertRaises(manifest.ManifestError):
                manifest.init_manifest(str(self.repo), blueprint_run_id="bp-agy-bypass")

        # 4. Inside CLAUDECODE=1 without CLAUDE_CODE_SESSION_ID, blueprint_run_id MUST also fail closed.
        with patch.dict(os.environ, {"CLAUDECODE": "1"}, clear=True):
            with self.assertRaises(manifest.ManifestError):
                manifest.init_manifest(str(self.repo), blueprint_run_id="bp-claude-bypass")

    def test_run_chat_child_env_threads_extra_env_and_scrubs_antigravity_metadata(self) -> None:
        base_env = {
            "PATH": os.environ.get("PATH", "/usr/bin"),
            "ANTIGRAVITY_AGENT": "1",
            "ANTIGRAVITY_SOURCE_METADATA": '{"conversationId":"secret"}',
            "ANTIGRAVITY_VSCODE_HOST": "1",
            "ANTIGRAVITY_AGENTAPI_EXE": "/bin/x",
            "CLAUDECODE": "1",
        }
        with patch.dict(os.environ, base_env, clear=True):
            child = run_chat._child_env({"AGENT_WORKFLOW_INNER": "1", "AGENT_PROJECTS_PAIR": "p1", "CLAUDECODE": "1"})
        self.assertEqual(child["AGENT_WORKFLOW_INNER"], "1")
        self.assertEqual(child["AGENT_PROJECTS_PAIR"], "p1")
        self.assertEqual(child["AGENT_RUNNER_HEADLESS_CHAT"], "1")
        for leaked in ("ANTIGRAVITY_AGENT", "ANTIGRAVITY_SOURCE_METADATA", "ANTIGRAVITY_VSCODE_HOST", "ANTIGRAVITY_AGENTAPI_EXE", "CLAUDECODE"):
            self.assertNotIn(leaked, child)

    def test_agent_review_paired_cross_runs_parallel_with_inner_env_and_reserve_degradation(self) -> None:
        seen_envs: list[dict[str, str]] = []

        def fake_chat_start(**kwargs):
            seen_envs.append(dict(kwargs.get("extra_env") or {}))
            rdir = Path(kwargs["run_dir"])
            rdir.mkdir(parents=True, exist_ok=True)
            res = rdir / "result-1.md"
            res.write_text("### Verdict\nready: looks clean\n\n### Findings\nnone\n", encoding="utf-8")
            summary = {
                "chat": str(rdir), "vendor": kwargs["vendor"], "model": kwargs["model"],
                "effort": kwargs["effort"], "session": "s1", "turn": 1, "status": "completed",
                "result": str(res), "usage": {"input_tokens": 100, "output_tokens": 20}, "cost_usd": 0.01, "error": None,
            }
            return 0, yaml.safe_dump(summary)

        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-neon", "status": "selected", "reason": "ok"}),
            patch("vendor_routing.select_cross_vendor", return_value={"vendor": "claude", "model": "claude-opus-5-5", "status": "selected", "reason": "ok"}),
            patch("run_chat.start", side_effect=fake_chat_start),
        ):
            code, out, state = bw.run_review(
                target="local", workspace=str(self.repo), depth="deep", cross=True, no_analysis=True
            )
        self.assertEqual(code, 0)
        self.assertEqual(state["status"], "completed")
        self.assertEqual(len(state["reviews"]), 2)
        self.assertTrue(Path(state["report_path"]).is_file())
        self.assertEqual(len(seen_envs), 2)
        for e in seen_envs:
            self.assertEqual(e.get("AGENT_WORKFLOW_INNER"), "1")
            self.assertTrue(e.get("AGENT_PROJECTS_PAIR"))

        # Reserve degradation: when cross vendor is skipped_reserve, runs single primary review cleanly.
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-neon", "status": "selected", "reason": "ok"}),
            patch("vendor_routing.select_cross_vendor", return_value={"vendor": None, "model": None, "status": "skipped_reserve", "reason": "claude < 15%"}),
            patch("run_chat.start", side_effect=fake_chat_start),
        ):
            code2, out2, state2 = bw.run_review(
                target="local", workspace=str(self.repo), depth="deep", cross=True, no_analysis=True
            )
        self.assertEqual(code2, 0)
        self.assertEqual(len(state2["reviews"]), 1)
        self.assertEqual(state2["secondary_skipped_reason"], "claude < 15%")
        self.assertIn("secondary skipped", out2)

    def test_agent_brainstorm_writes_main_checkout_scope_path_from_linked_worktree(self) -> None:
        wt = self.root / "wt-brainstorm"
        self.git("worktree", "add", "-q", "-b", "feat/bs", str(wt))
        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-neon", "status": "selected", "reason": "ok"}),
        ):
            code, out, state = bw.run_brainstorm(target="UIB-999", workspace=str(wt), depth="bounded")
        self.assertEqual(code, 0)
        self.assertEqual(state["status"], "ready_for_synthesis")
        self.assertTrue(state["scope_path"].startswith(str(self.repo / ".agent-reports")))
        self.assertTrue(Path(state["bundle_path"]).is_file())
        self.assertIn(wctx.FOR_CHAT_MARKER, out)

        # Headless & interactive runs include `<tier> <effort> (<exact model id>)` next to each pre-run specialist report.
        captured_prompts: list[str] = []

        def fake_dispatch(**kwargs):
            role = kwargs["role"]
            rep = self.root / f"{role}.md"
            rep.write_text(f"# {role} report\n", encoding="utf-8")
            by_role = {
                "approach-planner": ("gemini-4-neon", "high"),
                "code-simplicity-review": ("gemini-4-hydrogen", "high"),
                "test-review": ("claude-sonnet-5-5", "medium"),
            }
            model_id, eff = by_role[role]
            return 0, yaml.safe_dump({
                "execution_status": "completed",
                "model": model_id,
                "effort": eff,
                "report_path": str(rep),
                "usage": {"input_tokens": 10},
            })

        def fake_synth(**kwargs):
            captured_prompts.append(Path(kwargs["prompt_file"]).read_text(encoding="utf-8"))
            rdir = Path(kwargs["run_dir"])
            res = rdir / "result-1.md"
            res.write_text("### Verdict\nready to develop\n", encoding="utf-8")
            return 0, yaml.safe_dump({"status": "completed", "result": str(res), "session": "s-bs"})

        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-neon", "status": "selected", "reason": "ok"}),
            patch("run_dispatch.dispatch", side_effect=fake_dispatch),
            patch("run_chat.start", side_effect=fake_synth),
        ):
            code_i, out_i, state_i = bw.run_brainstorm(
                target="UIB-999", workspace=str(self.repo), depth="bounded",
                with_planner=True, with_cost_check=True, with_test_review=True, headless=False,
            )
            code_h, _, state_h = bw.run_brainstorm(
                target="UIB-999", workspace=str(self.repo), depth="bounded",
                with_planner=True, with_cost_check=True, with_test_review=True, headless=True,
            )

        self.assertEqual((code_i, code_h), (0, 0))
        self.assertIn("T3 high (gemini-4-neon)", out_i)
        self.assertIn("T2 high (gemini-4-hydrogen)", out_i)
        self.assertIn("T2 medium (claude-sonnet-5-5)", out_i)
        self.assertEqual(state_h["planner_model"], "T3 high (gemini-4-neon)")
        self.assertEqual(state_h["cost_check_model"], "T2 high (gemini-4-hydrogen)")
        self.assertEqual(state_h["test_review_model"], "T2 medium (claude-sonnet-5-5)")
        self.assertEqual(len(captured_prompts), 1)
        self.assertIn("[T3 high (gemini-4-neon)]", captured_prompts[0])
        self.assertIn("[T2 high (gemini-4-hydrogen)]", captured_prompts[0])
        self.assertIn("[T2 medium (claude-sonnet-5-5)]", captured_prompts[0])

    def test_agent_dev_bootstrap_exec_cycle_autofix_reduction_and_closeout(self) -> None:
        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-hydrogen", "status": "selected", "reason": "ok"}),
        ):
            b_code, _, b_state = bw.dev_bootstrap(target="local", workspace=str(self.repo), base="dev")
        self.assertEqual(b_code, 0)
        run_dir = str(Path(b_state["bundle_path"]).parent)
        contract = Path(run_dir) / "contract.md"
        contract.write_text("Goal: add feature\n", encoding="utf-8")

        calls: list[dict] = []

        def fake_dispatch(**kwargs):
            calls.append(kwargs)
            idx = len(calls)
            rep = Path(run_dir) / f"job-{idx}.md"
            if kwargs["role"] == "implementation-worker" and idx == 1:
                # Introduce a Python syntax error + >80 lines to trigger BOTH autofix AND Reduction Pass!
                (self.repo / "app.py").write_text("def broken(:\n" + "x = 1\n" * 90, encoding="utf-8")
                rep.write_text("implemented\n", encoding="utf-8")
                return 0, yaml.safe_dump({"job": "001-implementation", "execution_status": "completed", "report_path": str(rep), "model": "gemini-4-hydrogen"})
            if kwargs["role"] == "implementation-worker" and idx == 2:
                # Autofix round fixes syntax error (keeping >80 lines so Reduction Pass triggers!)
                self.assertEqual(kwargs.get("resume_job"), "001-implementation")
                (self.repo / "app.py").write_text("x = 1\n" * 90, encoding="utf-8")
                rep.write_text("fixed syntax\n", encoding="utf-8")
                return 0, yaml.safe_dump({"job": "002-implementation", "execution_status": "completed", "report_path": str(rep), "model": "gemini-4-hydrogen"})
            if kwargs["role"] == "code-simplicity-review":
                rep.write_text("- Delete 80 duplicate assignment lines in app.py\n", encoding="utf-8")
                return 0, yaml.safe_dump({"job": "003-simplicity", "execution_status": "completed", "report_path": str(rep), "model": "gemini-4-hydrogen"})
            # Reduction apply via --resume-job
            self.assertEqual(kwargs.get("resume_job"), "002-implementation")
            (self.repo / "app.py").write_text("x = 2\n", encoding="utf-8")
            rep.write_text("reduced\n", encoding="utf-8")
            return 0, yaml.safe_dump({"job": "004-implementation", "execution_status": "completed", "report_path": str(rep), "model": "gemini-4-hydrogen"})

        with patch.dict(os.environ, env, clear=True), patch("run_dispatch.dispatch", side_effect=fake_dispatch):
            e_code, e_out, e_state = bw.dev_exec_cycle(
                run_dir=run_dir, contract_file=str(contract), profile="standard", base="dev", max_fix_rounds=2
            )
        self.assertEqual(e_code, 0)
        self.assertEqual(len(calls), 4)  # worker -> autofix -> simplicity -> reduction-apply
        self.assertTrue(e_state["last_reduction"]["ran"])
        self.assertTrue(e_state["last_reduction"]["applied"])
        self.assertEqual(e_state["last_worker_job_id"], "004-implementation")
        self.assertIn("exec-cycle passed", e_out)

        # Closeout finishes run.yaml cleanly
        with patch.dict(os.environ, env, clear=True):
            c_code, c_out, c_state = bw.dev_closeout(run_dir=run_dir, status="completed")
        self.assertEqual(c_code, 0)
        self.assertEqual(c_state["status"], "completed")
        self.assertIn("| Job | Model / effort |", c_out)
        # Outside a live develop-task session with no notes_file, synthetic CLI invocation is NOT saved as original-request.md.
        self.assertIsNone(b_state.get("original_request_path"))

    def test_agent_dev_verbatim_request_flows_to_bootstrap_worker_reduction_and_final_review(self) -> None:
        verbatim_phrase = "сейчас там простенько сделано у других кнопок, нужно так же сделать"
        app_dir = self.root / "agy"
        logs = app_dir / "brain" / "conv-verbatim" / ".system_generated" / "logs"
        logs.mkdir(parents=True)
        (logs / "transcript.jsonl").write_text(
            "\n".join([
                json.dumps({
                    "type": "USER_INPUT",
                    "step_index": 0,
                    "content": f"<USER_REQUEST>/develop-task UIB-6950 {verbatim_phrase}</USER_REQUEST>",
                }),
                json.dumps({"type": "PLANNER_RESPONSE", "model": "gemini-4-hydrogen-medium"}),
            ]) + "\n",
            encoding="utf-8",
        )
        env = {
            "AGENT_PROJECTS_HOME": str(self.projects_home),
            "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing"),
            "ANTIGRAVITY_AGENT": "1",
            "ANTIGRAVITY_CONVERSATION_ID": "conv-verbatim",
            "ANTIGRAVITY_APP_DATA_DIR": str(app_dir),
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-hydrogen", "status": "selected", "reason": "ok"}),
        ):
            b_code, b_out, b_state = bw.dev_bootstrap(target="local", workspace=str(self.repo), base="dev")
        self.assertEqual(b_code, 0)
        orig_path = Path(str(b_state["original_request_path"]))
        self.assertTrue(orig_path.is_file())
        self.assertIn(verbatim_phrase, orig_path.read_text(encoding="utf-8"))
        self.assertIn("Original request (verbatim)", b_out)
        self.assertIn(verbatim_phrase, Path(b_state["bundle_path"]).read_text(encoding="utf-8"))

        run_dir = str(Path(b_state["bundle_path"]).parent)
        contract = Path(run_dir) / "contract.md"
        contract.write_text("Goal: add hover bg-basic-transparent-100! to button\n", encoding="utf-8")

        captured_worker_prompts: list[str] = []
        captured_red_req_files: list[str] = []

        def fake_dispatch(**kwargs):
            role = kwargs["role"]
            rep = Path(run_dir) / f"{role}-{len(captured_worker_prompts)}.md"
            if role == "implementation-worker":
                captured_worker_prompts.append(Path(kwargs["prompt_file"]).read_text(encoding="utf-8"))
                # Trigger Reduction Pass (>80 changed lines)
                (self.repo / "app.py").write_text("x = 1\n" * 90, encoding="utf-8")
                rep.write_text("implemented\n", encoding="utf-8")
                return 0, yaml.safe_dump({"job": "001-implementation", "execution_status": "completed", "report_path": str(rep), "model": "gemini-4-hydrogen"})
            if role == "code-simplicity-review":
                captured_red_req_files.append(Path(kwargs["requirements_file"]).read_text(encoding="utf-8"))
                rep.write_text("Cut list: none\n", encoding="utf-8")
                return 0, yaml.safe_dump({"job": "002-simplicity", "execution_status": "completed", "report_path": str(rep), "model": "gemini-4-hydrogen"})
            raise AssertionError(f"unexpected role: {role}")

        with patch.dict(os.environ, env, clear=True), patch("run_dispatch.dispatch", side_effect=fake_dispatch):
            e_code, _, _ = bw.dev_exec_cycle(
                run_dir=run_dir, contract_file=str(contract), profile="standard", base="dev", max_fix_rounds=0
            )
        self.assertEqual(e_code, 0)
        self.assertEqual(len(captured_worker_prompts), 1)
        self.assertIn("## Original User Request (Verbatim)", captured_worker_prompts[0])
        self.assertIn(verbatim_phrase, captured_worker_prompts[0])
        # Caller's contract.md must remain untouched on disk
        self.assertNotIn(verbatim_phrase, contract.read_text(encoding="utf-8"))
        # Reduction Pass also received the verbatim request as requirements
        self.assertEqual(len(captured_red_req_files), 1)
        self.assertIn(verbatim_phrase, captured_red_req_files[0])

        # Final Review via dev_review_cycle receives verbatim request inside review-bundle.md and prompt directive
        captured_review_prompts: list[str] = []
        captured_review_bundles: list[str] = []

        def fake_review_start(**kwargs):
            prompt_text = Path(kwargs["prompt_file"]).read_text(encoding="utf-8")
            captured_review_prompts.append(prompt_text)
            rdir = Path(kwargs["run_dir"])
            bundle_path = rdir.parent / "review-bundle.md"
            captured_review_bundles.append(bundle_path.read_text(encoding="utf-8"))
            res = rdir / "result-1.md"
            res.write_text("### Verdict\nready\n\n### Findings\nnone\n", encoding="utf-8")
            return 0, yaml.safe_dump({
                "chat": str(rdir), "vendor": kwargs["vendor"], "model": kwargs["model"],
                "effort": kwargs["effort"], "session": "s-rev", "turn": 1, "status": "completed",
                "result": str(res), "usage": {"input_tokens": 50, "output_tokens": 10}, "cost_usd": 0.01, "error": None,
            })

        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "claude", "model": "claude-opus-5-5", "status": "selected", "reason": "ok"}),
            patch("run_chat.start", side_effect=fake_review_start),
        ):
            r_code, _, _ = bw.dev_review_cycle(
                run_dir=run_dir, target="local", profile="standard", paired=False
            )
        self.assertEqual(r_code, 0)
        self.assertEqual(len(captured_review_prompts), 1)
        self.assertIn("Original User Request (Verbatim)", captured_review_prompts[0])
        self.assertIn("Original User Request (Verbatim)", captured_review_bundles[0])
        self.assertIn(verbatim_phrase, captured_review_bundles[0])

    def test_agent_dev_fast_profile_auto_upgrades_on_ui_diff_and_incomplete_verify_skips_autofix(self) -> None:
        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-hydrogen", "status": "selected", "reason": "ok"}),
        ):
            b_code, _, b_state = bw.dev_bootstrap(target="local", workspace=str(self.repo), base="dev")
        self.assertEqual(b_code, 0)
        run_dir = str(Path(b_state["bundle_path"]).parent)
        contract = Path(run_dir) / "contract.md"
        contract.write_text("Goal: tweak UI component\n", encoding="utf-8")

        worker_calls = 0

        def fake_dispatch(**kwargs):
            nonlocal worker_calls
            worker_calls += 1
            rep = Path(run_dir) / f"job-{worker_calls}.md"
            (self.repo / "btn.component.html").write_text("<button>ok</button>\n", encoding="utf-8")
            rep.write_text("implemented\n", encoding="utf-8")
            return 0, yaml.safe_dump({"job": f"00{worker_calls}-implementation", "execution_status": "completed", "report_path": str(rep), "model": "gemini-4-hydrogen"})

        with patch.dict(os.environ, env, clear=True), patch("run_dispatch.dispatch", side_effect=fake_dispatch):
            e_code, e_out, e_state = bw.dev_exec_cycle(
                run_dir=run_dir, contract_file=str(contract), profile="fast", base="dev", max_fix_rounds=2
            )
        self.assertEqual(e_code, 0)
        self.assertEqual(e_state["effective_profile"], "standard")
        self.assertIn("Profile auto-upgraded", e_out)

        # Even if caller still passes profile="fast", review_cycle runs standard Final Review!
        reviewed = []

        def fake_review_start(**kwargs):
            reviewed.append(kwargs["model"])
            rdir = Path(kwargs["run_dir"])
            res = rdir / "result-1.md"
            res.write_text("### Verdict\nready\n\n### Findings\nnone\n", encoding="utf-8")
            return 0, yaml.safe_dump({"chat": str(rdir), "vendor": kwargs["vendor"], "model": kwargs["model"], "effort": kwargs["effort"], "session": "s1", "turn": 1, "status": "completed", "result": str(res)})

        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "claude", "model": "claude-opus-5-5", "status": "selected", "reason": "ok"}),
            patch("run_chat.start", side_effect=fake_review_start),
        ):
            r_code, _, _ = bw.dev_review_cycle(run_dir=run_dir, target="local", profile="fast", paired=False)
        self.assertEqual(r_code, 0)
        self.assertEqual(reviewed, ["claude-opus-5-5"])

        # Missing front/node_modules returns incomplete -> exec_cycle does NOT burn autofix worker rounds
        (self.repo / "front").mkdir()
        (self.repo / "front/package.json").write_text('{"name":"front"}\n', encoding="utf-8")
        (self.repo / "front/a.ts").write_text("export const a = 1;\n", encoding="utf-8")
        worker_calls = 0
        with patch.dict(os.environ, env, clear=True), patch("run_dispatch.dispatch", side_effect=fake_dispatch):
            inc_code, inc_out, _ = bw.dev_exec_cycle(
                run_dir=run_dir, contract_file=str(contract), profile="standard", base="dev", max_fix_rounds=2
            )
        self.assertEqual(inc_code, 1)
        self.assertEqual(worker_calls, 1)  # NO wasted autofix retries on skipped checks!
        self.assertIn("incomplete", inc_out)
        self.assertIn("SKIPPED", inc_out)

    def test_project_watch_vendor_agnostic_discovery_unit_deliver_and_blueprint_engine(self) -> None:
        # 1. trigger_folders() and project_messages.files() include gemini in exact precedence order
        with patch.dict(
            os.environ,
            {
                "AGENT_PROJECTS_HOME": str(self.projects_home),
                "CLAUDE_CONFIG_DIR": str(self.root / ".claude"),
                "GEMINI_CONFIG_DIR": str(self.root / ".gemini/config"),
                "CODEX_HOME": str(self.root / ".codex"),
            },
            clear=True,
        ):
            tfolders = project_watch.trigger_folders()
            mfiles = project_messages.files()
        self.assertEqual([p.parents[2].name for p in tfolders[1:]], [".claude", "config", ".codex"])
        self.assertEqual([p.parents[2].name for p in mfiles[:-1]], [".codex", "config", ".claude"])

        # 2. linear_key_file() respects explicit KEY_VARIABLE (never leaks fallback when set)
        with patch.dict(os.environ, {project_watch.KEY_VARIABLE: str(self.root / "explicit-missing")}, clear=True):
            self.assertEqual(project_watch.linear_key_file(), self.root / "explicit-missing")

        # 3. _unit() forwards allowlisted multi-vendor vars and strips secrets & session vars
        with patch.dict(
            os.environ,
            {
                "PATH": "/usr/bin",
                "AGENT_RUNNER_CROSS_VENDOR": "gemini",
                "AGENT_RUNNER_RESERVE_PERCENT": "20",
                "AGENT_RUNNER_VENDOR_ORDER": "gemini,claude",
                "LINEAR_API_KEY": "lin_secret_nope",
                "ANTHROPIC_API_KEY": "sk-ant-nope",
                "ANTIGRAVITY_CSRF_TOKEN": "csrf-nope",
                "CODEX_THREAD_ID": "t-nope",
                "CLAUDECODE": "1",
                "ANTIGRAVITY_AGENT": "1",
            },
            clear=True,
        ):
            unit = project_watch._unit(Path("/usr/local/bin/agent-projects"))
        self.assertIn("AGENT_RUNNER_CROSS_VENDOR=gemini", unit)
        self.assertIn("AGENT_RUNNER_RESERVE_PERCENT=20", unit)
        self.assertIn("AGENT_RUNNER_VENDOR_ORDER=gemini,claude", unit)
        for forbidden in ("LINEAR_API_KEY", "ANTHROPIC_API_KEY", "ANTIGRAVITY_CSRF_TOKEN", "CODEX_THREAD_ID", "CLAUDECODE", "ANTIGRAVITY_AGENT"):
            self.assertNotIn(forbidden, unit)

        # 4. _deliver() for non-Claude (gemini) project chat skips Claude takeover & undelivered leak
        with patch.dict(os.environ, {"AGENT_PROJECTS_HOME": str(self.projects_home)}, clear=True):
            agent_projects.project_create("demo", str(self.repo), "linear", ["linear_project=Demo"], [])
            with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "agy-chat-1"}):
                agent_projects.project_chat("demo", "R project: demo", None)
            state = {"undelivered": {}, "takeover": {}, "messages": [], "unsent": {}}
            with patch("project_watch._takeover") as takeover_mock:
                err = project_watch._deliver(self.projects_home, state, "demo", "hello", live={})
            self.assertIsNone(err)
            takeover_mock.assert_not_called()
            self.assertEqual(state["undelivered"], {})

        # 5. Blueprint skills validate automatically without legacy `engine:` field & _load_run_record() reads state.yaml
        trig_file = self.projects_home / "triggers" / "bp.yaml"
        trig_file.write_text(
            yaml.safe_dump({
                "name": "bp-review",
                "vendors": ["gemini", "claude"],
                "on_any": [{"source": "linear", "event": "status_changed", "to": "In Review", "then": "rev"}],
                "run": {"rev": {"command": "/review-task {ticket} deep", "model": "opus", "effort": "high"}},
            }),
            encoding="utf-8",
        )
        checked = project_watch.trigger_check(str(trig_file))
        self.assertTrue(checked["ok"])

        # Obsolete `engine` field is refused so legacy `engine: chat` triggers cannot linger.
        legacy_file = self.projects_home / "triggers" / "legacy-engine.yaml"
        legacy_file.write_text(
            yaml.safe_dump({
                "name": "legacy-engine",
                "on_any": [{"source": "linear", "event": "status_changed", "to": "In Review", "then": "rev"}],
                "run": {"rev": {"command": "/review-task {ticket}", "model": "opus", "effort": "high", "engine": "chat"}},
            }),
            encoding="utf-8",
        )
        with self.assertRaises(agent_projects.ProjectsError):
            project_watch.trigger_check(str(legacy_file))

        bp_dir = self.root / "bp-run"
        bp_dir.mkdir()
        (bp_dir / "state.yaml").write_text(
            yaml.safe_dump({"kind": "agent-blueprint", "workflow": "review", "vendor": "gemini", "model": "gemini-4-neon", "effort": "high", "status": "completed", "report_path": "/tmp/rep.md", "turns": []}),
            encoding="utf-8",
        )
        loaded = project_watch._load_run_record(bp_dir)
        self.assertEqual(loaded["vendor"], "gemini")
        self.assertEqual(loaded["status"], "completed")

        # 6. open_run() falls back cleanly to attach_run() for non-Claude / blueprint runs
        watch_state = {
            "events": [{
                "id": 7, "project": "demo", "ticket": "UIB-7", "state": "finished",
                "run_dir": str(bp_dir), "run": "rev", "trigger": None, "found": "2026-12-10T00:00:00Z",
            }],
            "board": {}, "links": {}, "undelivered": {}, "takeover": {}, "unsent": {}, "messages": [],
            "limited": {}, "usage": {}, "problems": [], "woken": {}, "ask_places": {},
        }
        (self.projects_home / "watch.yaml").write_text(yaml.safe_dump(watch_state), encoding="utf-8")
        with patch.dict(os.environ, {"AGENT_PROJECTS_HOME": str(self.projects_home)}, clear=True):
            opened = project_watch.open_run(7, "R review: UIB-7")
        self.assertEqual(opened["vendor"], "gemini")
        self.assertEqual(opened["report_path"], "/tmp/rep.md")
        self.assertIn("agent-review attach", opened["resume_command"])

        # 7. attach_run(..., open_antigravity=True) fails closed outside Antigravity IDE or on non-loopback address,
        #    and sends x-antigravity-csrf-token + [{"text": ...}] + title + projectId + model="pro".
        with patch.dict(os.environ, {"AGENT_PROJECTS_HOME": str(self.projects_home)}, clear=True):
            with self.assertRaises(agent_projects.ProjectsError):
                project_watch.attach_run(7, open_antigravity=True)

        with patch.dict(
            os.environ,
            {
                "AGENT_PROJECTS_HOME": str(self.projects_home),
                "ANTIGRAVITY_LS_ADDRESS": "evil.example.com:4242",
                "ANTIGRAVITY_CSRF_TOKEN": "tok-secret",
            },
            clear=True,
        ):
            with self.assertRaises(agent_projects.ProjectsError):
                project_watch.attach_run(7, open_antigravity=True)

        captured_req = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"conversation": {"id": "agy-new-123"}}).encode("utf-8")

        class FakeOpener:
            def open(self, req, timeout=30):
                captured_req["url"] = req.full_url
                captured_req["body"] = json.loads(req.data.decode("utf-8"))
                captured_req["csrf"] = req.get_header("X-antigravity-csrf-token")
                return FakeResp()

        with (
            patch.dict(
                os.environ,
                {
                    "AGENT_PROJECTS_HOME": str(self.projects_home),
                    "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:4242",
                    "ANTIGRAVITY_CSRF_TOKEN": "tok-secret",
                    "ANTIGRAVITY_PROJECT_ID": "proj-99",
                },
                clear=True,
            ),
            patch("urllib.request.build_opener", return_value=FakeOpener()),
        ):
            attached = project_watch.attach_run(7, open_antigravity=True, title="R review: UIB-7")
        self.assertEqual(attached["antigravity_conversation_id"], "agy-new-123")
        self.assertEqual(captured_req["body"]["model"], "pro")
        self.assertEqual(captured_req["body"]["projectId"], "proj-99")
        self.assertEqual(captured_req["body"]["title"], "R review: UIB-7")
        self.assertIsInstance(captured_req["body"]["prompt"], list)
        self.assertIn("text", captured_req["body"]["prompt"][0])
        self.assertEqual(captured_req["csrf"], "tok-secret")

        # 8. attach_run maps workflow="develop" -> "agent-dev attach" (never "agent-develop")
        dev_bp = self.root / "dev-bp"
        dev_bp.mkdir()
        (dev_bp / "state.yaml").write_text(
            yaml.safe_dump({"kind": "agent-blueprint", "workflow": "develop", "vendor": "gemini", "model": "gemini-4-hydrogen", "status": "completed", "turns": []}),
            encoding="utf-8",
        )
        watch_state["events"].append({
            "id": 8, "project": "demo", "ticket": "UIB-8", "state": "finished",
            "run_dir": str(dev_bp), "run": "dev", "trigger": None, "found": "2026-12-10T00:00:00Z",
        })
        (self.projects_home / "watch.yaml").write_text(yaml.safe_dump(watch_state), encoding="utf-8")
        with patch.dict(os.environ, {"AGENT_PROJECTS_HOME": str(self.projects_home)}, clear=True):
            dev_att = project_watch.attach_run(8)
        self.assertTrue(dev_att["resume_command"].startswith("agent-dev attach "))

        # 9. develop-task trigger runs always use Blueprint and require explicit access: full
        bad_dev_trig = self.projects_home / "triggers" / "bad-dev.yaml"
        bad_dev_trig.write_text(
            yaml.safe_dump({
                "name": "bad-dev",
                "on_any": [{"source": "linear", "event": "status_changed", "to": "Todo", "then": "d"}],
                "run": {"d": {"command": "/develop-task {ticket}", "model": "opus", "effort": "high"}},
            }),
            encoding="utf-8",
        )
        with self.assertRaises(agent_projects.ProjectsError):
            project_watch.trigger_check(str(bad_dev_trig))

        # 10. Shipped triggers both pass validation with multi-vendor order.
        shipped_dir = Path(__file__).resolve().parents[2] / "skills" / "project-master" / "triggers"
        for name in ("my-progress.yaml", "my-review.yaml"):
            res = project_watch.trigger_check(str(shipped_dir / name))
            self.assertTrue(res["ok"], name)
            raw_trig = yaml.safe_load((shipped_dir / name).read_text(encoding="utf-8"))
            self.assertEqual(raw_trig.get("vendors"), ["gemini", "claude"], name)

    def test_code_review_regression_guards(self) -> None:
        # 1. _has_actionable_cuts returns False on realistic lean code-simplicity-review output
        lean_report = (
            "Scope:\n- 2 files changed\n\n"
            "Ledger:\n- app.py:1-10 -> R1\n\n"
            "Cut list:\n- none\n"
            "Requirement-changing cuts: none\n\n"
            "Keep:\n- app.py:1-10 required\n\n"
            "Reduction Verdict:\n- **lean**\n"
        )
        self.assertFalse(bw._has_actionable_cuts(lean_report))
        cut_report = "Scope:\n- 1 file\n\nCut list:\n- app.py:20-50 delete unused helper\n\nReduction Verdict:\n- cut\n"
        self.assertTrue(bw._has_actionable_cuts(cut_report))

        # 2. _infer_ticket_id skips UTF-8 / SHA-256 and picks real ticket ID
        self.assertEqual(bw._infer_ticket_id("fix UTF-8 and SHA-256 handling for UIB-55"), "UIB-55")
        self.assertIsNone(bw._infer_ticket_id("fix UTF-8 and SHA-256"))

        # 3. agent-dev run without --headless fails closed (exit 2)
        self.assertEqual(bw.main_dev(["run", "UIB-1"]), 2)

        # 4. run_review fails closed on nonexistent git ref AND on ticket with unfetchable PR
        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-neon", "status": "selected", "reason": "ok"}),
        ):
            with self.assertRaises(bw.BlueprintError):
                bw.run_review(target="refs/heads/does-not-exist", workspace=str(self.repo))

        fake_lin = {
            "available": True,
            "issue": {"identifier": "UIB-77", "title": "t"},
            "documents": [],
            "scope_document": None,
            "siblings": [],
            "pr_urls": ["https://github.com/org/repo/pull/999"],
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-neon", "status": "selected", "reason": "ok"}),
            patch("workflow_context.fetch_linear_context", return_value=fake_lin),
            patch("workflow_context.fetch_github_pr_context", return_value={"available": False}),
            patch("workflow_context.fetch_pr_head_ref", return_value=None),
        ):
            with self.assertRaises(bw.BlueprintError):
                bw.run_review(target="UIB-77", workspace=str(self.repo))

        # 5. _spawn_blueprint invokes _sync_project_repo(Path(repository)) cleanly and passes pair-role & env
        spawned: dict = {}
        real_popen = subprocess.Popen

        class FakeProc:
            pid = 43210

        def fake_popen(cmd, *args, **kwargs):
            if isinstance(cmd, list) and cmd and cmd[0] == "git":
                return real_popen(cmd, *args, **kwargs)
            spawned["cmd"] = cmd
            spawned["env"] = kwargs["env"]
            return FakeProc()

        run_dir = self.root / "bp-spawn"
        ev = {"id": 12, "ticket": "UIB-12", "trigger": "t1", "run": "review_deep", "words": "check auth edge case"}
        run_cfg = {"command": "/review-task {ticket} deep\nfocus on ACL", "model": "neon", "effort": "high"}
        self.addCleanup(project_watch._children.pop, 43210, None)
        with patch("subprocess.Popen", side_effect=fake_popen):
            pid = project_watch._spawn_blueprint("demo", str(self.repo), run_cfg, ev, run_dir, pair_id=12, triggers={})
        project_watch._children.pop(pid, None)
        self.assertEqual(pid, 43210)
        self.assertIn("--pair-role", spawned["cmd"])
        self.assertIn("primary", spawned["cmd"])
        self.assertIn("--depth", spawned["cmd"])
        self.assertIn("deep", spawned["cmd"])
        self.assertIn("--notes-file", spawned["cmd"])
        self.assertEqual(spawned["env"][agent_projects.EVENT_VARIABLE], "12")
        self.assertEqual(spawned["env"][agent_projects.PAIR_VARIABLE], "12")
        notes_body = (run_dir / "notes.md").read_text(encoding="utf-8")
        self.assertIn("focus on ACL", notes_body)
        self.assertIn("check auth edge case", notes_body)

    def test_agent_dev_run_headless_seeds_inner_chat_and_cleans_up_on_exit(self) -> None:
        seen: dict = {}

        def fake_chat_start(**kwargs):
            seen.update(kwargs)
            rdir = Path(kwargs["run_dir"])
            rdir.mkdir(parents=True, exist_ok=True)
            res = rdir / "result-1.md"
            res.write_text("### What changed\ndone\n", encoding="utf-8")
            return 0, yaml.safe_dump({
                "chat": str(rdir), "vendor": kwargs["vendor"], "model": kwargs["model"],
                "effort": kwargs["effort"], "session": "s-dev", "turn": 1, "status": "completed",
                "result": str(res), "usage": {"input_tokens": 50, "output_tokens": 10}, "cost_usd": 0.0, "error": None,
            })

        planner_calls: list[dict] = []

        def fake_dispatch(**kwargs):
            planner_calls.append(kwargs)
            rep = self.root / "blind-plan.md"
            rep.write_text("Closest existing analog in repo:\n- app.py:1\n", encoding="utf-8")
            return 0, yaml.safe_dump({
                "job": "001-plan", "execution_status": "completed",
                "model": "gemini-4-hydrogen", "effort": "high",
                "report_path": str(rep), "usage": {"input_tokens": 30, "output_tokens": 10},
            })

        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-hydrogen", "status": "selected", "reason": "ok"}),
            patch("run_dispatch.dispatch", side_effect=fake_dispatch),
            patch("run_chat.start", side_effect=fake_chat_start),
        ):
            code, out, state = bw.dev_run_headless(target="UIB-42", workspace=str(self.repo), base="dev")
        self.assertEqual(code, 0)
        self.assertEqual(state["status"], "completed")
        self.assertEqual(seen["extra_env"]["AGENT_WORKFLOW_INNER"], "1")
        self.assertIn("UIB-42", out)
        # Auto-triggered blind approach-planner on tracked ticket with no fresh Scope
        self.assertEqual(len(planner_calls), 1)
        self.assertEqual(planner_calls[0]["role"], "approach-planner")
        self.assertIn("blind-goal-bundle.md", Path(planner_calls[0]["prompt_file"]).read_text(encoding="utf-8"))
        self.assertIn("blind-plan.md", Path(seen["prompt_file"]).read_text(encoding="utf-8"))

    def test_select_pr_for_workspace_prefers_matching_origin_repo_and_open_pr(self) -> None:
        # 1. Mixed repos: docs-next#2 listed before uibakery#7761 -> picks uibakery#7761.
        fetched_calls: list[tuple[int | None, str | None]] = []

        def fake_fetch(pr_num, *, repo=None, cwd=None):
            fetched_calls.append((pr_num, repo))
            state = "CLOSED" if pr_num == 7431 else "OPEN"
            return {"available": True, "pr": {"number": pr_num, "state": state, "url": f"https://github.com/{repo}/pull/{pr_num}"}}

        with (
            patch.object(agent_projects, "_infer_github_repo", return_value=("uibakery", "uibakery")),
            patch.object(wctx, "fetch_github_pr_context", side_effect=fake_fetch),
        ):
            pr_num, pr_repo, pr_ctx = bw._select_pr_for_workspace(
                [
                    "https://github.com/uibakery/docs-next/pull/2",
                    "https://github.com/uibakery/uibakery/pull/7761",
                ],
                str(self.repo),
            )
            self.assertEqual((pr_num, pr_repo), (7761, "uibakery/uibakery"))
            self.assertTrue(pr_ctx["available"])
            self.assertEqual(fetched_calls, [(7761, "uibakery/uibakery")])

            # 2. Multiple PRs in same repo: closed #7431 before open #7783 -> prefers open #7783.
            fetched_calls.clear()
            pr_num2, pr_repo2, pr_ctx2 = bw._select_pr_for_workspace(
                [
                    "https://github.com/uibakery/uibakery/pull/7431",
                    "https://github.com/uibakery/uibakery/pull/7783",
                ],
                str(self.repo),
            )
            self.assertEqual((pr_num2, pr_repo2), (7783, "uibakery/uibakery"))
            self.assertEqual(pr_ctx2["pr"]["state"], "OPEN")

            # 3. Only another repo's PR attached -> preserves mismatch so downstream fails closed.
            fetched_calls.clear()
            pr_num3, pr_repo3, _ = bw._select_pr_for_workspace(
                ["https://github.com/uibakery/docs-next/pull/2"],
                str(self.repo),
            )
            self.assertEqual((pr_num3, pr_repo3), (2, "uibakery/docs-next"))

    def test_rewrite_ephemeral_worktree_links_to_github_blob_and_clean_paths(self) -> None:
        wt_name = "uib-6867-p-5108ca"
        sha = "efc3a70b92deadbeef1234567890abcdef123456"
        root = str(self.repo.resolve())
        sample = "\n".join([
            f"- Finding at [foo.ts:12](file://{root}/.claude/worktrees/{wt_name}/front/src/foo.ts#L12-L18)",
            f"- Relative link [.claude/worktrees/{wt_name}/front/src/bar.ts](.claude/worktrees/{wt_name}/front/src/bar.ts#L5)",
            f"- Bare abs `{root}/.claude/worktrees/{wt_name}/back/App.java:9`",
            f"- Bare rel `.claude/worktrees/{wt_name}/back/Other.java`",
        ])

        with patch.object(agent_projects, "_infer_github_repo", return_value=("uibakery", "uibakery")):
            rewritten = bw._rewrite_ephemeral_worktree_links(
                sample,
                workspace_root=root,
                worktree_names=[wt_name],
                commit_sha=sha,
            )
        self.assertNotIn(".claude/worktrees/", rewritten)
        self.assertIn(f"[foo.ts:12](https://github.com/uibakery/uibakery/blob/{sha}/front/src/foo.ts#L12-L18)", rewritten)
        self.assertIn(f"[front/src/bar.ts](https://github.com/uibakery/uibakery/blob/{sha}/front/src/bar.ts#L5)", rewritten)
        self.assertIn("`back/App.java:9`", rewritten)
        self.assertIn("`back/Other.java`", rewritten)

        # Fallback when origin is not GitHub -> points file:// links to repo root instead of deleted ephemeral dir.
        with patch.object(agent_projects, "_infer_github_repo", side_effect=agent_projects.ProjectsError("no origin")):
            fallback = bw._rewrite_ephemeral_worktree_links(
                sample,
                workspace_root=root,
                worktree_names=[wt_name],
                commit_sha=sha,
            )
        self.assertNotIn(".claude/worktrees/", fallback)
        self.assertIn(f"[foo.ts:12](file://{root}/front/src/foo.ts#L12-L18)", fallback)

    def test_agent_review_rewrites_ephemeral_links_in_saved_report(self) -> None:
        captured_wt_name: dict[str, str] = {}

        def fake_chat_start(**kwargs):
            wt_name = kwargs["worktree"]
            captured_wt_name["name"] = wt_name
            rdir = Path(kwargs["run_dir"])
            rdir.mkdir(parents=True, exist_ok=True)
            res = rdir / "result-1.md"
            res.write_text(
                f"### Verdict\nready\n\n### Findings\n- [foo.ts](file://{self.repo.resolve()}/.claude/worktrees/{wt_name}/src/foo.ts#L4)\n",
                encoding="utf-8",
            )
            return 0, yaml.safe_dump({
                "chat": str(rdir), "vendor": kwargs["vendor"], "model": kwargs["model"],
                "effort": kwargs["effort"], "session": "s-rev", "turn": 1, "status": "completed",
                "result": str(res), "usage": {"input_tokens": 20, "output_tokens": 10}, "cost_usd": 0.0, "error": None,
            })

        head_sha = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(agent_projects, "_infer_github_repo", return_value=("uibakery", "uibakery")),
            patch("vendor_routing.select_vendor", return_value={"vendor": "claude", "model": "claude-opus-5-5", "status": "selected", "reason": "ok"}),
            patch("run_chat.start", side_effect=fake_chat_start),
        ):
            code, _out, state = bw.run_review(target="local", workspace=str(self.repo), cross=False)
        self.assertEqual(code, 0)
        self.assertIn("name", captured_wt_name)
        saved = Path(state["report_path"]).read_text(encoding="utf-8")
        self.assertNotIn(".claude/worktrees/", saved)
        self.assertIn(f"https://github.com/uibakery/uibakery/blob/{head_sha}/src/foo.ts#L4", saved)

    def test_blind_goal_bundle_isolates_scope_and_pr_and_deduplicates_discovery_scope(self) -> None:
        fake_linear = {
            "available": True,
            "issue": {
                "identifier": "UIB-555",
                "title": "Add rate limit",
                "url": "https://linear.app/uibakery/issue/UIB-555",
                "description": "Prevent spam signups.",
                "state": {"name": "In Progress"},
                "assignee": {"name": "Ivan"},
                "project": {"name": "Auth"},
                "labels": {"nodes": []},
                "comments": {"nodes": [
                    {"createdAt": "2026-12-11", "user": {"name": "Ivan"}, "body": "Keep UX simple."},
                    {"createdAt": "2026-12-11", "user": {"name": "Bot"}, "body": "$develop-please: PR #999 Ready"},
                ]},
            },
            "pr_urls": ["https://github.com/uibakery/uibakery/pull/999"],
            "documents": [
                {"id": "doc-scope-1", "title": "Scope", "content": "SECRET_OLD_TECHNICAL_APPROACH_DO_NOT_LEAK"},
                {"id": "doc-other-2", "title": "Notes", "content": "Customer complaint details"},
            ],
            "scope_document": {"id": "doc-scope-1", "title": "Scope", "content": "SECRET_OLD_TECHNICAL_APPROACH_DO_NOT_LEAK"},
            "siblings": [],
        }
        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(wctx, "fetch_linear_context", return_value=fake_linear),
            patch.object(bw, "_select_pr_for_workspace", return_value=(999, "uibakery/uibakery", {"available": False})),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-hydrogen", "status": "selected", "reason": "ok"}),
        ):
            b_code, _, b_state = bw.dev_bootstrap(target="UIB-555", workspace=str(self.repo), base="dev", no_plan=True)
        self.assertEqual(b_code, 0)
        discovery_text = Path(b_state["bundle_path"]).read_text(encoding="utf-8")
        blind_text = Path(b_state["blind_bundle_path"]).read_text(encoding="utf-8")
        # Discovery bundle includes Scope ONCE (not duplicated!)
        self.assertEqual(discovery_text.count("SECRET_OLD_TECHNICAL_APPROACH_DO_NOT_LEAK"), 1)
        self.assertIn("Customer complaint details", discovery_text)
        # Blind goal bundle excludes Scope, PR URLs, and automated $develop-please: comments!
        self.assertNotIn("SECRET_OLD_TECHNICAL_APPROACH_DO_NOT_LEAK", blind_text)
        self.assertNotIn("pull/999", blind_text)
        self.assertNotIn("$develop-please:", blind_text)
        self.assertIn("Prevent spam signups.", blind_text)
        self.assertIn("Keep UX simple.", blind_text)

    def test_run_review_bloat_triggers_parallel_blind_sanity_rewrites_verdict_and_parses_bracket_findings(self) -> None:
        # Make a >400-line commit on a feature branch so bloat_warning fires
        self.git("checkout", "-q", "-b", "feat/big-pr")
        (self.repo / "big.py").write_text("".join(f"x{i} = {i}\n" for i in range(450)), encoding="utf-8")
        self.git("add", "big.py")
        self.git("commit", "-q", "-m", "feat: huge change")

        def fake_chat_start(**kwargs):
            wt_name = kwargs["worktree"]
            rdir = Path(kwargs["run_dir"])
            rdir.mkdir(parents=True, exist_ok=True)
            res = rdir / "result-1.md"
            res.write_text(
                f"### Verdict\nready after fixes — see [big.py](file://{self.repo.resolve()}/.claude/worktrees/{wt_name}/big.py#L10)\n\n"
                "### Findings\n#### [P2] Unbounded buffer\n- detail\n",
                encoding="utf-8",
            )
            return 0, yaml.safe_dump({
                "chat": str(rdir), "vendor": kwargs["vendor"], "model": kwargs["model"],
                "effort": kwargs["effort"], "session": "s-rev", "turn": 1, "status": "completed",
                "result": str(res), "usage": {"input_tokens": 50, "output_tokens": 20}, "cost_usd": 0.0, "error": None,
            })

        sanity_calls: list[dict] = []

        def fake_dispatch(**kwargs):
            sanity_calls.append(kwargs)
            rep = self.root / "sanity.md"
            rep.write_text("Closest existing analog in repo:\n- app.py:1\nMinimal alternative:\n- 20 lines instead of 450.\n", encoding="utf-8")
            return 0, yaml.safe_dump({
                "job": "001-sanity", "execution_status": "completed",
                "model": "gemini-4-hydrogen", "effort": "high",
                "report_path": str(rep), "usage": {"input_tokens": 40, "output_tokens": 15},
            })

        head_sha = self.git("rev-parse", "HEAD").stdout.strip()
        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(agent_projects, "_infer_github_repo", return_value=("uibakery", "uibakery")),
            patch.object(wctx, "fetch_pr_head_ref", return_value=head_sha),
            patch.object(wctx, "fetch_github_pr_context", return_value={"available": True, "pr": {"number": 777, "state": "OPEN", "headRefOid": head_sha, "additions": 450, "deletions": 0, "changedFiles": 1}}),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-hydrogen", "status": "selected", "reason": "ok"}),
            patch("run_chat.start", side_effect=fake_chat_start),
            patch("run_dispatch.dispatch", side_effect=fake_dispatch),
        ):
            code, out, state = bw.run_review(target="777", workspace=str(self.repo), cross=False)
        self.assertEqual(code, 0)
        # 1. Bracket finding `[P2]` parsed!
        self.assertEqual(len(state["reviews"][0]["findings"]), 1)
        self.assertIn("[P2]", state["reviews"][0]["findings"][0])
        # 2. Ephemeral worktree link rewritten INSIDE state verdict too!
        self.assertNotIn(".claude/worktrees/", state["reviews"][0]["verdict"])
        self.assertIn(f"https://github.com/uibakery/uibakery/blob/{head_sha}/big.py#L10", state["reviews"][0]["verdict"])
        # 3. Parallel blind Architecture & Scope Sanity ran isolated in blind/ dir & base_sha copy!
        self.assertEqual(len(sanity_calls), 1)
        self.assertEqual(sanity_calls[0]["role"], "approach-planner")
        self.assertTrue(sanity_calls[0]["read_dirs"][0].endswith("/blind"))
        self.assertTrue(sanity_calls[0]["ephemeral_copy"])
        self.assertIn("blind-goal-bundle.md", Path(sanity_calls[0]["prompt_file"]).read_text(encoding="utf-8"))
        saved = Path(state["report_path"]).read_text(encoding="utf-8")
        self.assertIn("### Architecture & Scope Sanity (Blind Goal-First Baseline)", saved)
        self.assertIn("20 lines instead of 450", saved)
        self.assertIn("Architecture & Scope Sanity", out)

    def test_brainstorm_duplicate_guard_and_force_and_host_model_warning(self) -> None:
        def fake_synth(**kwargs):
            rdir = Path(kwargs["run_dir"])
            res = rdir / "result-1.md"
            res.write_text("### Verdict\nready to develop\n", encoding="utf-8")
            return 0, yaml.safe_dump({"status": "completed", "result": str(res), "session": "s-bs"})

        warn_payload = {
            "fit": "too_high",
            "message": "Совет по модели: этот чат на `T4 (gemini-4-neon-xhigh)`, достаточно `T2`.",
        }
        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-neon", "status": "selected", "reason": "ok"}),
            patch("vendor_routing.check_main_model_for_skill", return_value=warn_payload),
            patch("run_chat.start", side_effect=fake_synth),
        ):
            c1, _, s1 = bw.run_brainstorm(target="UIB-888", workspace=str(self.repo), depth="bounded", headless=True)
            self.assertEqual(c1, 0)
            self.assertEqual(s1["status"], "completed")

            # Second run at same Base-SHA within 12h returns duplicate_skipped + model warning!
            c2, out2, s2 = bw.run_brainstorm(target="UIB-888", workspace=str(self.repo), depth="bounded", headless=False)
            self.assertEqual(c2, 0)
            self.assertEqual(s2["status"], "duplicate_skipped")
            self.assertIn("Совет по модели:", out2)

            # With force=True, bypasses duplicate guard!
            c3, out3, s3 = bw.run_brainstorm(target="UIB-888", workspace=str(self.repo), depth="bounded", headless=False, force=True)
            self.assertEqual(c3, 0)
            self.assertEqual(s3["status"], "ready_for_synthesis")
            self.assertIn("Совет по модели:", out3)

            # Interactive run (ready_for_synthesis) whose scope file was written on disk ALSO triggers duplicate guard!
            c4, _, s4 = bw.run_brainstorm(target="UIB-889", workspace=str(self.repo), depth="bounded", headless=False)
            self.assertEqual(c4, 0)
            self.assertEqual(s4["status"], "ready_for_synthesis")
            Path(s4["scope_path"]).write_text("# Scope UIB-889\n", encoding="utf-8")
            c5, _, s5 = bw.run_brainstorm(target="UIB-889", workspace=str(self.repo), depth="bounded", headless=False)
            self.assertEqual(c5, 0)
            self.assertEqual(s5["status"], "duplicate_skipped")

    def test_dev_bootstrap_rework_triggers_blind_planner_plus_cost_check_and_respects_no_plan(self) -> None:
        # Seed a real-format ticket record showing 1 prior develop run (rework round >= 2)
        (self.projects_home / "tickets" / "UIB-700.md").write_text(
            "---\nticket: UIB-700\n---\n\n# UIB-700\n\n## History\n\n"
            "- 2026-12-10T00:03:04Z taken for develop by \"W develop: UIB-700\" (gemini)\n",
            encoding="utf-8",
        )
        calls: list[dict] = []

        def fake_dispatch(**kwargs):
            role = kwargs["role"]
            calls.append(kwargs)
            rep = self.root / f"{role}.md"
            rep.write_text(f"# {role}\n", encoding="utf-8")
            return 0, yaml.safe_dump({
                "job": f"00{len(calls)}-{role}", "execution_status": "completed",
                "model": "gemini-4-neon" if role == "approach-planner" else "gemini-4-hydrogen",
                "effort": "high", "report_path": str(rep),
                "usage": {"input_tokens": 25, "output_tokens": 10},
            })

        warn_payload = {"fit": "too_high", "message": "Совет по модели: T4 избыточен."}
        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-hydrogen", "status": "selected", "reason": "ok"}),
            patch("vendor_routing.check_main_model_for_skill", return_value=warn_payload),
            patch("run_dispatch.dispatch", side_effect=fake_dispatch),
        ):
            code, out, state = bw.dev_bootstrap(target="UIB-700", workspace=str(self.repo), base="dev")
            self.assertEqual(code, 0)
            self.assertEqual([c["role"] for c in calls], ["approach-planner", "code-simplicity-review"])
            # cost-check receives attach_reports pointing to planner job so sandbox can read it
            self.assertEqual(calls[1]["attach_reports"], ["001-approach-planner"])
            self.assertTrue(calls[0]["read_dirs"][0].endswith("/blind"))
            self.assertTrue(state["planner_report_path"])
            self.assertTrue(state["cost_check_path"])
            self.assertIn("Совет по модели: T4 избыточен.", out)

            # Round-1 self-take in ticket record does NOT false-trigger rework cost-check!
            (self.projects_home / "tickets" / "UIB-701.md").write_text(
                "---\nticket: UIB-701\ntaken:\n- workflow: develop\n  chat: self-chat-1\n---\n\n# UIB-701\n\n## History\n\n"
                "- 2026-12-11T10:00:00Z taken for develop by \"W develop: UIB-701\" (gemini)\n",
                encoding="utf-8",
            )
            calls.clear()
            with patch.object(agent_projects, "_chat", return_value={"id": "self-chat-1"}):
                code_r1, _, _ = bw.dev_bootstrap(target="UIB-701", workspace=str(self.repo), base="dev")
            self.assertEqual(code_r1, 0)
            self.assertEqual([c["role"] for c in calls], ["approach-planner"])

            # --no-plan skips both cleanly
            calls.clear()
            code2, _, state2 = bw.dev_bootstrap(target="UIB-700", workspace=str(self.repo), base="dev", no_plan=True)
            self.assertEqual(code2, 0)
            self.assertEqual(calls, [])
            self.assertIsNone(state2["planner_report_path"])

    def test_cross_analysis_uses_ephemeral_worktree_and_reduction_pass_prompt_flag(self) -> None:
        p_yes = bw._review_prompt(
            vendor="gemini", target_label="UIB-88", bundle_path="/tmp/b.md",
            depth="standard", for_develop_task=True, pair_role=None,
            decisions_text=None, reduction_pass_ran=True,
        )
        p_no = bw._review_prompt(
            vendor="gemini", target_label="UIB-88", bundle_path="/tmp/b.md",
            depth="standard", for_develop_task=True, pair_role=None,
            decisions_text=None, reduction_pass_ran=False,
        )
        self.assertIn("Reduction Pass ran: yes", p_yes)
        self.assertIn("Reduction Pass ran: no", p_no)

        start_calls: list[dict] = []

        def fake_start(**kwargs):
            start_calls.append(kwargs)
            rdir = Path(kwargs["run_dir"])
            rdir.mkdir(parents=True, exist_ok=True)
            rep = rdir / "result.md"
            wt = kwargs.get("worktree") or ""
            rep.write_text(f"### Verdict\nready\n\nSee .claude/worktrees/{wt}/src/a.ts\n", encoding="utf-8")
            return 0, yaml.safe_dump({
                "status": "completed", "vendor": kwargs["vendor"], "model": kwargs["model"],
                "effort": kwargs["effort"], "result": str(rep),
            })

        def fake_select(tier, preferred="auto", order=None, **kwargs):
            v = preferred if preferred in ("claude", "gemini", "codex") else "claude"
            return {"vendor": v, "model": "claude-sonnet-5-5" if v == "claude" else "gemini-4-hydrogen", "status": "selected", "reason": "ok"}

        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", side_effect=fake_select),
            patch("vendor_routing.select_cross_vendor", return_value={"vendor": "gemini", "model": "gemini-4-hydrogen", "status": "selected", "reason": "ok"}),
            patch("vendor_routing.check_main_model_for_skill", return_value=None),
            patch("run_chat.start", side_effect=fake_start),
        ):
            code, _, state = bw.run_review(
                target="HEAD", workspace=str(self.repo), depth="standard",
                cross=True, vendors=["claude", "gemini"], no_analysis=False, no_sanity_check=True,
            )
            self.assertEqual(code, 0)
            analysis_calls = [c for c in start_calls if str(c.get("name", "")).startswith("cross-analysis:")]
            self.assertEqual(len(analysis_calls), 1)
            self.assertTrue(analysis_calls[0]["ephemeral_worktree"])
            self.assertTrue(analysis_calls[0]["worktree"])
            self.assertTrue(analysis_calls[0]["ref"])

    def test_interactive_brainstorm_preserves_ticket_lease_while_headless_releases(self) -> None:
        released: list[tuple] = []
        env = {"AGENT_PROJECTS_HOME": str(self.projects_home), "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.root / "missing")}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("vendor_routing.select_vendor", return_value={"vendor": "gemini", "model": "gemini-4-hydrogen", "status": "selected", "reason": "ok"}),
            patch("vendor_routing.check_main_model_for_skill", return_value=None),
            patch.object(bw, "_safe_ticket_release", side_effect=lambda *a, **kw: released.append(a)),
        ):
            code, _, state = bw.run_brainstorm(
                target="UIB-712", workspace=str(self.repo), base="dev",
                headless=False, with_planner=False, force=True,
            )
            self.assertEqual(code, 0)
            self.assertEqual(state["status"], "ready_for_synthesis")
            self.assertEqual(released, [])

    def test_build_pr_sections_handles_string_and_dict_validation_receipt_checks(self) -> None:
        pr_ctx = {
            "available": True,
            "pr": {"number": 7790, "title": "fix: test", "state": "OPEN", "baseRefName": "dev", "headRefName": "feat"},
            "validation_receipt": {
                "found": True,
                "head_sha": "0a29f7fbe6ae753bd1a603a036286827efe0b8cc",
                "checks": [
                    "mvn -f back/projects/pom.xml test (PASS)",
                    {"command": "npm run lint", "summary": "0 errors", "recorded_at": "2026-12-13T10:00:00Z"},
                    {"name": "karma", "status": "pass"},
                    "",
                ],
            },
        }
        sections, raw = bw._build_pr_sections(pr_ctx)
        self.assertIn("validation-receipt.json", raw)
        receipt_sec = [body for title, body, _ in sections if title.startswith("Clean-HEAD Validation Receipt")]
        self.assertEqual(len(receipt_sec), 1)
        self.assertIn("- mvn -f back/projects/pom.xml test (PASS)", receipt_sec[0])
        self.assertIn("- `npm run lint` — 0 errors (2026-12-13T10:00:00Z)", receipt_sec[0])
        self.assertIn("- `karma` — pass", receipt_sec[0])


if __name__ == "__main__":
    unittest.main()
