from __future__ import annotations

import contextlib
import dataclasses
import io
import json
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
import steps_common as common
import steps_develop
import steps_review
import workflow_context as wctx

SKILLS = Path(__file__).resolve().parents[2] / "skills"
CHECK_VALUE = "import pathlib, sys; sys.exit(pathlib.Path('value.txt').read_text().strip() != 'good')"
REPORT = "\n".join(f"### {name}\n\nnone\n" for name in steps_develop.REPORT_SECTIONS)


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout


def confirmed(claim_id: str, title: str, check: str = "python check.py") -> dict[str, Any]:
    return {"id": claim_id, "kind": "defect", "title": title, "severity": "P1", "where": "app.py:1",
            "what_happens": "the old value wins", "why_it_matters": "edits are lost", "how_to_check": check,
            "fix_direction": "keep the latest value",
            "result": {"verdict": "confirmed", "evidence": "the check failed", "on_base": False, "check": check}}


class DevelopRunCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp(prefix="develop-test-"))
        origin, self.repo = self.temp / "origin.git", self.temp / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(self.repo)], check=True, capture_output=True)
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        git(self.repo, "checkout", "-qb", "main")
        (self.repo / "app.py").write_text("VALUE = 'old'\n", encoding="utf-8")
        (self.repo / "value.txt").write_text("bad\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "push", "-q", "-u", "origin", "main")
        self.events: list[str] = []
        self.worker_value = "good"
        self.fix_file = "app.py"
        self.review_claims: dict[str, list[dict[str, Any]]] = {}
        self.recheck_verdicts: dict[str, str] = {}
        self.pr: dict[str, Any] | None = None
        self.checks_answers: list[list[dict[str, str]]] = []
        self.launches: dict[str, dict[str, Any]] = {}
        for patcher in (
            mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(SKILLS)}),
            mock.patch.object(common.projects, "home", return_value=self.temp / "no-home"),
            mock.patch.object(common, "dispatch", side_effect=self.dispatch),
            mock.patch.object(common, "dispatch_worker", side_effect=self.worker),
            mock.patch.object(common, "below_reserve", return_value=None),
            mock.patch.object(common, "release_stands"),
            mock.patch.object(steps_review.run_dispatch, "populate_worktree_dependencies"),
            mock.patch.object(steps_review.agent_vendors, "home_vendor", return_value="claude"),
            mock.patch.object(steps_develop, "_manifest", return_value=self.temp / "manifest.yaml"),
            mock.patch.object(steps_develop, "_gh", side_effect=self.gh),
            mock.patch.object(steps_develop, "sleep"),
            mock.patch.object(scheme, "nested", side_effect=self.nested),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def dispatch(self, jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
        self.events.append(f"dispatch:{name}")
        if name == "plan":
            output: dict[str, Any] = {"plan": "Change app.py so that the latest value wins."}
        else:
            claim_id = name.removeprefix("recheck-")
            output = {"verdict": self.recheck_verdicts.get(claim_id, "did_not_hold_up"), "evidence": "rerun"}
        return {"code": 0, "job": name, "role": job.role, "execution_status": "completed", "output": output}

    def worker(self, jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
        self.events.append(f"worker:{name}")
        work = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
        if name == "implement" or "-fix-" in name:
            (work / "value.txt").write_text(self.worker_value + "\n", encoding="utf-8")
        if name == "fix":
            (work / self.fix_file).write_text("VALUE = 'latest'\n", encoding="utf-8")
        if name == "checks-fix":
            (work / "app.py").write_text("VALUE = 'green'\n", encoding="utf-8")
        return {"code": 0, "job": f"job-{name}", "role": job.role, "execution_status": "completed"}

    def nested(self, run: scheme.Run, skill: str, size: str, launch: dict[str, Any]) -> dict[str, Any]:
        self.events.append(f"nested:{launch['folder']}:{size}:{launch['vendor']}")
        self.launches[launch["folder"]] = launch
        folder = run.dir / launch["folder"]
        folder.mkdir(parents=True, exist_ok=True)
        claims = self.review_claims.get(launch["folder"], [])
        (folder / steps_review.FINDINGS_FILE).write_text(yaml.safe_dump({"claims": claims}), encoding="utf-8")
        return {"code": scheme.EXIT_DONE, "child": str(folder), "report": None, "question": None, "error": None}

    def gh(self, work: Path, *args: str) -> subprocess.CompletedProcess[str]:
        self.events.append("gh:" + " ".join(args[:2]))
        answer = ""
        if args[:2] == ("pr", "view"):
            if self.pr is None:
                return subprocess.CompletedProcess(args, 1, "", "no pull requests found")
            answer = json.dumps(self.pr)
        elif args[:2] == ("pr", "create"):
            self.pr = {"number": 7, "url": "https://example.test/pull/7", "isDraft": "--draft" in args, "state": "OPEN"}
            self.events.append("gh:draft" if "--draft" in args else "gh:ready-pr")
        elif args[:2] == ("pr", "ready"):
            assert self.pr is not None
            self.pr["isDraft"] = False
        elif args[:2] == ("pr", "checks"):
            answer = json.dumps(self.checks_answers.pop(0) if self.checks_answers else [{"name": "ci", "bucket": "pass"}])
        return subprocess.CompletedProcess(args, 0, answer, "")

    def create(self, size: str = "standard", target: str | None = None) -> Path:
        return scheme.create("develop-task", target=target, workspace=str(self.repo), size=size, vendor="claude",
                             ceiling=None, headless=False, run_dir=str(self.temp / "runs" / size), project=None,
                             options={"request_file": None, "notes_file": None})

    def contract(self, folder: Path, **changes: Any) -> None:
        (folder / "pr-body.md").write_text("Keeps the latest value.\n", encoding="utf-8")
        data = {
            "criteria": ["the latest value wins"], "owned_paths": ["app.py", "value.txt"],
            "verify": [{"name": "value", "cwd": ".", "argv": [sys.executable, "-c", CHECK_VALUE]}],
            "commit_message": "fix: keep the latest value", "branch": "fix/latest", "base": "main",
            "pr": {"title": "fix: keep the latest value", "body_file": "pr-body.md", "draft": False},
            "visible_change": False, **changes,
        }
        (folder / steps_develop.CONTRACT_FILE).write_text(yaml.safe_dump(data), encoding="utf-8")

    def drive(self, folder: Path) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scheme.drive(scheme.open_run(folder))
        return code, out.getvalue()

    def to_closeout(self, size: str = "standard", target: str | None = None, **changes: Any) -> Path:
        folder = self.create(size, target)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("## Step contract", printed)
        self.contract(folder, **changes)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("## Step closeout", printed)
        return folder

    def record(self, folder: Path, name: str) -> dict[str, Any]:
        run = scheme.open_run(folder)
        index = [step.name for step in run.scheme.steps].index(name)
        return scheme.record_of(run, index, run.scheme.steps[index])

    def status(self, folder: Path) -> str:
        return scheme.open_run(folder).data["status"]

    def push_elsewhere(self, file: str, branch: str = "fix/latest", start: str = "main") -> None:
        other = self.temp / f"other-{file}"
        subprocess.run(["git", "clone", "-q", str(self.temp / "origin.git"), str(other)], check=True, capture_output=True)
        git(other, "config", "user.email", "o@example.com")
        git(other, "config", "user.name", "O")
        has_branch = git(other, "ls-remote", "--heads", "origin", branch).strip()
        git(other, "checkout", "-q", "-B", branch, f"origin/{branch}" if has_branch else start)
        (other / file).write_text("from someone else\n", encoding="utf-8")
        git(other, "add", file)
        git(other, "commit", "-qm", f"someone adds {file}")
        git(other, "push", "-q", "origin", branch)


class DevelopFlowTest(DevelopRunCase):
    def test_standard_reviews_before_the_push_and_finishes_after_the_report(self) -> None:
        folder = self.to_closeout()
        self.assertEqual(self.events[:2], ["dispatch:plan", "worker:implement"])
        self.assertLess(self.events.index("nested:review:standard:gemini"), self.events.index("gh:pr create"))
        self.assertIn("gh:ready-pr", self.events)
        self.assertEqual(self.record(folder, "evidence")["status"], "skipped")
        self.assertEqual(git(self.temp / "origin.git", "log", "-1", "--format=%s", "fix/latest").strip(),
                         "fix: keep the latest value")
        (folder / scheme.REPORT_FILE).write_text(REPORT, encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(self.status(folder), "completed")
        self.assertFalse((folder / steps_develop.WORK_DIR).exists())
        copies = list((self.repo / ".agent-reports").glob("*-develop*.md"))
        self.assertEqual(len(copies), 1)
        self.assertIn(f"report copy: {copies[0]}", printed)

    def test_stopped_run_does_not_copy_report_to_agent_reports(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        self.recheck_verdicts = {"review-F1": "confirmed"}
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertEqual(list((self.repo / ".agent-reports").glob("*-develop*.md")), [])

    def test_the_commit_holds_only_the_owned_paths(self) -> None:
        litter = [sys.executable, "-c",
                  "import os, pathlib; assert os.environ.get('PYTHONDONTWRITEBYTECODE') == '1'; "
                  "pathlib.Path('__pycache__').mkdir(exist_ok=True); "
                  "pathlib.Path('__pycache__/app.pyc').write_bytes(b'x'); "
                  "pathlib.Path('scratch.tmp').write_text('x', encoding='utf-8')"]
        folder = self.to_closeout(verify=[{"name": "value", "cwd": ".", "argv": [sys.executable, "-c", CHECK_VALUE]},
                                          {"name": "litter", "cwd": ".", "argv": litter}])
        files = git(self.temp / "origin.git", "diff", "--name-only", "main", "fix/latest").split()
        self.assertEqual(files, ["value.txt"])
        marks = scheme.open_run(folder).data["marks"]
        self.assertTrue(any("scratch.tmp" in mark for mark in marks))
        self.assertFalse(any("__pycache__" in mark for mark in marks))

    def test_tracked_edits_outside_owned_paths_stop_before_review_and_recheck(self) -> None:
        original = self.worker

        def edit_unowned(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            result = original(jobs_dir, job, name, prompt, **kwargs)
            work = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
            if name == "implement":
                (work / "app.py").write_text("VALUE = 'unowned'\n", encoding="utf-8")
            return result

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, owned_paths=["value.txt"])
        with mock.patch.object(common, "dispatch_worker", side_effect=edit_unowned):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("outside owned_paths", scheme.open_run(folder).data["question"])
        self.assertNotIn("nested:review:small:gemini", self.events)
        self.assertNotIn("gh:pr create", self.events)
        self.contract(folder, owned_paths=["value.txt", "app.py"])
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:app.py"), "VALUE = 'unowned'\n")

    def test_fix_editing_only_unowned_tracked_file_stops_before_recheck(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder = scheme.create("develop-task", target=None, workspace=str(self.repo), size="small", vendor="claude",
                               ceiling=None, headless=False, run_dir=str(self.temp / "runs" / "unowned-fix"),
                               project=None, options={"request_file": None, "notes_file": None})
        self.drive(folder)
        self.contract(folder, owned_paths=["value.txt"])
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("outside owned_paths", scheme.open_run(folder).data["question"])
        self.assertNotIn("dispatch:recheck-review-F1", self.events)
        self.assertNotIn("gh:pr create", self.events)
        # Adding the file to owned_paths (or reverting it) and resuming must not rerun the fix worker.
        self.contract(folder, owned_paths=["value.txt", "app.py"])
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertEqual(self.events.count("worker:fix"), 1)
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:app.py"), "VALUE = 'latest'\n")

    def test_worker_staged_unowned_file_is_caught_before_commit(self) -> None:
        original = self.worker

        def stage_unowned(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            result = original(jobs_dir, job, name, prompt, **kwargs)
            work = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
            if name == "implement":
                (work / "app.py").write_text("VALUE = 'staged-unowned'\n", encoding="utf-8")
                git(work, "add", "app.py")
            return result

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, owned_paths=["value.txt"])
        with mock.patch.object(common, "dispatch_worker", side_effect=stage_unowned):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("outside owned_paths", scheme.open_run(folder).data["question"])
        self.assertNotIn("nested:review:small:gemini", self.events)
        self.assertNotIn("gh:pr create", self.events)

    def test_worker_staged_new_file_and_deletion_outside_owned_paths_stop_without_resetting_them(self) -> None:
        original = self.worker

        def stage_new(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            result = original(jobs_dir, job, name, prompt, **kwargs)
            work = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
            if name == "implement":
                (work / "extra.py").write_text("EXTRA = 1\n", encoding="utf-8")
                git(work, "add", "extra.py")
            return result

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, owned_paths=["value.txt"])
        with mock.patch.object(common, "dispatch_worker", side_effect=stage_new):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        question = scheme.open_run(folder).data["question"]
        self.assertIn("outside owned_paths", question)
        self.assertIn("A  extra.py", question)
        self.assertNotIn("nested:review:small:gemini", self.events)
        self.assertNotIn("gh:pr create", self.events)
        work = folder / steps_develop.WORK_DIR
        status_lines = git(work, "status", "--porcelain").splitlines()
        self.assertIn("A  extra.py", status_lines)
        self.assertIn(" M value.txt", status_lines)
        # Adding the staged new file to owned_paths and resuming commits both files cleanly.
        self.contract(folder, owned_paths=["value.txt", "extra.py"])
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:extra.py"), "EXTRA = 1\n")

        def stage_delete(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            result = original(jobs_dir, job, name, prompt, **kwargs)
            work_dir = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
            if name == "implement":
                git(work_dir, "rm", "-q", "app.py")
            return result

        folder_del = scheme.create("develop-task", target=None, workspace=str(self.repo), size="small", vendor="claude",
                                   ceiling=None, headless=False, run_dir=str(self.temp / "runs" / "staged-del"),
                                   project=None, options={"request_file": None, "notes_file": None})
        self.drive(folder_del)
        self.contract(folder_del, branch="fix/del", owned_paths=["value.txt"])
        with mock.patch.object(common, "dispatch_worker", side_effect=stage_delete):
            code, _ = self.drive(folder_del)
        self.assertEqual(code, scheme.EXIT_STOP)
        question = scheme.open_run(folder_del).data["question"]
        self.assertIn("outside owned_paths", question)
        self.assertIn("D  app.py", question)
        self.assertIn("D  app.py", git(folder_del / steps_develop.WORK_DIR, "status", "--porcelain").splitlines())

    def test_worker_staged_rename_checks_both_old_and_new_paths(self) -> None:
        original = self.worker

        # 1. Owned -> unowned rename is caught and can be resumed once new path is owned.
        def rename_out(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            result = original(jobs_dir, job, name, prompt, **kwargs)
            work = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
            if name == "implement":
                git(work, "mv", "app.py", "renamed_out.py")
            return result

        folder_out = scheme.create("develop-task", target=None, workspace=str(self.repo), size="small", vendor="claude",
                                   ceiling=None, headless=False, run_dir=str(self.temp / "runs" / "rename-out"),
                                   project=None, options={"request_file": None, "notes_file": None})
        self.drive(folder_out)
        self.contract(folder_out, branch="fix/rename-out", owned_paths=["value.txt", "app.py"])
        with mock.patch.object(common, "dispatch_worker", side_effect=rename_out):
            code, _ = self.drive(folder_out)
        self.assertEqual(code, scheme.EXIT_STOP)
        question = scheme.open_run(folder_out).data["question"]
        self.assertIn("outside owned_paths", question)
        self.assertIn("app.py -> renamed_out.py", question)
        self.contract(folder_out, branch="fix/rename-out", owned_paths=["value.txt", "app.py", "renamed_out.py"])
        code, printed = self.drive(folder_out)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/rename-out:renamed_out.py"), "VALUE = 'old'\n")

        # 2. Unowned -> owned rename is also caught (old path is outside owned_paths).
        def rename_in(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            result = original(jobs_dir, job, name, prompt, **kwargs)
            work = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
            if name == "implement":
                git(work, "mv", "app.py", "renamed_in.py")
            return result

        folder_in = scheme.create("develop-task", target=None, workspace=str(self.repo), size="small", vendor="claude",
                                  ceiling=None, headless=False, run_dir=str(self.temp / "runs" / "rename-in"),
                                  project=None, options={"request_file": None, "notes_file": None})
        self.drive(folder_in)
        self.contract(folder_in, branch="fix/rename-in", owned_paths=["value.txt", "renamed_in.py"])
        with mock.patch.object(common, "dispatch_worker", side_effect=rename_in):
            code, _ = self.drive(folder_in)
        self.assertEqual(code, scheme.EXIT_STOP)
        question = scheme.open_run(folder_in).data["question"]
        self.assertIn("outside owned_paths", question)
        self.assertIn("app.py -> renamed_in.py", question)

    def test_pre_staged_user_hunks_and_squash_state_are_preserved_on_unowned_stop(self) -> None:
        git(self.repo, "checkout", "-qb", "fix/latest")
        (self.repo / "app.py").write_text("VALUE = 'staged-hunk'\n", encoding="utf-8")
        git(self.repo, "add", "app.py")
        (self.repo / "app.py").write_text("VALUE = 'worktree-edit'\n", encoding="utf-8")
        (self.repo / "squashed.py").write_text("SQUASH = 1\n", encoding="utf-8")
        git(self.repo, "add", "squashed.py")

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, owned_paths=["value.txt"])
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        question = scheme.open_run(folder).data["question"]
        self.assertIn("outside owned_paths", question)
        self.assertIn("MM app.py", question)
        self.assertIn("A  squashed.py", question)
        # Index outside owned_paths stays intact; only owned_paths was unstaged.
        self.assertEqual(git(self.repo, "show", ":app.py"), "VALUE = 'staged-hunk'\n")
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "VALUE = 'worktree-edit'\n")
        self.assertEqual(git(self.repo, "show", ":squashed.py"), "SQUASH = 1\n")
        status_lines = git(self.repo, "status", "--porcelain").splitlines()
        self.assertIn("MM app.py", status_lines)
        self.assertIn("A  squashed.py", status_lines)
        self.assertIn(" M value.txt", status_lines)

    def test_check_unowned_skips_staged_check_while_merging_but_catches_worktree_edits(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, owned_paths=["value.txt"])
        run = scheme.open_run(folder)
        work = steps_develop._work(run)
        (work / "value.txt").write_text("good\n", encoding="utf-8")
        git(work, "add", "value.txt")
        git(work, "commit", "-qm", "ours")
        self.push_elsewhere("theirs.txt", branch="main")
        self.push_elsewhere("value.txt", branch="main")
        git(work, "fetch", "-q", "origin", "main")
        merge = subprocess.run(["git", "-C", str(work), "merge", "--no-edit", "origin/main"],
                               capture_output=True, text=True, check=False)
        self.assertNotEqual(merge.returncode, 0)
        self.assertTrue(steps_develop._merging(work))
        # Resolve only the owned conflict and leave theirs.txt staged from the merge + an untracked file.
        (work / "value.txt").write_text("good\n", encoding="utf-8")
        git(work, "add", "value.txt")
        (work / "scratch.txt").write_text("untracked\n", encoding="utf-8")
        steps_develop._check_unowned(run, work)
        self.assertTrue(any("?? scratch.txt" in mark for mark in run.data["marks"]))
        # A worktree edit to an unowned file still stops even while merging, without resetting the merge index.
        (work / "theirs.txt").write_text("dirty in worktree\n", encoding="utf-8")
        with self.assertRaises(common.Stop) as caught:
            steps_develop._check_unowned(run, work)
        self.assertIn("outside owned_paths", caught.exception.question)
        self.assertIn("AM theirs.txt", caught.exception.question)
        self.assertEqual(git(work, "show", ":theirs.txt"), "from someone else\n")

    def test_a_local_branch_behind_origin_is_brought_up_first(self) -> None:
        git(self.repo, "branch", "fix/latest", "main")
        self.push_elsewhere("theirs.txt")
        folder = self.to_closeout()
        log = git(self.temp / "origin.git", "log", "--format=%s", "fix/latest").splitlines()
        self.assertEqual(log[:2], ["fix: keep the latest value", "someone adds theirs.txt"])
        self.assertTrue(any("brought up" in line for line in scheme.open_run(folder).data["warnings"]))

    def test_a_branch_that_moves_on_origin_during_the_run_is_rebased_before_the_push(self) -> None:
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "implement":
                git(self.repo, "push", "-q", "origin", "main:fix/latest")
                self.push_elsewhere("theirs.txt")
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            self.to_closeout()
        files = git(self.temp / "origin.git", "diff", "--name-only", "main", "fix/latest").split()
        self.assertEqual(sorted(files), ["theirs.txt", "value.txt"])

    def test_the_report_keeps_every_section(self) -> None:
        folder = self.to_closeout()
        (folder / scheme.REPORT_FILE).write_text("### What changed\n\nthe value\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("the report has no section How to see it", printed)
        for bad_link, name in ((f"[app.py](file://{folder / steps_develop.WORK_DIR / 'app.py'}#L1)", "worktree/"),
                               (f"[app.py](file://{folder / 'review' / 'checkout' / 'app.py'}#L1)", "review/checkout/")):
            (folder / scheme.REPORT_FILE).write_text(
                REPORT.replace("### What changed\n\nnone", f"### What changed\n\n{bad_link}"), encoding="utf-8")
            code, printed = self.drive(folder)
            self.assertEqual(code, scheme.EXIT_DONE)
            self.assertIn(f"report links into {name}", printed)
        good_link = f"[item.py](file://{self.repo / 'src' / 'worktree' / 'item.py'}#L1)"
        (folder / scheme.REPORT_FILE).write_text(
            REPORT.replace("### What changed\n\nnone", f"### What changed\n\n{good_link}"), encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(self.status(folder), "completed")

    def test_a_partial_review_must_be_named_in_the_details(self) -> None:
        folder = self.to_closeout()
        (folder / "review" / scheme.RUN_FILE).write_text(yaml.safe_dump({"partial_review": True}), encoding="utf-8")
        (folder / scheme.REPORT_FILE).write_text(REPORT, encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertIn("the review in review stopped at its context limit", printed)
        (folder / scheme.REPORT_FILE).write_text(
            REPORT.replace("### Details\n\nnone", "### Details\n\npartial review: not read the spec diffs"), encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(self.status(folder), "completed")

    def test_the_closeout_reads_the_sync_checks_and_setup_output(self) -> None:
        folder = self.to_closeout()
        names = [path.name for path in steps_develop.CHAT_FILES["closeout"](scheme.open_run(folder))]
        self.assertIn("sync-verify.md", names)
        self.assertIn("checks-verify.md", names)
        self.assertIn(steps_develop.SETUP_FILE, names)

    def test_a_fresh_scope_skips_the_plan(self) -> None:
        with mock.patch.object(steps_develop.wctx, "find_local_scope_file", return_value=self.repo / "app.py"), \
                mock.patch.object(steps_develop.wctx, "check_fresh_scope", return_value={"fresh": True, "reason": "ok"}):
            self.to_closeout()
        self.assertNotIn("dispatch:plan", self.events)

    def test_hard_reviews_on_both_vendors_and_fixes_their_union(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")],
                              "review-main": [confirmed("F1", "A second save is dropped")]}
        folder = self.to_closeout("hard")
        self.assertIn("nested:review:hard:gemini", self.events)
        self.assertIn("nested:review-main:hard:claude", self.events)
        self.assertEqual(self.launches["review"]["options"]["pair_role"], "secondary")
        self.assertEqual(self.launches["review"]["options"]["main_vendor"], "claude")
        fix = (folder / "fix.md").read_text(encoding="utf-8")
        self.assertIn("review/F1: The old value wins", fix)
        self.assertIn("review-main/F1: A second save is dropped", fix)
        self.assertIn("dispatch:recheck-review-F1", self.events)
        self.assertIn("dispatch:recheck-review-main-F1", self.events)
        self.assertLess(self.events.index("worker:fix"), self.events.index("gh:pr create"))

    def test_second_vendor_steps_fall_back_to_main_below_reserve(self) -> None:
        seen_vendors: dict[str, str] = {}
        original = self.dispatch

        def capture(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            seen_vendors[name] = job.vendor
            return original(jobs_dir, job, name, prompt, **kwargs)

        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        low = {"vendor": "claude", "left": 6.0, "reserve": 15}
        folder = scheme.create("develop-task", target=None, workspace=str(self.repo), size="standard", vendor="gemini",
                               ceiling=None, headless=False, run_dir=str(self.temp / "runs" / "reserve-gemini"),
                               project=None, options={"request_file": None, "notes_file": None})
        with mock.patch.object(common, "dispatch", side_effect=capture), \
                mock.patch.object(common, "below_reserve", side_effect=lambda v, m: low if v == "claude" else None):
            code, _ = self.drive(folder)
            self.assertEqual(code, scheme.EXIT_DONE)
            self.contract(folder)
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(seen_vendors["plan"], "gemini")
        self.assertEqual(seen_vendors["recheck-review-F1"], "gemini")
        self.assertEqual(self.launches["review"]["vendor"], "gemini")
        self.assertEqual(self.launches["recheck-review"]["vendor"], "gemini")
        marks = scheme.open_run(folder).data["marks"]
        for step_name in ("plan", "review", "recheck", "recheck-review"):
            self.assertTrue(any(f"{step_name} ran on Antigravity" in mark for mark in marks), (step_name, marks))

    def test_draft_opens_a_draft_pr_and_promote_reviews_before_making_it_ready(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        prompts: dict[str, str] = {}
        original = self.worker

        def capture_worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            prompts[name] = prompt
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=capture_worker):
            folder = self.to_closeout("draft")
        self.assertIn("Draft PoC mode:", prompts["implement"])
        tests_title = (SKILLS / "review-task" / "criteria" / "tests.md").read_text(encoding="utf-8").splitlines()[0]
        self.assertNotIn(tests_title, prompts["implement"])
        self.assertNotIn("nested:review:small:gemini", self.events)
        self.assertIn("gh:draft", self.events)
        self.assertNotIn("worker:fix", self.events)
        for name in ("review", "fix", "recheck", "checks", "evidence"):
            self.assertEqual(self.record(folder, name)["status"], "skipped", name)
        (folder / scheme.REPORT_FILE).write_text(REPORT, encoding="utf-8")
        self.drive(folder)
        self.assertEqual(self.status(folder), "completed")

        self.events.clear()
        run = scheme.open_run(folder)
        scheme.promote(run, "standard")
        run.save()
        self.assertFalse(yaml.safe_load((folder / steps_develop.CONTRACT_FILE).read_text())["pr"]["draft"])
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertNotIn("worker:implement", self.events)
        self.assertLess(self.events.index("nested:review:standard:gemini"), self.events.index("gh:pr ready"))
        self.assertIn("worker:fix", self.events)
        self.assertIn("gh:pr checks", self.events)
        self.assertIn("## Step closeout", printed)


class DevelopMediaTest(DevelopRunCase):
    def implement_prompt(self, folder: Path) -> str:
        prompts: dict[str, str] = {}
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            prompts[name] = prompt
            self.assertEqual(kwargs["read_dirs"], [str(folder)])
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            self.drive(folder)
        return prompts["implement"]

    def media_run(self) -> Path:
        folder = self.create("small")
        self.drive(folder)
        (folder / "media").mkdir()
        (folder / "media" / "design.png").write_bytes(b"png")
        (folder / "media" / "bug.webm").write_bytes(b"webm")
        self.contract(folder, media=["media/design.png", "media/bug.webm"])
        return folder

    def test_the_worker_gets_the_ticket_media_with_a_video_as_its_frames(self) -> None:
        folder = self.media_run()
        frame = folder / steps_develop.MEDIA_FRAMES_DIR / "2-bug" / "frame-004.5s.png"
        with mock.patch.object(common, "video_frames", return_value=([(frame, 4.5)], "")) as cut:
            prompt = self.implement_prompt(folder)
        cut.assert_called_once_with(folder.resolve() / "media" / "bug.webm", folder / steps_develop.MEDIA_FRAMES_DIR / "2-bug")
        media = prompt.split("## Ticket media", 1)[1]
        self.assertIn(f"- {folder.resolve() / 'media' / 'design.png'}", media)
        self.assertIn(f"  - {frame} (4.5 s)", media)
        self.assertNotIn(f"- {folder.resolve() / 'media' / 'bug.webm'}\n", media)

    def test_without_ffmpeg_the_packet_says_the_video_could_not_be_split(self) -> None:
        folder = self.media_run()
        with mock.patch.object(common.shutil, "which", return_value=None):
            prompt = self.implement_prompt(folder)
        self.assertIn("bug.webm: the video could not be split into frames (ffmpeg is not installed)", prompt)


@unittest.skipUnless(common.shutil.which("ffmpeg"), "ffmpeg is not installed")
class VideoFramesTest(unittest.TestCase):
    def test_a_long_still_video_keeps_its_first_and_last_second_within_the_limit(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            video = Path(temp) / "still.webm"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:duration=60:size=160x120:rate=10",
                            "-c:v", "libvpx", str(video)], check=True)
            frames, reason = common.video_frames(video, Path(temp) / "frames")
            self.assertEqual(reason, "")
            self.assertEqual(len(frames), common.MAX_FRAMES)
            self.assertEqual(frames[0][1], 0.0)
            self.assertGreater(frames[-1][1], 59)
            self.assertEqual(sorted(path.name for path in (Path(temp) / "frames").iterdir()),
                             sorted(path.name for path, _ in frames))


class DevelopVerifyTest(DevelopRunCase):
    def test_failing_checks_go_back_to_the_worker_twice_then_stop(self) -> None:
        original = self.worker
        rounds = [0]

        def changing_bad(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            rounds[0] += 1
            self.worker_value = f"still bad {rounds[0]}"
            return original(jobs_dir, job, name, prompt, **kwargs)

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        with mock.patch.object(common, "dispatch_worker", side_effect=changing_bad):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertEqual(self.status(folder), "needs_user_input")
        self.assertEqual([event for event in self.events if event.startswith("worker:")],
                         ["worker:implement", "worker:verify-fix-1", "worker:verify-fix-2"])
        self.assertIn("still fail after 2 rounds", scheme.open_run(folder).data["question"])
        self.assertNotIn("nested:review:small:gemini", self.events)
        self.assertTrue((folder / scheme.REPORT_FILE).is_file())

    def test_failing_checks_stop_at_once_when_the_worker_makes_no_changes(self) -> None:
        self.worker_value = "still bad"
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertEqual([event for event in self.events if event.startswith("worker:")],
                         ["worker:implement", "worker:verify-fix-1"])
        self.assertIn("worker made no changes", scheme.open_run(folder).data["question"])

    def test_tail_keeps_head_and_tail_when_truncated(self) -> None:
        text = "HEAD_ERR " + ("x" * 10000) + " TAIL_ERR"
        clipped = steps_develop._tail(text, "", limit=300)
        self.assertIn("HEAD_ERR", clipped)
        self.assertIn("TAIL_ERR", clipped)
        self.assertIn("truncated", clipped)

    def test_command_env_detects_playwright_chrome_bin_only_when_unset(self) -> None:
        fake_home = self.temp / "fake-home"
        chrome = fake_home / ".cache" / "ms-playwright" / "chromium-1200" / "chrome-linux64" / "chrome"
        chrome.parent.mkdir(parents=True)
        chrome.write_text("#!/bin/sh\n", encoding="utf-8")
        chrome.chmod(0o755)
        with mock.patch("pathlib.Path.home", return_value=fake_home), \
                mock.patch("shutil.which", return_value=None):
            env = common.command_env({"PATH": "/empty"})
            self.assertEqual(env["CHROME_BIN"], str(chrome))
            self.assertEqual(env["PYTHONDONTWRITEBYTECODE"], "1")
            kept = common.command_env({"PATH": "/empty", "CHROME_BIN": "/custom/chrome"})
            self.assertEqual(kept["CHROME_BIN"], "/custom/chrome")
        with mock.patch("pathlib.Path.home", return_value=fake_home), \
                mock.patch("shutil.which", return_value="/usr/bin/chromium"):
            self.assertNotIn("CHROME_BIN", common.command_env({"PATH": "/usr/bin"}))

    def test_plan_read_dirs_includes_prior_ticket_report_folders(self) -> None:
        proj_home = self.temp / "projects-home"
        (proj_home / "tickets").mkdir(parents=True)
        reports_dir = proj_home / "project-demo" / "reports"
        reports_dir.mkdir(parents=True)
        prior_report = reports_dir / "2026-12-16-UIB-42-review.md"
        prior_report.write_text("prior\n", encoding="utf-8")
        (proj_home / "tickets" / "UIB-42.md").write_text(
            "---\n" + yaml.safe_dump({"ticket": "UIB-42", "projects": ["demo"], "taken": [],
                                      "reports": [{"kind": "review", "path": str(prior_report)}], "links": {}})
            + "---\n\n# UIB-42\n",
            encoding="utf-8",
        )
        seen_read_dirs: list[list[str]] = []
        original = self.dispatch

        def capture(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "plan":
                seen_read_dirs.append(list(kwargs.get("read_dirs") or []))
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common.projects, "home", return_value=proj_home), \
                mock.patch.object(common, "dispatch", side_effect=capture):
            folder = self.create("standard", target="UIB-42")
            self.drive(folder)
        self.assertEqual(len(seen_read_dirs), 1)
        self.assertIn(str(reports_dir.resolve()), seen_read_dirs[0])

    def test_the_worker_resumes_its_own_session(self) -> None:
        self.worker_value = "bad"
        resumed: list[str | None] = []
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            resumed.append(kwargs["resume_job"])
            self.worker_value = "good" if name == "verify-fix-1" else self.worker_value
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            folder = self.create("small")
            self.drive(folder)
            self.contract(folder)
            self.drive(folder)
        self.assertEqual(resumed, [None, "job-implement"])

    def test_command_logs_keep_separate_stdout_and_stderr_tails(self) -> None:
        noisy = [sys.executable, "-c",
                 "import sys; print('TOTAL: 15 SUCCESS'); sys.stderr.write('WARN\\n' * 4000)"]
        folder = self.to_closeout("small", verify=[
            {"name": "value", "cwd": ".", "argv": [sys.executable, "-c", CHECK_VALUE]},
            {"name": "noisy", "cwd": ".", "argv": noisy},
        ])
        verify = (folder / "verify.md").read_text(encoding="utf-8")
        self.assertIn("TOTAL: 15 SUCCESS", verify)
        self.assertIn("stderr:\n", verify)
        self.assertIn("WARN", verify)


class DevelopRecheckTest(DevelopRunCase):
    def test_a_finding_still_there_stops_before_the_push(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        self.recheck_verdicts = {"review-F1": "confirmed"}
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("review/F1 The old value wins: confirmed", scheme.open_run(folder).data["question"])
        self.assertNotIn("gh:pr create", self.events)

    def test_a_production_fix_gets_one_review_of_the_fix_only(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder = self.to_closeout("small")
        self.assertIn("nested:recheck-review:small:gemini", self.events)
        request = (folder / "recheck-request.md").read_text(encoding="utf-8")
        self.assertIn("Review only the fix", request)
        self.assertIn(self.record(folder, "fix")["commit"] or "", git(self.repo, "log", "--all", "--format=%H"))

    def test_a_branch_name_gives_no_ticket_and_the_readers_are_told_to_find_it(self) -> None:
        git(self.repo, "checkout", "-qb", "abc-12-latest-value")
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder = self.to_closeout("small")
        self.assertEqual([self.launches[name]["options"]["ticket"] for name in ("review", "recheck-review")],
                         [None, None])
        self.assertIn(wctx.TICKET_FINDING, (folder / "ticket.md").read_text(encoding="utf-8"))
        worker = (folder / steps_develop.WORKER_REQUEST_FILE).read_text(encoding="utf-8")
        self.assertNotIn("## Ticket", worker)
        self.assertNotIn(wctx.TICKET_READING, worker)

    def test_a_plan_off_the_tracker_is_not_told_to_find_the_ticket(self) -> None:
        run = scheme.open_run(self.create())
        steps_develop._state(run)["repo"] = str(self.repo)
        (run.dir / "ticket.md").write_text(f"# The request\n\n{wctx.TICKET_FINDING}\n", encoding="utf-8")
        step = next(step for step in run.scheme.steps if step.name == "plan")
        prompts: list[str] = []

        def dispatch(*args: Any, **kwargs: Any) -> dict[str, Any]:
            prompts.append(args[3])
            return self.dispatch(*args, **kwargs)

        with mock.patch.object(common, "dispatch", side_effect=dispatch):
            steps_develop.plan(run, step, dataclasses.replace(run.job(step), tracker=False))
            steps_develop.plan(run, step, run.job(step))
        self.assertIn("# The request", prompts[0])
        self.assertNotIn(wctx.TICKET_READING, prompts[0])
        self.assertIn(wctx.TICKET_FINDING, prompts[1])

    def test_a_ticket_target_reaches_the_review_and_the_recheck_but_not_the_worker_as_a_reading_task(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder = self.to_closeout("small", "ABC-12")
        self.assertEqual([self.launches[name]["options"]["ticket"] for name in ("review", "recheck-review")],
                         ["ABC-12", "ABC-12"])
        self.assertEqual(Path(self.launches["review"]["options"]["request_file"]).name, steps_develop.REQUEST_FILE)
        self.assertNotIn("Ticket ABC-12", (folder / steps_develop.REQUEST_FILE).read_text(encoding="utf-8"))
        self.assertIn(f"## Ticket ABC-12\n\n{wctx.TICKET_READING}", (folder / "ticket.md").read_text(encoding="utf-8"))
        worker = (folder / steps_develop.WORKER_REQUEST_FILE).read_text(encoding="utf-8")
        self.assertIn("## Ticket ABC-12", worker)
        self.assertNotIn(wctx.TICKET_READING, worker)

    def test_a_test_only_fix_is_not_reviewed_again(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        self.fix_file = "app_test.py"
        self.to_closeout("small")
        self.assertNotIn("nested:recheck-review:small:gemini", self.events)

    def test_a_large_test_only_fix_gets_a_recheck_review(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        original = self.worker

        def big_test_fix(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "fix":
                work = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
                (work / "app_test.py").write_text("\n".join(f"assert {i} == {i}" for i in range(120)) + "\n",
                                                  encoding="utf-8")
                self.events.append("worker:fix")
                return {"code": 0, "job": "job-fix", "role": job.role, "execution_status": "completed"}
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=big_test_fix):
            folder = self.to_closeout("small", owned_paths=["app.py", "value.txt", "app_test.py"])
        self.assertIn("nested:recheck-review:small:gemini", self.events)
        self.assertIn("test quality", (folder / "recheck-request.md").read_text(encoding="utf-8"))

    def test_recheck_reuses_passing_verdicts_and_forwards_developer_answer(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "First bug"), confirmed("F2", "Second bug")]}
        self.recheck_verdicts = {"review-F1": "did_not_hold_up", "review-F2": "could_not_check"}
        seen: list[tuple[str, str]] = []
        original = self.dispatch

        def capture(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            seen.append((name, prompt))
            (jobs_dir / f"{name}.yaml").parent.mkdir(parents=True, exist_ok=True)
            (jobs_dir / f"{name}.yaml").write_text("code: 0\n", encoding="utf-8")
            base = name.removesuffix("-2").removeprefix("recheck-")
            return {"code": 0, "job": name, "role": job.role, "execution_status": "completed",
                    "output": {"verdict": self.recheck_verdicts.get(base, "did_not_hold_up"), "evidence": "ok"}}

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        with mock.patch.object(common, "dispatch", side_effect=capture):
            code, _ = self.drive(folder)
            self.assertEqual(code, scheme.EXIT_STOP)
            self.assertEqual(sorted(name for name, _ in seen), ["recheck-review-F1", "recheck-review-F2"])
            seen.clear()
            self.recheck_verdicts["review-F2"] = "did_not_hold_up"
            verify_calls = [0]
            real_verify = steps_develop._run_verify

            def count_verify(run: scheme.Run, label: str) -> list[str]:
                if label == "recheck-verify":
                    verify_calls[0] += 1
                return real_verify(run, label)

            with mock.patch.object(steps_develop, "_run_verify", side_effect=count_verify):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = scheme.main("develop-task", ["next", str(folder), "--answer", "F2 is an accepted trade-off"])
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(verify_calls[0], 0)
        self.assertEqual([name for name, _ in seen], ["recheck-review-F2-2"])
        self.assertIn("F2 is an accepted trade-off", seen[0][1])
        self.assertIn("return `did_not_hold_up` citing that answer", seen[0][1])

    def test_cross_kind_same_as_dedups_and_unverified_fix_spec_warns(self) -> None:
        defect = {**confirmed("F1", "The old value wins"), "source": "review"}
        dup_test = {**confirmed("F2", "Missing test for old value"), "kind": "test", "severity": "P2", "same_as": "F1"}
        self.review_claims = {"review": [defect, dup_test]}
        self.fix_file = "extra.spec.ts"
        folder = self.to_closeout(
            "small",
            owned_paths=["app.py", "value.txt", "extra.spec.ts"],
            verify=[
                {"name": "value", "cwd": ".", "argv": [sys.executable, "-c", CHECK_VALUE]},
                {"name": "unit", "cwd": ".", "argv": [sys.executable, "-c", "pass", "existing.spec.ts"]},
            ],
        )
        fix_md = (folder / "fix.md").read_text(encoding="utf-8")
        self.assertIn("### review/F1 (also review/F2):", fix_md)
        self.assertNotIn("### review/F2:", fix_md)
        self.assertTrue(any("extra.spec.ts" in line for line in scheme.open_run(folder).data["warnings"]))

    def test_a_new_finding_in_the_fix_stops(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")],
                              "recheck-review": [confirmed("F1", "The fix drops the first save")]}
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("The fix drops the first save: new in the fix", scheme.open_run(folder).data["question"])

    def test_nothing_confirmed_skips_the_fix_round(self) -> None:
        folder = self.to_closeout("small")
        self.assertNotIn("worker:fix", self.events)
        self.assertEqual(self.record(folder, "recheck")["skipped"], "the review confirmed nothing to fix")

    def test_duplicate_confirmed_defects_share_one_fix_card_and_one_recheck(self) -> None:
        first = {**confirmed("F1", "The old value wins"), "source": "review"}
        second = {**confirmed("F2", "Latest value is dropped"), "source": "watch", "severity": "P2",
                  "where": "other.py:9", "same_as": "F1"}
        self.review_claims = {"review": [first, second]}
        folder = self.to_closeout("small")
        fix = (folder / "fix.md").read_text(encoding="utf-8")
        self.assertIn("### review/F1 (also review/F2): The old value wins (defect)", fix)
        self.assertNotIn("### review/F2:", fix)
        self.assertEqual([event for event in self.events if event.startswith("dispatch:recheck-")],
                         ["dispatch:recheck-review-F1"])

    def test_distinct_confirmed_defects_with_overlapping_where_keep_separate_fix_cards_and_rechecks(self) -> None:
        first = {**confirmed("F1", "Missing signature check", "python check_sig.py"), "source": "review",
                 "where": "app.py:40-65", "what_happens": "signature is ignored", "fix_direction": "verify signature"}
        second = {**confirmed("F2", "Expired token accepted", "python check_exp.py"), "source": "approach",
                  "severity": "P2", "where": "app.py:52", "what_happens": "exp == now passes",
                  "fix_direction": "reject exp <= now"}
        older = {**confirmed("F3", "Older issue on base"), "source": "review", "where": "app.py:10",
                 "result": {"verdict": "confirmed", "evidence": "already on base", "on_base": True, "check": "py"}}
        self.review_claims = {"review": [first, second, older]}
        folder = self.to_closeout("small")
        fix = (folder / "fix.md").read_text(encoding="utf-8")
        self.assertIn("### review/F1: Missing signature check (defect)", fix)
        self.assertIn("### review/F2: Expired token accepted (defect)", fix)
        self.assertIn("exp == now passes", fix)
        self.assertIn("reject exp <= now", fix)
        self.assertNotIn("Older issue on base", fix)
        self.assertEqual(sorted(event for event in self.events if event.startswith("dispatch:recheck-")),
                         ["dispatch:recheck-review-F1", "dispatch:recheck-review-F2"])


class DevelopChecksTest(DevelopRunCase):
    def test_polling_waits_until_the_checks_finish(self) -> None:
        self.checks_answers = [[{"name": "ci", "bucket": "pending"}], [{"name": "ci", "bucket": "pass"}]]
        folder = self.to_closeout("small")
        self.assertEqual(self.record(folder, "checks")["polls"], 2)
        self.assertEqual(steps_develop.sleep.call_count, 1)

    def test_red_checks_get_one_fix_round_then_stop(self) -> None:
        red = [{"name": "ci", "bucket": "fail", "state": "FAILURE"}]
        self.checks_answers = [red, [{"name": "ci", "bucket": "pass"}]]
        self.to_closeout("small")
        self.assertEqual(self.events.count("worker:checks-fix"), 1)

        self.events.clear()
        self.checks_answers = [red, red]
        with mock.patch.object(steps_develop, "RED_BUCKETS", ("fail",)):
            self.temp = self.temp / "again"
            folder = self.create("small")
            self.drive(folder)
            self.contract(folder, branch="fix/again")
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("red again after one fix round", scheme.open_run(folder).data["question"])

    def test_no_checks_at_all_is_marked(self) -> None:
        self.checks_answers = [[], [], []]
        folder = self.to_closeout("small")
        self.assertIn("The pull request reported no checks.", scheme.open_run(folder).data["marks"])

    def test_a_repository_wait_command_hands_each_exit_to_the_chat(self) -> None:
        wait = [sys.executable, "-c", "print('checks: 1 failing (lint)')"]
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, wait=wait)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("a decision", printed)
        self.assertIn(str(folder / "checks" / "wait-1.txt"), printed)
        self.assertNotIn("gh:pr checks", self.events)
        self.assertIn("1 failing (lint)", (folder / "checks" / "wait-1.txt").read_text())

        (folder / "checks" / "decision-1.yaml").write_text("decision: maybe\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertIn("The last attempt was refused", printed)

        (folder / "checks" / "decision-1.yaml").write_text("decision: done\nreason: e2e: flaky, see #12\n",
                                                           encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("not valid YAML", printed)

        (folder / "checks" / "decision-1.yaml").write_text("decision: fix\nreason: lint fails\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(self.events.count("worker:checks-fix"), 1)
        self.assertIn(str(folder / "checks" / "wait-2.txt"), printed)

        (folder / "checks" / "decision-2.yaml").write_text("decision: done\nreason: all green\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("## Step closeout", printed)
        self.assertEqual(self.record(folder, "checks")["wait_exits"], 2)

    def test_resuming_checks_fix_after_unowned_stop_does_not_rerun_worker(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, owned_paths=["value.txt"], wait=[sys.executable, "-c", "print('lint failed')"])
        self.drive(folder)
        (folder / "checks" / "decision-1.yaml").write_text("decision: fix\nreason: lint fails\n", encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("outside owned_paths", scheme.open_run(folder).data["question"])
        work = folder / steps_develop.WORK_DIR
        git(work, "checkout", "--", "app.py")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("wait-2.txt", printed)
        self.assertEqual(self.events.count("worker:checks-fix"), 1)

    def test_wait_limit_counts_only_real_waits_and_resets_on_answer(self) -> None:
        wait = [sys.executable, "-c",
                "import sys; print('STATUS: pending'); sys.stderr.write('W' * 15000)"]
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, wait=wait)
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        wait_text = (folder / "checks" / "wait-1.txt").read_text(encoding="utf-8")
        self.assertIn("STATUS: pending", wait_text)
        self.assertIn("stderr:\n", wait_text)
        for index, choice in enumerate(["fix", "sync", *(["wait"] * steps_develop.MAX_WAIT_EXITS)], 1):
            (folder / "checks" / f"decision-{index}.yaml").write_text(
                f"decision: {choice}\nreason: round {index}\n", encoding="utf-8")
            code, printed = self.drive(folder)
            if index < 2 + steps_develop.MAX_WAIT_EXITS:
                self.assertEqual(code, scheme.EXIT_DONE, (index, choice, printed))
                self.assertIn(f"wait-{index + 1}.txt", printed)
            else:
                self.assertEqual(code, scheme.EXIT_STOP)
                self.assertIn(f"waited {steps_develop.MAX_WAIT_EXITS} times", scheme.open_run(folder).data["question"])
        # Plain next without --answer stays stopped.
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        # Answering resets real_waits and advances monotonically to wait-9.txt.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scheme.main("develop-task", ["next", str(folder), "--answer", "keep waiting"])
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("wait-9.txt", out.getvalue())
        self.assertTrue((folder / "checks" / "wait-9.txt").is_file())
        (folder / "checks" / "decision-9.yaml").write_text("decision: done\nreason: all green\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("## Step closeout", printed)
        self.assertEqual(self.record(folder, "checks")["wait_exits"], 9)

    def sync_run(self) -> Path:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, wait=[sys.executable, "-c", "print('base moved')"])
        self.drive(folder)
        (folder / "checks" / "decision-1.yaml").write_text('{decision: sync, reason: "the base moved"}\n',
                                                           encoding="utf-8")
        return folder

    def test_sync_merges_the_base_runs_the_checks_and_pushes(self) -> None:
        folder = self.sync_run()
        self.push_elsewhere("base.txt", branch="main")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn(str(folder / "checks" / "wait-2.txt"), printed)
        self.assertTrue((folder / "sync-verify.md").is_file())
        files = git(self.temp / "origin.git", "diff", "--name-only", "main", "fix/latest").split()
        self.assertEqual(files, ["value.txt"])
        parents = git(self.temp / "origin.git", "log", "-1", "--format=%P", "fix/latest").split()
        self.assertEqual(len(parents), 2)

    def test_sync_conflicts_go_to_the_worker(self) -> None:
        folder = self.sync_run()
        self.push_elsewhere("value.txt", branch="main")
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "sync-conflicts":
                self.assertIn("- value.txt", prompt)
                (folder / steps_develop.WORK_DIR / "value.txt").write_text("good\n", encoding="utf-8")
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("worker:sync-conflicts", self.events)
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:value.txt"), "good\n")
        self.assertEqual(len(git(self.temp / "origin.git", "log", "-1", "--format=%P", "fix/latest").split()), 2)

    def test_sync_with_markers_left_stops_and_leaves_the_merge(self) -> None:
        folder = self.sync_run()
        self.push_elsewhere("value.txt", branch="main")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("conflict markers are left", scheme.open_run(folder).data["question"])
        work = folder / steps_develop.WORK_DIR
        self.assertTrue(git(work, "rev-parse", "--verify", "--quiet", "MERGE_HEAD").strip())
        self.assertIn("<<<<<<<", (work / "value.txt").read_text(encoding="utf-8"))
        self.push_elsewhere("other.txt")
        head = git(work, "rev-parse", "HEAD")
        steps_develop._catch_up(scheme.open_run(folder), work, "fix/latest")
        self.assertEqual(git(work, "rev-parse", "HEAD"), head)
        self.assertTrue(git(work, "rev-parse", "--verify", "--quiet", "MERGE_HEAD").strip())

    def conflicts_resolved_as(self, folder: Path, values: dict[str, str]) -> Any:
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name in values:
                (folder / steps_develop.WORK_DIR / "value.txt").write_text(values[name], encoding="utf-8")
            return original(jobs_dir, job, name, prompt, **kwargs)

        return mock.patch.object(common, "dispatch_worker", side_effect=worker)

    def refuse_unformatted_commits(self) -> None:
        hook = self.repo / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nif git show :value.txt 2>/dev/null | grep -q unformatted; then\n"
                        "  echo value.txt is not formatted >&2\n  exit 1\nfi\n", encoding="utf-8")
        hook.chmod(0o755)

    def test_a_merge_the_hooks_refuse_gets_one_worker_round(self) -> None:
        folder = self.sync_run()
        self.push_elsewhere("value.txt", branch="main")
        self.refuse_unformatted_commits()
        with self.conflicts_resolved_as(folder, {"sync-conflicts": "unformatted\n", "sync-conflicts-hooks": "good\n"}):
            code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("worker:sync-conflicts-hooks", self.events)
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:value.txt"), "good\n")
        self.assertEqual(len(git(self.temp / "origin.git", "log", "-1", "--format=%P", "fix/latest").split()), 2)

    def test_a_merge_the_hooks_still_refuse_stops_and_stays(self) -> None:
        folder = self.sync_run()
        self.push_elsewhere("value.txt", branch="main")
        self.refuse_unformatted_commits()
        with self.conflicts_resolved_as(folder, {"sync-conflicts": "unformatted\n"}):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("could not be committed after one fix round", scheme.open_run(folder).data["question"])
        work = folder / steps_develop.WORK_DIR
        self.assertTrue(git(work, "rev-parse", "--verify", "--quiet", "MERGE_HEAD").strip())
        self.assertEqual((work / "value.txt").read_text(encoding="utf-8"), "unformatted\n")

    def test_a_worker_that_declines_the_conflict_undoes_the_merge_and_asks(self) -> None:
        folder = self.sync_run()
        self.push_elsewhere("value.txt", branch="main")
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "sync-conflicts":
                self.assertIn("answer `blocked`", prompt)
                self.events.append(f"worker:{name}")
                return {"code": 3, "job": "job-sync-conflicts", "role": job.role, "execution_status": "blocked",
                        "summary": "both sides change the same rule"}
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        question = scheme.open_run(folder).data["question"]
        self.assertIn("was not resolved, so it was undone", question)
        self.assertIn("both sides change the same rule", question)
        work = folder / steps_develop.WORK_DIR
        self.assertNotEqual(subprocess.run(["git", "-C", str(work), "rev-parse", "--verify", "--quiet", "MERGE_HEAD"],
                                           capture_output=True, check=False).returncode, 0)
        self.assertEqual(git(work, "status", "--porcelain", "--untracked-files=no").strip(), "")

    def merge_head(self, work: Path) -> bool:
        return subprocess.run(["git", "-C", str(work), "rev-parse", "--verify", "--quiet", "MERGE_HEAD"],
                              capture_output=True, check=False).returncode == 0

    def test_a_sync_decision_after_a_merge_left_open_finishes_it_without_merging_again(self) -> None:
        folder = self.sync_run()
        self.push_elsewhere("value.txt", branch="main")
        self.refuse_unformatted_commits()
        with self.conflicts_resolved_as(folder, {"sync-conflicts": "unformatted\n"}):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        work = folder / steps_develop.WORK_DIR
        self.assertTrue(self.merge_head(work))
        self.events.clear()
        with self.conflicts_resolved_as(folder, {"sync-conflicts-hooks": "good\n"}):
            steps_develop._sync(scheme.open_run(folder), "the base moved")
        self.assertFalse(self.merge_head(work))
        self.assertNotIn("worker:sync-conflicts", self.events)
        self.assertIn("worker:sync-conflicts-hooks", self.events)
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:value.txt"), "good\n")
        self.assertEqual(len(git(self.temp / "origin.git", "log", "-1", "--format=%P", "fix/latest").split()), 2)

    def test_a_fix_decision_after_a_merge_left_open_checks_the_markers_first(self) -> None:
        folder = self.sync_run()
        self.push_elsewhere("value.txt", branch="main")
        self.drive(folder)
        work = folder / steps_develop.WORK_DIR
        pushed = git(self.temp / "origin.git", "rev-parse", "fix/latest")
        head = git(work, "rev-parse", "HEAD")
        with self.assertRaises(common.Stop) as stopped:
            steps_develop._red_round(scheme.open_run(folder), "- lint: FAILURE")
        self.assertIn("conflict markers are left", stopped.exception.question)
        self.assertNotIn("worker:checks-fix", self.events)
        self.assertTrue(self.merge_head(work))
        self.assertEqual(git(work, "rev-parse", "HEAD"), head)
        self.assertEqual(git(self.temp / "origin.git", "rev-parse", "fix/latest"), pushed)

    def test_a_sync_pushes_a_merge_commit_a_stopped_sync_left_unpushed(self) -> None:
        folder = self.sync_run()
        self.push_elsewhere("base.txt", branch="main")
        work = folder / steps_develop.WORK_DIR
        git(work, "fetch", "-q", "origin", "main")
        git(work, "merge", "-q", "--no-edit", "origin/main")
        steps_develop._sync(scheme.open_run(folder), "the base moved")
        self.assertTrue((folder / "sync-verify.md").is_file())
        self.assertEqual(git(self.temp / "origin.git", "rev-parse", "fix/latest"), git(work, "rev-parse", "HEAD"))

    def conflict_turn_ends_as(self, folder: Path, status: str) -> None:
        self.push_elsewhere("value.txt", branch="main")
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "sync-conflicts":
                (folder / steps_develop.WORK_DIR / "value.txt").write_text("half done\n", encoding="utf-8")
                return {"code": 3, "job": "job-sync-conflicts", "role": job.role, "execution_status": status,
                        "summary": "ran out"}
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("is left open in", scheme.open_run(folder).data["question"])
        work = folder / steps_develop.WORK_DIR
        self.assertTrue(self.merge_head(work))
        self.assertEqual((work / "value.txt").read_text(encoding="utf-8"), "half done\n")

    def test_a_conflict_turn_that_needs_approval_leaves_the_merge(self) -> None:
        self.conflict_turn_ends_as(self.sync_run(), "needs_approval")

    def test_a_conflict_turn_that_fails_leaves_the_merge(self) -> None:
        self.conflict_turn_ends_as(self.sync_run(), "failed")

    def test_a_branch_moved_during_sync_is_caught_up_by_a_merge_not_a_rebase(self) -> None:
        folder = self.sync_run()
        self.push_elsewhere("base.txt", branch="main")
        verify = steps_develop._verify_until_green

        def moved(run: scheme.Run, name: str) -> list[dict[str, Any]]:
            if name == "sync-verify":
                self.push_elsewhere("other.txt")
            return verify(run, name)

        with mock.patch.object(steps_develop, "_verify_until_green", side_effect=moved):
            code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        origin = self.temp / "origin.git"
        self.assertNotIn("someone adds base.txt", git(origin, "log", "--format=%s", "main..fix/latest"))
        self.assertIn("someone adds other.txt", git(origin, "log", "--format=%s", "main..fix/latest"))
        self.assertEqual(len(git(origin, "log", "-1", "--format=%P", "fix/latest").split()), 2)

    def test_a_sync_that_leaves_changes_uncommitted_does_not_push(self) -> None:
        folder = self.sync_run()
        self.push_elsewhere("base.txt", branch="main")
        pushed = git(self.temp / "origin.git", "rev-parse", "fix/latest")
        verify = steps_develop._verify_until_green

        def litter(run: scheme.Run, name: str) -> list[dict[str, Any]]:
            (folder / steps_develop.WORK_DIR / "base.txt").write_text("changed outside owned_paths\n", encoding="utf-8")
            return verify(run, name)

        with mock.patch.object(steps_develop, "_verify_until_green", side_effect=litter):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("not committed, so nothing was pushed", scheme.open_run(folder).data["question"])
        self.assertEqual(git(self.temp / "origin.git", "rev-parse", "fix/latest"), pushed)

    def test_a_sync_that_brings_nothing_does_not_verify_or_push(self) -> None:
        folder = self.sync_run()
        pushed = git(self.temp / "origin.git", "rev-parse", "fix/latest")
        with mock.patch.object(steps_develop, "_push", side_effect=AssertionError("pushed")):
            code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertFalse((folder / "sync-verify.md").exists())
        self.assertEqual(git(self.temp / "origin.git", "rev-parse", "fix/latest"), pushed)


class DevelopSetupAndPullRequestTest(DevelopRunCase):
    def test_setup_runs_once_in_a_new_worktree_and_is_logged(self) -> None:
        setup = [sys.executable, "-c", "import pathlib; p = pathlib.Path('setup.log'); "
                                       "p.write_text(p.read_text() + 'x' if p.exists() else 'x'); print('installed')"]
        folder = self.to_closeout("small", setup=setup)
        self.assertEqual((folder / steps_develop.WORK_DIR / "setup.log").read_text(), "x")
        self.assertIn("installed", (folder / steps_develop.SETUP_FILE).read_text(encoding="utf-8"))

    def test_setup_runs_after_the_dependencies_with_the_worktree_saved(self) -> None:
        seen: list[str] = []
        populate = steps_review.run_dispatch.populate_worktree_dependencies
        populate.side_effect = lambda *args, **kwargs: seen.append("dependencies")

        def setup(work: Path, command: Any) -> tuple[bool, str]:
            state = wctx.load_yaml_mapping(work.parent / scheme.RUN_FILE)["develop"]
            seen.append(f"setup work={state['work'] == str(work)}")
            return True, "installed"

        with mock.patch.object(steps_develop, "_run_command", side_effect=setup):
            self.to_closeout("small", setup=["install"])
        self.assertEqual(seen[:2], ["dependencies", "setup work=True"])

    def test_setup_runs_on_the_next_turn_when_the_catch_up_stopped_first(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, setup=["install"])
        ran: list[str] = []
        with mock.patch.object(steps_develop, "_run_command",
                               side_effect=lambda work, command: ran.append("setup") or (True, "installed")):
            with mock.patch.object(steps_develop, "_catch_up", side_effect=common.Stop("fix/latest moved")):
                with self.assertRaises(common.Stop):
                    steps_develop._work(scheme.open_run(folder))
            self.assertEqual(ran, [])
            steps_develop._work(scheme.open_run(folder))
            steps_develop._work(scheme.open_run(folder))
        self.assertEqual(ran, ["setup"])

    def test_a_failed_setup_is_a_warning(self) -> None:
        folder = self.to_closeout("small", setup=[sys.executable, "-c", "raise SystemExit(3)"])
        self.assertIn("exit 3", (folder / steps_develop.SETUP_FILE).read_text(encoding="utf-8"))
        self.assertTrue(any("setup command failed" in line for line in scheme.open_run(folder).data["warnings"]))

    def test_setup_runs_in_existing_checkout_when_node_modules_or_husky_missing(self) -> None:
        git(self.repo, "checkout", "-qb", "fix/latest")
        (self.repo / "package.json").write_text("{}\n", encoding="utf-8")
        (self.repo / ".husky").mkdir()
        (self.repo / ".husky" / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
        ran: list[str] = []
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, setup=["install"])
        with mock.patch.object(steps_develop, "_run_command",
                               side_effect=lambda work, cmd: ran.append(cmd.name) or (True, "ok")):
            steps_develop._work(scheme.open_run(folder))
            steps_develop._work(scheme.open_run(folder))
        self.assertEqual(ran, ["setup"])

    def test_an_existing_pull_request_keeps_its_body(self) -> None:
        self.pr = {"number": 5, "url": "https://example.test/pull/5", "isDraft": False, "state": "OPEN"}
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        (folder / "pr-body.md").write_text("", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertEqual([event for event in self.events if event.startswith("gh:pr") and event != "gh:pr view"
                          and event != "gh:pr checks"], [])
        self.assertEqual(self.record(folder, "push")["pr"], 5)

    def test_branch_checked_out_in_another_worktree_uses_detached_head_and_leaves_it_alone(self) -> None:
        sibling = self.temp / "other-worktree"
        git(self.repo, "worktree", "add", "-q", "-b", "fix/latest", str(sibling), "main")
        sibling_head = git(sibling, "rev-parse", "HEAD").strip()
        (sibling / "app.py").write_text("VALUE = 'dirty-sibling'\n", encoding="utf-8")
        folder = self.to_closeout("small")
        self.assertEqual(git(sibling, "rev-parse", "--abbrev-ref", "HEAD").strip(), "fix/latest")
        self.assertEqual(git(sibling, "rev-parse", "HEAD").strip(), sibling_head)
        self.assertEqual((sibling / "app.py").read_text(encoding="utf-8"), "VALUE = 'dirty-sibling'\n")
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:value.txt"), "good\n")
        self.assertTrue(any("detached HEAD" in line for line in scheme.open_run(folder).data["warnings"]))
        # Sync and push also work cleanly from the detached worktree.
        self.push_elsewhere("base.txt", branch="main")
        steps_develop._sync(scheme.open_run(folder), "base moved")
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:base.txt"), "from someone else\n")
        self.assertEqual(git(sibling, "rev-parse", "HEAD").strip(), sibling_head)

    def test_wait_command_substitutes_pr_and_branch_and_exports_env_on_detached_worktree(self) -> None:
        sibling = self.temp / "other-wt-wait"
        git(self.repo, "worktree", "add", "-q", "-b", "fix/latest", str(sibling), "main")
        wait = [
            sys.executable, "-c",
            "import os, sys; print('ARGS:', *sys.argv[1:], 'ENV:', os.environ.get('AGENT_DEV_BRANCH'), "
            "os.environ.get('AGENT_DEV_PR'), os.environ.get('AGENT_DEV_HEAD'), os.environ.get('AGENT_DEV_HEAD_SHA'))",
            "--pr", "{pr}", "--branch", "{branch}", "--head", "{head}",
        ]
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, wait=wait)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        head = steps_develop._state(scheme.open_run(folder))["pushed"]
        wait_text = (folder / "checks" / "wait-1.txt").read_text(encoding="utf-8")
        self.assertIn(f"--pr 7 --branch fix/latest --head {head}", wait_text)
        self.assertIn(f"ARGS: --pr 7 --branch fix/latest --head {head} ENV: fix/latest 7 {head} {head}", wait_text)

    def test_push_syncs_behind_base_before_first_push_and_sync_updates_pushed_sha(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, wait=[sys.executable, "-c", "import os; print('HEAD:', os.environ.get('AGENT_DEV_HEAD'))"])
        self.push_elsewhere("base-before-push.txt", branch="main")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertTrue((folder / "sync-verify.md").is_file())
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:base-before-push.txt"), "from someone else\n")
        first_pushed = steps_develop._state(scheme.open_run(folder))["pushed"]
        self.assertIn(f"HEAD: {first_pushed}", (folder / "checks" / "wait-1.txt").read_text(encoding="utf-8"))
        # A subsequent sync updates state["pushed"] so wait-2 sees the new SHA.
        self.push_elsewhere("base-after-push.txt", branch="main")
        (folder / "checks" / "decision-1.yaml").write_text('{decision: sync, reason: "conflict"}\n', encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        second_pushed = steps_develop._state(scheme.open_run(folder))["pushed"]
        self.assertNotEqual(second_pushed, first_pushed)
        self.assertIn(f"HEAD: {second_pushed}", (folder / "checks" / "wait-2.txt").read_text(encoding="utf-8"))

    def test_visible_change_uses_nested_review_and_ui_extensions_not_bare_component_ts(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, owned_paths=["app.py", "value.txt", "worker.component.ts", "view.html", "btn.stories.ts"])
        run = scheme.open_run(folder)
        work = steps_develop._work(run)
        # Bare *.component.ts (e.g. headless Node worker) must NOT flip visible_change to True.
        (work / "worker.component.ts").write_text("export class Worker {}\n", encoding="utf-8")
        git(work, "add", "worker.component.ts")
        git(work, "commit", "-qm", "worker")
        self.assertFalse(steps_develop._visible_change(run))
        # Nested review recording visible_change: true flips it to True.
        (folder / "review").mkdir(exist_ok=True)
        (folder / "review" / scheme.RUN_FILE).write_text(yaml.safe_dump({"visible_change": True}), encoding="utf-8")
        self.assertTrue(steps_develop._visible_change(run))
        (folder / "review" / scheme.RUN_FILE).write_text(yaml.safe_dump({"visible_change": False}), encoding="utf-8")
        self.assertFalse(steps_develop._visible_change(run))
        # Unambiguous UI template/style/story file flips it to True.
        (work / "view.html").write_text("<div>hi</div>\n", encoding="utf-8")
        git(work, "add", "view.html")
        git(work, "commit", "-qm", "template")
        self.assertTrue(steps_develop._visible_change(run))

    def test_existing_pr_reviews_only_this_runs_changes_from_start_head(self) -> None:
        git(self.repo, "branch", "fix/latest", "main")
        self.push_elsewhere("prior.txt")
        prior_head = git(self.temp / "origin.git", "rev-parse", "fix/latest").strip()
        self.pr = {"number": 5, "url": "https://example.test/pull/5", "isDraft": False, "state": "OPEN"}
        folder = self.to_closeout("small")
        options = self.launches["review"]["options"]
        self.assertEqual(options["base"], prior_head)
        request_text = Path(options["request_file"]).read_text(encoding="utf-8")
        self.assertIn(prior_head, request_text)
        self.assertIn("Review only this run's changes", request_text)

    def test_existing_pr_start_head_uses_remote_head_not_unpushed_local_head(self) -> None:
        self.push_elsewhere("prior.txt")
        git(self.repo, "fetch", "-q", "origin", "fix/latest")
        remote_head = git(self.temp / "origin.git", "rev-parse", "fix/latest").strip()
        git(self.repo, "checkout", "-q", "-b", "fix/latest", "origin/fix/latest")
        (self.repo / "local.txt").write_text("unpushed local commit\n", encoding="utf-8")
        git(self.repo, "add", "local.txt")
        git(self.repo, "commit", "-qm", "unpushed local")
        local_head = git(self.repo, "rev-parse", "HEAD").strip()
        self.assertNotEqual(local_head, remote_head)
        self.pr = {"number": 5, "url": "https://example.test/pull/5", "isDraft": False, "state": "OPEN",
                   "headRefOid": remote_head}
        self.to_closeout("small")
        self.assertEqual(self.launches["review"]["options"]["base"], remote_head)

    def test_promoting_pre_install_draft_run_reviews_draft_commit_from_base(self) -> None:
        folder = self.to_closeout("draft")
        (folder / scheme.REPORT_FILE).write_text(REPORT, encoding="utf-8")
        self.drive(folder)
        run = scheme.open_run(folder)
        draft_commit = steps_develop._state(run)["commits"][0]
        # Simulate a draft run created before start_head existed, with a draft PR already at draft_commit.
        steps_develop._state(run).pop("start_head", None)
        run.save()
        assert self.pr is not None
        self.pr["headRefOid"] = draft_commit
        scheme.promote(run, "standard")
        run.save()
        # Simulate verify failing once after promote so verify-fix-1 adds a second commit before review.
        self.contract(folder, verify=[
            {"name": "value", "cwd": ".", "argv": [sys.executable, "-c", CHECK_VALUE]},
            {"name": "app", "cwd": ".", "argv": [
                sys.executable, "-c", "import pathlib, sys; sys.exit('promoted' not in pathlib.Path('app.py').read_text())"]},
        ])
        original = self.worker

        def fix_on_verify(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            result = original(jobs_dir, job, name, prompt, **kwargs)
            if name == "verify-fix-1":
                work = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
                (work / "app.py").write_text("VALUE = 'promoted'\n", encoding="utf-8")
            return result

        self.launches.clear()
        with mock.patch.object(common, "dispatch_worker", side_effect=fix_on_verify):
            code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertEqual(self.launches["review"]["options"]["base"], "main")

    def test_the_review_gets_the_contract_criteria_as_notes_not_decisions(self) -> None:
        self.to_closeout("small")
        options = self.launches["review"]["options"]
        self.assertIsNone(options["decisions_file"])
        notes = Path(options["notes_file"]).read_text(encoding="utf-8")
        self.assertTrue(notes.startswith("### What the change must do, by its author's reading of the request"))
        self.assertIn("- the latest value wins", notes)
        self.assertIn("A claim that the change misses one of these holds.", notes)


class DevelopLaunchTest(unittest.TestCase):
    def test_project_master_starts_develop_on_the_scheme(self) -> None:
        temp = Path(tempfile.mkdtemp(prefix="develop-launch-"))
        repo = temp / "repo"
        repo.mkdir()
        spawned: dict[str, Any] = {}

        class FakeProc:
            pid = 43211

        def fake_popen(command: list[str], *args: Any, **kwargs: Any) -> FakeProc:
            spawned["command"] = command
            return FakeProc()

        event = {"id": 5, "ticket": "UIB-5", "trigger": "t", "run": "dev"}
        run = {"command": "/develop-task {ticket} draft\nkeep it small", "model": "sonnet", "effort": "high"}
        with mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(SKILLS)}), \
                mock.patch.object(project_watch, "_sync_project_repo"), \
                mock.patch("subprocess.Popen", side_effect=fake_popen):
            project_watch._spawn_scheme("demo", str(repo), run, event, temp / "run", pair_id=None)
        project_watch._children.pop(43211, None)
        command = spawned["command"]
        self.assertIn("scheme.main_develop", command[2])
        self.assertEqual(command[3:5], ["start", "UIB-5"])
        self.assertIn("--headless", command)
        self.assertEqual(command[command.index("--size") + 1], "draft")
        self.assertNotIn("--access", command)
        self.assertIn("keep it small", (temp / "run" / "notes.md").read_text(encoding="utf-8"))
        self.assertEqual(project_watch.SCHEME_CLI_NAMES["develop-task"], "agent-dev")


if __name__ == "__main__":
    unittest.main()
