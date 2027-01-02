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
import project_messages
import project_watch
import run_chat
import run_manifest as manifest
import scheme


class WatchVendorTests(unittest.TestCase):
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
        (self.projects_home / "tickets").mkdir(parents=True)
        (self.projects_home / "triggers").mkdir()

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
            check=True, capture_output=True, text=True,
        )

    def test_a_run_takes_its_ceiling_from_the_flags_inside_and_outside_a_chat(self) -> None:
        def run_of(**flags: str) -> dict:
            path = manifest.init_manifest(str(self.repo), **flags)
            self.addCleanup(shutil.rmtree, path.parent)
            return yaml.safe_load(path.read_text(encoding="utf-8"))["run"]

        with patch.dict(os.environ, {}, clear=True):
            run = run_of(maximum_model="sonnet")
            self.assertEqual(run["model_policy"], {"mode": "explicit_ceiling", "maximum_model": "claude-sonnet-5-6"})
            self.assertIsNone(run["main_chat"])
            run = run_of(mode="main_ceiling", main_model="gemini-4-hydrogen")
            self.assertEqual(run["model_policy"], {"mode": "main_ceiling", "maximum_model": "gemini-4-hydrogen"})
            with self.assertRaisesRegex(agent_models.RunnerError, "adaptive"):
                manifest.init_manifest(str(self.repo), mode="adaptive", maximum_model="sonnet")

        claude_dir = self.root / ".claude"
        proj_dir = claude_dir / "projects" / "test"
        proj_dir.mkdir(parents=True)
        session_id = "claude-sess-1"
        (proj_dir / f"{session_id}.jsonl").write_text(
            json.dumps({"type": "user", "uuid": "u1", "message": {"content": "/develop-task E Haiku fix auth"}}) + "\n",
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

    def test_watch_finds_files_of_every_vendor_and_keeps_secrets_out_of_the_unit(self) -> None:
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

        with patch.dict(os.environ, {project_watch.KEY_VARIABLE: str(self.root / "explicit-missing")}, clear=True):
            self.assertEqual(project_watch.linear_key_file(), self.root / "explicit-missing")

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

    def test_a_project_chat_on_antigravity_gets_its_lines(self) -> None:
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

    def test_triggers_of_scheme_skills_validate_and_develop_needs_full_access(self) -> None:
        trig_file = self.projects_home / "triggers" / "rev.yaml"
        trig_file.write_text(yaml.safe_dump({
            "name": "rev",
            "vendors": ["gemini", "claude"],
            "on_any": [{"source": "linear", "event": "status_changed", "to": "In Review", "then": "rev"}],
            "run": {"rev": {"command": "/review-task {ticket} deep", "model": "opus", "effort": "high"}},
        }), encoding="utf-8")
        self.assertTrue(project_watch.trigger_check(str(trig_file))["ok"])

        legacy_file = self.projects_home / "triggers" / "legacy-engine.yaml"
        legacy_file.write_text(yaml.safe_dump({
            "name": "legacy-engine",
            "on_any": [{"source": "linear", "event": "status_changed", "to": "In Review", "then": "rev"}],
            "run": {"rev": {"command": "/review-task {ticket}", "model": "opus", "effort": "high", "engine": "chat"}},
        }), encoding="utf-8")
        with self.assertRaises(agent_projects.ProjectsError):
            project_watch.trigger_check(str(legacy_file))

        bad_dev_trig = self.projects_home / "triggers" / "bad-dev.yaml"
        bad_dev_trig.write_text(yaml.safe_dump({
            "name": "bad-dev",
            "on_any": [{"source": "linear", "event": "status_changed", "to": "Todo", "then": "d"}],
            "run": {"d": {"command": "/develop-task {ticket}", "model": "opus", "effort": "high"}},
        }), encoding="utf-8")
        with self.assertRaises(agent_projects.ProjectsError):
            project_watch.trigger_check(str(bad_dev_trig))

        shipped_dir = Path(__file__).resolve().parents[2] / "skills" / "project-master" / "triggers"
        for name in ("my-progress.yaml", "my-review.yaml"):
            self.assertTrue(project_watch.trigger_check(str(shipped_dir / name))["ok"], name)
            raw_trig = yaml.safe_load((shipped_dir / name).read_text(encoding="utf-8"))
            self.assertEqual(raw_trig.get("vendors"), ["gemini", "claude"], name)

    def test_a_finished_scheme_run_opens_as_attach_context_and_seeds_antigravity_on_loopback_only(self) -> None:
        run_dir = self.root / "scheme-run"
        run_dir.mkdir()
        (run_dir / scheme.RUN_FILE).write_text(yaml.safe_dump({
            "kind": scheme.RUN_KIND, "skill": "review-task", "vendor": "gemini", "model": "gemini-4-neon",
            "effort": "high", "status": "completed", "report_path": "/tmp/rep.md",
        }), encoding="utf-8")
        watch_state = {
            "events": [{
                "id": 7, "project": "demo", "ticket": "UIB-7", "state": "finished",
                "run_dir": str(run_dir), "run": "rev", "trigger": None, "found": "2026-12-10T00:00:00Z",
            }],
            "board": {}, "links": {}, "limited": {}, "usage": {}, "problems": [], "ask_places": {},
        }
        (self.projects_home / "watch.yaml").write_text(yaml.safe_dump(watch_state), encoding="utf-8")
        with patch.dict(os.environ, {"AGENT_PROJECTS_HOME": str(self.projects_home)}, clear=True):
            opened = project_watch.open_run(7, "R review: UIB-7")
        self.assertEqual(opened["vendor"], "gemini")
        self.assertEqual(opened["report_path"], "/tmp/rep.md")
        self.assertEqual(opened["resume_command"], f"agent-review next {run_dir}")

        with patch.dict(os.environ, {"AGENT_PROJECTS_HOME": str(self.projects_home)}, clear=True):
            with self.assertRaises(agent_projects.ProjectsError):
                project_watch.attach_run(7, open_antigravity=True)
        with patch.dict(os.environ, {
            "AGENT_PROJECTS_HOME": str(self.projects_home),
            "ANTIGRAVITY_LS_ADDRESS": "evil.example.com:4242",
            "ANTIGRAVITY_CSRF_TOKEN": "tok-secret",
        }, clear=True):
            with self.assertRaises(agent_projects.ProjectsError):
                project_watch.attach_run(7, open_antigravity=True)

        captured_req: dict = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"conversation": {"id": "agy-new-123"}}).encode("utf-8")

        class FakeOpener:
            def open(self, req, timeout=30):
                captured_req["body"] = json.loads(req.data.decode("utf-8"))
                captured_req["csrf"] = req.get_header("X-antigravity-csrf-token")
                return FakeResp()

        with (
            patch.dict(os.environ, {
                "AGENT_PROJECTS_HOME": str(self.projects_home),
                "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:4242",
                "ANTIGRAVITY_CSRF_TOKEN": "tok-secret",
                "ANTIGRAVITY_PROJECT_ID": "proj-99",
            }, clear=True),
            patch("urllib.request.build_opener", return_value=FakeOpener()),
        ):
            attached = project_watch.attach_run(7, open_antigravity=True, title="R review: UIB-7")
        self.assertEqual(attached["antigravity_conversation_id"], "agy-new-123")
        self.assertEqual(captured_req["body"]["model"], "pro")
        self.assertEqual(captured_req["body"]["projectId"], "proj-99")
        self.assertEqual(captured_req["body"]["title"], "R review: UIB-7")
        self.assertIn("text", captured_req["body"]["prompt"][0])
        self.assertEqual(captured_req["csrf"], "tok-secret")

    def test_a_scheme_launch_passes_the_pair_role_notes_and_event(self) -> None:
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

        run_dir = self.root / "spawn"
        ev = {"id": 12, "ticket": "UIB-12", "trigger": "t1", "run": "review_deep", "words": "check auth edge case"}
        run_cfg = {"command": "/review-task {ticket} hard\nfocus on ACL", "model": "neon", "effort": "high"}
        self.addCleanup(project_watch._children.pop, 43210, None)
        # A trigger's review reads its ticket when it starts; this one names no pull request.
        tracker = patch.object(project_watch, "linear",
                               return_value={"issues": {"nodes": [], "pageInfo": {"hasNextPage": False}}})
        tracker.start()
        self.addCleanup(tracker.stop)
        with patch("subprocess.Popen", side_effect=fake_popen):
            pid = project_watch._spawn_scheme("demo", str(self.repo), run_cfg, ev, run_dir, pair_id=12)
        self.assertEqual(pid, 43210)
        self.assertIn("--pair-role", spawned["cmd"])
        self.assertIn("primary", spawned["cmd"])
        self.assertNotIn("--main-vendor", spawned["cmd"])
        self.assertEqual(spawned["cmd"][spawned["cmd"].index("--size") + 1], "hard")
        self.assertIn("--notes-file", spawned["cmd"])
        self.assertEqual(spawned["env"][agent_projects.EVENT_VARIABLE], "12")
        self.assertEqual(spawned["env"][agent_projects.PAIR_VARIABLE], "12")
        notes_body = (run_dir / "notes.md").read_text(encoding="utf-8")
        self.assertIn("focus on ACL", notes_body)
        self.assertIn("check auth edge case", notes_body)
        with patch("subprocess.Popen", side_effect=fake_popen):
            project_watch._spawn_scheme("demo", str(self.repo), run_cfg, {**ev, "id": 13, "first_vendor": "codex"},
                                        self.root / "second", pair_id=12)
        self.assertEqual(spawned["cmd"][spawned["cmd"].index("--main-vendor") + 1], "codex")


if __name__ == "__main__":
    unittest.main()
