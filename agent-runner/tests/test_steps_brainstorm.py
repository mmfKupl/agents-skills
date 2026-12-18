from __future__ import annotations

import contextlib
import dataclasses
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import project_watch
import scheme
import steps_brainstorm
import steps_common as common
import steps_review
import workflow_context as wctx

SKILLS = Path(__file__).resolve().parents[2] / "skills"
REPORT = "\n".join(f"### {name}\n\nnone\n" for name in steps_brainstorm.REPORT_SECTIONS)
GOOD_CONTRACT = yaml.safe_dump({
    "criteria": ["the latest value wins"], "owned_paths": ["app.py"],
    "verify": [{"name": "unit", "cwd": ".", "argv": ["python", "-m", "unittest"]}],
    "commit_message": "fix: keep the latest value", "branch": "fix/latest", "base": "main",
    "pr": {"title": "fix: keep the latest value", "body_file": "pr-body.md", "draft": False},
    "visible_change": False,
})


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout


class BrainstormRunCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp(prefix="brainstorm-test-"))
        origin, self.repo = self.temp / "origin.git", self.temp / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(self.repo)], check=True, capture_output=True)
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        git(self.repo, "checkout", "-qb", "main")
        (self.repo / "app.py").write_text("VALUE = 'old'\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "push", "-q", "-u", "origin", "main")
        self.base_sha = git(self.repo, "rev-parse", "HEAD").strip()
        self.events: list[str] = []
        self.prompts: dict[str, str] = {}
        self.jobs: dict[str, common.Job] = {}
        self.challenge: dict[str, Any] = {"contract": GOOD_CONTRACT, "pr_body": "Keeps the latest value.",
                                          "guesses": []}
        for patcher in (
            mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(SKILLS)}),
            mock.patch.object(common.projects, "home", return_value=self.temp / "no-home"),
            mock.patch.object(common, "dispatch", side_effect=self.dispatch),
            mock.patch.object(common, "below_reserve", return_value=None),
            mock.patch.object(common, "release_stands"),
            mock.patch.object(steps_review.agent_vendors, "home_vendor", return_value="claude"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def dispatch(self, jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
        self.events.append(f"dispatch:{name}:{job.vendor}")
        self.prompts[name] = prompt
        self.jobs[name] = job
        output = {"approaches": "Keep the latest value where it is saved."} if name == "approaches" else self.challenge
        return {"code": 0, "job": name, "role": job.role, "execution_status": "completed", "output": output}

    def create(self, size: str = "standard", mode: str = "autopilot", target: str | None = "ABC-12") -> Path:
        return scheme.create("brainstorm-task", target=target, workspace=str(self.repo), size=size, vendor="claude",
                             ceiling=None, headless=False, run_dir=str(self.temp / "runs" / f"{size}-{mode}"),
                             project=None, options={"mode": mode, "request_file": None, "notes_file": None})

    def drive(self, folder: Path) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scheme.drive(scheme.open_run(folder))
        return code, out.getvalue()

    def write(self, folder: Path, name: str, text: str) -> None:
        (folder / name).write_text(text, encoding="utf-8")

    def scope(self, folder: Path, fresh: bool = True, base_sha: str | None = None) -> None:
        self.write(folder, "scope.md", "\n".join([
            "# Scope: keep the latest value",
            f"Base-SHA: {base_sha or self.base_sha}",
            "Owning-modules: app.py",
            f"Fresh-plan-checked: {'yes' if fresh else 'no'}",
            "", "## Goal", "An edit is never lost.", "## Requirements", "1. The latest value wins.",
            "## Validation", "- a unit test", "## Technical approach", "Change app.py.", "",
        ]))

    def to_scope(self, size: str = "standard", mode: str = "autopilot", visual: str = "no") -> Path:
        folder = self.create(size, mode)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("## Step goal", printed)
        self.write(folder, "goal.md", "Goal: an edit is never lost.\n")
        self.write(folder, "research.md", f"Today the first value wins.\n\nVisual choice: {visual}\n")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("## Step mockup" if visual == "yes" else "## Step scope", printed)
        return folder

    def to_approve(self, size: str = "standard", mode: str = "autopilot") -> Path:
        folder = self.to_scope(size, mode)
        self.scope(folder, fresh=size != "small")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("## Step approve", printed)
        return folder

    def record(self, folder: Path, name: str) -> dict[str, Any]:
        run = scheme.open_run(folder)
        index = [step.name for step in run.scheme.steps].index(name)
        return scheme.record_of(run, index, run.scheme.steps[index])

    def status(self, folder: Path) -> str:
        return scheme.open_run(folder).data["status"]


class BrainstormFlowTest(BrainstormRunCase):
    def test_standard_files_a_scope_develop_task_takes_as_fresh(self) -> None:
        folder = self.to_approve()
        self.assertEqual(self.events, ["dispatch:approaches:gemini", "dispatch:challenge:gemini"])
        self.assertEqual(self.record(folder, "mockup")["status"], "skipped")
        self.write(folder, "approve.yaml", yaml.safe_dump({"holes": {}, "decisions": [], "questions": []}))
        code, printed = self.drive(folder)
        self.assertIn("## Step report", printed)
        self.write(folder, scheme.REPORT_FILE, REPORT)
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(self.status(folder), "completed")
        filed = wctx.find_local_scope_file(self.repo, "ABC-12")
        self.assertIsNotNone(filed)
        assert filed is not None
        self.assertEqual(scheme.open_run(folder).data["scope_path"], str(filed))
        self.assertTrue(wctx.check_fresh_scope(self.repo, filed.read_text(encoding="utf-8"), "origin/main")["fresh"])
        self.assertTrue(list((self.repo / ".agent-reports").glob("*-abc-12-brainstorm.md")))

    def test_small_skips_the_blind_approaches_and_the_challenge(self) -> None:
        folder = self.to_approve("small")
        self.assertEqual(self.events, [])
        self.assertEqual(self.record(folder, "approaches")["status"], "skipped")
        self.assertEqual(self.record(folder, "challenge")["status"], "skipped")

    def test_approaches_and_challenge_fall_back_to_main_vendor_below_reserve(self) -> None:
        low = {"vendor": "gemini", "left": 5.0, "reserve": 15}
        with mock.patch.object(common, "below_reserve", side_effect=lambda v, m: low if v == "gemini" else None):
            folder = self.to_approve()
        self.assertEqual(self.events, ["dispatch:approaches:claude", "dispatch:challenge:claude"])
        marks = scheme.open_run(folder).data["marks"]
        self.assertTrue(any("approaches ran on Claude" in mark for mark in marks))
        self.assertTrue(any("challenge ran on Claude" in mark for mark in marks))

    def test_the_blind_approaches_see_only_the_request_and_the_goal(self) -> None:
        self.to_scope()
        self.assertIn("an edit is never lost", self.prompts["approaches"])
        self.assertNotIn("the first value wins", self.prompts["approaches"])

    def test_a_visual_choice_opens_the_mockup_step(self) -> None:
        self.to_scope(visual="yes")

    def test_research_must_say_whether_a_visual_choice_is_open(self) -> None:
        folder = self.create()
        self.drive(folder)
        self.write(folder, "goal.md", "Goal: an edit is never lost.\n")
        self.write(folder, "research.md", "Today the first value wins.\n")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("Visual choice", printed)
        self.assertEqual(self.events, [])


class BrainstormScopeTest(BrainstormRunCase):
    def test_the_scope_header_is_checked(self) -> None:
        folder = self.to_scope()
        self.scope(folder, fresh=False, base_sha="0" * 40)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn(f"Base-SHA: {self.base_sha}", printed)
        self.assertIn("Fresh-plan-checked: yes", printed)
        self.assertNotIn("dispatch:challenge:gemini", self.events)

    def test_a_scope_without_requirements_is_refused(self) -> None:
        folder = self.to_scope()
        self.scope(folder)
        text = (folder / "scope.md").read_text(encoding="utf-8").replace("## Requirements", "## Notes")
        self.write(folder, "scope.md", text)
        _, printed = self.drive(folder)
        self.assertIn("no Requirements section", printed)


class BrainstormChallengeTest(BrainstormRunCase):
    def test_the_challenge_runs_off_the_tracker_and_is_not_told_to_read_it(self) -> None:
        self.to_approve()
        self.assertFalse(self.jobs["challenge"].tracker)
        self.assertTrue(self.jobs["approaches"].tracker)
        self.assertNotIn("in the tracker with your own tools", self.prompts["challenge"])
        self.assertNotIn("save its screenshots", self.prompts["challenge"])
        self.assertNotIn("media/<file>", self.prompts["challenge"])
        self.assertIn("visible_change: true", self.prompts["challenge"])

    def test_approaches_off_the_tracker_are_not_told_to_read_the_ticket(self) -> None:
        run = scheme.open_run(self.create())
        steps_brainstorm._state(run)["repo"] = str(self.repo)
        (run.dir / "ticket.md").write_text(f"# The request\n\n## Ticket ABC-12\n\n{wctx.TICKET_READING}\n",
                                           encoding="utf-8")
        step = next(step for step in run.scheme.steps if step.name == "approaches")
        steps_brainstorm.approaches(run, step, dataclasses.replace(run.job(step), tracker=False))
        self.assertIn("## Ticket ABC-12", self.prompts["approaches"])
        self.assertNotIn(wctx.TICKET_READING, self.prompts["approaches"])

    def test_each_guess_is_a_hole_the_approve_step_must_close(self) -> None:
        self.challenge = {"contract": GOOD_CONTRACT, "pr_body": "Keeps the latest value.",
                          "guesses": [{"what": "which test file", "why": "the Scope names no test"},
                                      {"what": "the base branch", "why": "the Scope does not say"}]}
        folder = self.to_approve()
        guesses = yaml.safe_load((folder / steps_brainstorm.GUESSES_FILE).read_text(encoding="utf-8"))["guesses"]
        self.assertEqual([item["id"] for item in guesses], ["G1", "G2"])
        self.assertIn("The Scope", self.prompts["challenge"])
        self.assertNotIn("Keep the latest value where it is saved", self.prompts["challenge"])
        self.write(folder, "approve.yaml", yaml.safe_dump({"holes": {"G1": "Validation names tests/test_app.py"}}))
        _, printed = self.drive(folder)
        self.assertIn("holes has no answer for G2", printed)
        self.write(folder, "approve.yaml", yaml.safe_dump(
            {"holes": {"G1": "Validation names tests/test_app.py", "G2": "the Scope says main"}}))
        _, printed = self.drive(folder)
        self.assertIn("## Step report", printed)

    def test_a_contract_develop_task_would_refuse_is_a_hole_too(self) -> None:
        self.challenge = {"contract": GOOD_CONTRACT.replace("cwd: .", "cwd: ../outside"),
                          "pr_body": "Keeps the latest value.", "guesses": []}
        folder = self.to_approve()
        guesses = yaml.safe_load((folder / steps_brainstorm.GUESSES_FILE).read_text(encoding="utf-8"))["guesses"]
        self.assertEqual(len(guesses), 1)
        self.assertIn("refused", guesses[0]["why"])

    def test_approaches_and_challenge_use_ephemeral_base_copy_when_checkout_is_behind(self) -> None:
        other = self.temp / "other"
        subprocess.run(["git", "clone", "-q", str(self.temp / "origin.git"), str(other)], check=True, capture_output=True)
        git(other, "config", "user.email", "o@example.com")
        git(other, "config", "user.name", "O")
        (other / "new.py").write_text("X = 1\n", encoding="utf-8")
        git(other, "add", "new.py")
        git(other, "commit", "-qm", "ahead")
        git(other, "push", "-q", "origin", "main")
        git(self.repo, "fetch", "-q", "origin", "main")
        self.base_sha = git(self.repo, "rev-parse", "origin/main").strip()
        seen: dict[str, dict[str, Any]] = {}
        original = self.dispatch

        def capture(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            seen[name] = kwargs
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch", side_effect=capture):
            self.to_approve()
        for name in ("approaches", "challenge"):
            self.assertTrue(seen[name].get("ephemeral_copy"), name)
            self.assertEqual(seen[name].get("ref"), self.base_sha, name)


class BrainstormApproveTest(BrainstormRunCase):
    def test_interactive_stops_for_an_unanswered_question(self) -> None:
        folder = self.to_approve(mode="interactive")
        approve = {"holes": {}, "decisions": [], "questions": [{"question": "Keep the old value for a day?"}]}
        self.write(folder, "approve.yaml", yaml.safe_dump(approve))
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertEqual(self.status(folder), "needs_user_input")
        self.assertIn("Keep the old value for a day?", (folder / scheme.REPORT_FILE).read_text(encoding="utf-8"))
        (folder / scheme.REPORT_FILE).unlink()
        approve["questions"][0]["answer"] = "no"
        self.write(folder, "approve.yaml", yaml.safe_dump(approve))
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("## Step report", printed)

    def test_autopilot_decides_and_goes_on(self) -> None:
        folder = self.to_approve()
        approve = {"holes": {}, "decisions": [{"decision": "no grace period", "why": "simplest",
                                               "settled_by": "autopilot default"}],
                   "questions": [{"question": "Keep the old value for a day?"}]}
        self.write(folder, "approve.yaml", yaml.safe_dump(approve))
        _, printed = self.drive(folder)
        self.assertIn("## Step report", printed)


class BrainstormStopReportTest(BrainstormRunCase):
    def test_research_reads_the_criteria_files(self) -> None:
        run = scheme.open_run(self.create())
        self.assertEqual(steps_brainstorm.CHAT_FILES["research"](run)[-len(steps_brainstorm._criteria_files()):],
                         steps_brainstorm._criteria_files())

    def test_a_failed_run_keeps_one_line_in_the_verdict_and_harness_lines_in_suggestions(self) -> None:
        run = scheme.open_run(self.create())
        run.warn(["the approaches job ran on a fallback model", "the setup failed:\nnpm ERR! missing script"])
        with contextlib.redirect_stdout(io.StringIO()):
            scheme.finish(run, "failed", "git fetch failed\nfatal: could not read from remote\nmore output")
        report = (run.dir / scheme.REPORT_FILE).read_text(encoding="utf-8")
        verdict = report.partition("### Verdict")[2].partition("\n### ")[0]
        self.assertIn("ended as failed before its report: git fetch failed.", verdict)
        self.assertNotIn("fatal", verdict)
        suggestions = report.partition("### Suggestions")[2]
        self.assertIn("- The harness: the approaches job ran on a fallback model", suggestions)
        self.assertIn("- The harness: the setup failed:\n  npm ERR! missing script", suggestions)
        self.assertEqual(project_watch._suggestion_count(suggestions.partition("\n### ")[0]), 0)
        self.assertNotIn("### Details", report)

    def test_a_stopped_run_does_not_file_an_unchallenged_scope(self) -> None:
        folder = self.to_scope()
        self.scope(folder)
        run = scheme.open_run(folder)
        scheme.finish(run, "stopped", "stopped by SIGTERM")
        self.assertEqual(self.status(folder), "stopped")
        self.assertIsNone(wctx.find_local_scope_file(self.repo, "ABC-12"))

    def test_needs_user_input_run_does_not_copy_report_to_agent_reports(self) -> None:
        folder = self.to_approve(mode="interactive")
        approve = {"holes": {}, "decisions": [], "questions": [{"question": "Keep the old value?"}]}
        self.write(folder, "approve.yaml", yaml.safe_dump(approve))
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertEqual(list((self.repo / ".agent-reports").glob("*-brainstorm*.md")), [])


class BrainstormLaunchTest(unittest.TestCase):
    def test_project_master_starts_brainstorm_on_the_scheme(self) -> None:
        temp = Path(tempfile.mkdtemp(prefix="brainstorm-launch-"))
        repo = temp / "repo"
        repo.mkdir()
        spawned: dict[str, Any] = {}

        class FakeProc:
            pid = 43212

        def fake_popen(command: list[str], *args: Any, **kwargs: Any) -> FakeProc:
            spawned["command"] = command
            return FakeProc()

        event = {"id": 6, "ticket": "UIB-6", "trigger": "t", "run": "scope"}
        run = {"command": "/brainstorm-task {ticket} --depth architectural interactive", "model": "sonnet",
               "effort": "high"}
        with mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(SKILLS)}), \
                mock.patch.object(project_watch, "_sync_project_repo"), \
                mock.patch("subprocess.Popen", side_effect=fake_popen):
            project_watch._spawn_scheme("demo", str(repo), run, event, temp / "run", pair_id=None)
        project_watch._children.pop(43212, None)
        command = spawned["command"]
        self.assertIn("scheme.main_brainstorm", command[2])
        self.assertEqual(command[3:5], ["start", "UIB-6"])
        self.assertIn("--headless", command)
        self.assertEqual(command[command.index("--size") + 1], "hard")
        self.assertEqual(command[command.index("--mode") + 1], "interactive")
        self.assertNotIn("--depth", command)
        self.assertEqual(project_watch.SCHEME_CLI_NAMES["brainstorm-task"], "agent-brainstorm")


if __name__ == "__main__":
    unittest.main()
