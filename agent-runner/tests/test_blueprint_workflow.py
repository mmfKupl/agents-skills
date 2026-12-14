from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_models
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

    def test_a_run_takes_its_ceiling_from_the_flags_inside_and_outside_a_chat(self) -> None:
        def run_of(**flags: str) -> dict:
            path = manifest.init_manifest(str(self.repo), **flags)
            self.addCleanup(shutil.rmtree, path.parent)
            return yaml.safe_load(path.read_text(encoding="utf-8"))["run"]

        with patch.dict(os.environ, {}, clear=True):
            run = run_of(maximum_model="sonnet")
            self.assertEqual(run["model_policy"], {"mode": "explicit_ceiling", "maximum_model": "claude-sonnet-5-5"})
            self.assertIsNone(run["main_chat"])
            run = run_of(mode="main_ceiling", main_model="gemini-4-hydrogen")
            self.assertEqual(run["model_policy"], {"mode": "main_ceiling", "maximum_model": "gemini-4-hydrogen"})
            with self.assertRaisesRegex(agent_models.RunnerError, "adaptive"):
                manifest.init_manifest(str(self.repo), mode="adaptive", maximum_model="sonnet")

        # Inside a chat the run records the chat; what its messages say sets no ceiling.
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
            run = run_of()
            self.assertEqual(run["model_policy"], {"mode": "adaptive", "maximum_model": None})
            self.assertEqual(run["main_chat"], {"vendor": "claude", "session_id": session_id})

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
                "CLAUDECODE": "1",
                "ANTIGRAVITY_AGENT": "1",
            },
            clear=True,
        ):
            unit = project_watch._unit(Path("/usr/local/bin/agent-projects"))
        self.assertIn("AGENT_RUNNER_CROSS_VENDOR=gemini", unit)
        self.assertIn("AGENT_RUNNER_RESERVE_PERCENT=20", unit)
        self.assertIn("AGENT_RUNNER_VENDOR_ORDER=gemini,claude", unit)
        for forbidden in ("LINEAR_API_KEY", "ANTHROPIC_API_KEY", "ANTIGRAVITY_CSRF_TOKEN", "CLAUDECODE", "ANTIGRAVITY_AGENT"):
            self.assertNotIn(forbidden, unit)

        # 4. A project chat on Antigravity gets its lines the same way as one on Claude Code
        with patch.dict(os.environ, {"AGENT_PROJECTS_HOME": str(self.projects_home)}, clear=True):
            agent_projects.project_create("demo", str(self.repo), "linear", ["linear_project=Demo"], [])
            with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "agy-chat-1"}):
                agent_projects.project_chat("demo", "R project: demo", None)
            gemini = project_watch.agent_vendors.get("gemini")
            with patch.object(gemini, "binary", lambda: "agy"), \
                    patch.object(project_watch.subprocess, "Popen") as started:
                project_watch._tell(self.projects_home, "demo", ["hello"])
            prompt = started.call_args.args[0][2]
            self.assertIn("agy agentapi send-message agy-chat-1 '- hello\nNews for demo:", prompt)
            project_watch._children.clear()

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
            "board": {}, "links": {},
            "limited": {}, "usage": {}, "problems": [], "ask_places": {},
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
        # 2. _infer_ticket_id skips UTF-8 / SHA-256 and picks real ticket ID
        self.assertEqual(bw._infer_ticket_id("fix UTF-8 and SHA-256 handling for UIB-55"), "UIB-55")
        self.assertIsNone(bw._infer_ticket_id("fix UTF-8 and SHA-256"))

        # 4. _spawn_blueprint invokes _sync_project_repo(Path(repository)) cleanly and passes pair-role & env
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
        run_cfg = {"command": "/review-task {ticket} hard\nfocus on ACL", "model": "neon", "effort": "high"}
        self.addCleanup(project_watch._children.pop, 43210, None)
        with patch("subprocess.Popen", side_effect=fake_popen):
            pid = project_watch._spawn_blueprint("demo", str(self.repo), run_cfg, ev, run_dir, pair_id=12, triggers={})
        project_watch._children.pop(pid, None)
        self.assertEqual(pid, 43210)
        self.assertIn("--pair-role", spawned["cmd"])
        self.assertIn("primary", spawned["cmd"])
        self.assertEqual(spawned["cmd"][spawned["cmd"].index("--size") + 1], "hard")
        self.assertIn("--notes-file", spawned["cmd"])
        self.assertEqual(spawned["env"][agent_projects.EVENT_VARIABLE], "12")
        self.assertEqual(spawned["env"][agent_projects.PAIR_VARIABLE], "12")
        notes_body = (run_dir / "notes.md").read_text(encoding="utf-8")
        self.assertIn("focus on ACL", notes_body)
        self.assertIn("check auth edge case", notes_body)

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
