from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import develop_final
import develop_fix
import develop_work
import project_watch
import replacing
import evidence
import scheme
import stand_place
import steps_common as common
import steps_develop
import steps_review
import task_context
import temp_folder
import vendor_routing
import verification
import workflow_context as wctx

SKILLS = Path(__file__).resolve().parents[2] / "skills"
CHECK_VALUE = "import pathlib, sys; sys.exit(pathlib.Path('value.txt').read_text().strip() != 'good')"
REPORT = "\n".join(f"### {name}\n\n{'- **Verdict:** nothing open' if name == 'Final review' else 'none'}\n"
                   for name in steps_develop.REPORT_SECTIONS)
NO_FINDINGS = "### Final review\n\n- **Verdict:** nothing open"


def reviewed(verdict: str, *unfixed: str) -> str:
    """The report with this `Final review`: the verdict and one `Not fixed` entry per finding."""
    listed = "".join(f"\n  - {entry}" for entry in unfixed) or " none"
    return REPORT.replace(NO_FINDINGS, f"### Final review\n\n- **Verdict:** {verdict}\n- **Not fixed:**{listed}")


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout


@contextlib.contextmanager
def patch_work(name: str, **how: Any) -> Any:
    """Patches a function of `develop_work` in every module that calls it."""
    modules = [module for module in (develop_work, develop_fix, develop_final, steps_develop) if hasattr(module, name)]
    with contextlib.ExitStack() as stack:
        double = mock.Mock(**how)
        for module in modules:
            stack.enter_context(mock.patch.object(module, name, double))
        yield double


def confirmed(claim_id: str, title: str, check: str = "python check.py") -> dict[str, Any]:
    return {"id": claim_id, "kind": "defect", "title": title, "severity": "P1", "where": "app.py:1",
            "what_happens": "the old value wins", "why_it_matters": "edits are lost", "how_to_check": check,
            "fix_direction": "keep the latest value",
            "result": {"verdict": "confirmed", "evidence": "the check failed", "on_base": False, "check": check}}


class DevelopRunCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = temp_folder.make(self, "develop-test-")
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
        self.groups: list[tuple[str, list[str]]] = []
        self.checked_with: dict[str, dict[str, Any]] = {}
        self.pr: dict[str, Any] | None = None
        self.checks_answers: list[list[dict[str, str]]] = []
        self.launches: dict[str, dict[str, Any]] = {}
        self.prompts: dict[str, str] = {}
        for patcher in (
            mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(SKILLS)}),
            mock.patch.object(common.projects, "home", return_value=self.temp / "no-home"),
            mock.patch.object(common, "dispatch", side_effect=self.dispatch),
            mock.patch.object(common, "dispatch_worker", side_effect=self.worker),
            mock.patch.object(common, "below_reserve", return_value=None),
            mock.patch.object(common, "release_stands"),
            mock.patch.object(steps_review.run_dispatch, "populate_worktree_dependencies"),
            mock.patch.object(steps_review.agent_vendors, "home_vendor", return_value="claude"),
            mock.patch.object(develop_work, "manifest_of", return_value=self.temp / "manifest.yaml"),
            mock.patch.object(develop_work, "gh", side_effect=self.gh),
            mock.patch.object(steps_develop, "gh", side_effect=self.gh),
            mock.patch.object(vendor_routing, "is_vendor_installed", return_value=True),
            mock.patch.object(steps_develop, "sleep"),
            mock.patch.object(develop_final, "_place", side_effect=self.no_place),
            mock.patch.object(scheme, "nested", side_effect=self.nested),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def answer(self, folder: Path, text: str) -> int:
        with contextlib.redirect_stdout(io.StringIO()):
            return scheme.main("develop-task", ["next", str(folder), "--answer", text])

    def no_place(self, _run: scheme.Run, _current: dict[str, Any], folder: Path) -> list[dict[str, Any]]:
        self.events.append(f"place:{folder.name}")
        (folder / stand_place.STAND_FILE).write_text("status: not_needed\nreason: a test\n", encoding="utf-8")
        return []

    def dispatch(self, jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
        """The check of a fix; what it got and answers is kept by claim, as `<prefix>-<review>-<claim>`."""
        prefix, ids = name.split("-check-")[0], list(kwargs["output_schema"]["required"])
        self.groups.append((name, ids))
        self.checked_with[name] = kwargs
        output = {}
        for number, claim_id in enumerate(ids, 1):
            key = f"{prefix}-{claim_id.replace('.', '-')}"
            self.events.append(f"dispatch:{key}")
            self.prompts[key] = prompt
            output[claim_id] = {"verdict": self.recheck_verdicts.get(key, "did_not_hold_up"), "on_base": False,
                                "evidence": "rerun" if number == 1 else f"rerun {claim_id}", "check": "python check.py"}
        return {"code": 0, "job": name, "role": job.role, "execution_status": "completed", "output": output}

    def worker(self, jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
        self.events.append(f"worker:{name}")
        self.prompts[name] = prompt
        work = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
        if name == "implement" or "verify-fix-" in name:
            (work / "value.txt").write_text(self.worker_value + "\n", encoding="utf-8")
        if name == "fix":
            (work / self.fix_file).write_text("VALUE = 'latest'\n", encoding="utf-8")
        if re.fullmatch(r".*fix-\d", name) and "verify" not in name:
            (work / self.fix_file).write_text(f"VALUE = '{name}'\n", encoding="utf-8")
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

    def scope(self, folder: Path) -> str:
        """What the chat's `scope` step leaves for a ticket or a request without a Scope."""
        base = git(self.repo, "rev-parse", "origin/main").strip()
        text = f"Base-SHA: {base}\nOwning-modules: app.py, value.txt\n\nRequirements:\n- the latest value wins\n"
        (folder / steps_develop.SCOPE_FILE).write_text(text, encoding="utf-8")
        inner = folder / steps_develop.BRAINSTORM_DIR / scheme.RUN_FILE
        inner.parent.mkdir(exist_ok=True)
        inner.write_text("status: completed\n", encoding="utf-8")
        return text

    def contract(self, folder: Path, **changes: Any) -> None:
        data = scheme.open_run(folder).data
        if data["size"] != "draft" and not (folder / steps_develop.SCOPE_FILE).is_file():
            self.scope(folder)
        if data.get("ticket"):
            (folder / steps_develop.TICKET_TEXT_FILE).write_text("A second save is lost.\n\nAda: also on slow networks.\n",
                                                                 encoding="utf-8")
        (folder / "pr-body.md").write_text("Keeps the latest value.\n", encoding="utf-8")
        criteria = {"criteria": ["the latest value wins"]} if data["size"] == "draft" else {}
        data = {
            **criteria, "owned_paths": ["app.py", "value.txt"],
            "verify": [{"name": "value", "cwd": ".", "argv": [sys.executable, "-c", CHECK_VALUE]}],
            "commit_message": "fix: keep the latest value", "branch": "fix/latest", "base": "main",
            "pr": {"title": "fix: keep the latest value", "body_file": "pr-body.md", "draft": False},
            "visible_change": False, **({"tracker": "set to in progress"} if data.get("ticket") else {}), **changes,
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

    def conflicts_resolved_as(self, folder: Path, values: dict[str, str]) -> Any:
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name in values:
                (folder / steps_develop.WORK_DIR / "value.txt").write_text(values[name], encoding="utf-8")
            return original(jobs_dir, job, name, prompt, **kwargs)

        return mock.patch.object(common, "dispatch_worker", side_effect=worker)


class DevelopFlowTest(DevelopRunCase):
    def test_standard_reviews_before_the_push_and_finishes_after_the_report(self) -> None:
        folder = self.to_closeout()
        self.assertEqual(self.events[0], "worker:implement")
        self.assertLess(self.events.index("nested:review-2:standard:codex"), self.events.index("gh:pr create"))
        self.assertIn("gh:ready-pr", self.events)
        self.assertEqual((self.record(folder, "final-check")["rounds"], self.record(folder, "final-check")["pushes"]), (1, 1))
        # Nothing was fixed and nothing is visible: the final check is the pull request's checks alone.
        self.assertFalse([event for event in self.events if event.startswith(("place:", "dispatch:", "nested:fix-", "nested:final"))])
        self.assertEqual(git(self.temp / "origin.git", "log", "-1", "--format=%s", "fix/latest").strip(),
                         "fix: keep the latest value")
        (folder / scheme.REPORT_FILE).write_text(REPORT, encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(self.status(folder), "completed")
        self.assertFalse((folder / steps_develop.WORK_DIR).exists())
        copies = list((self.repo / ".agent-reports").glob("*-develop*.md"))
        self.assertEqual(len(copies), 1); self.assertIn(f"report copy: {copies[0]}", printed)
        self.assertEqual(self.record(folder, "push")["head_sha"], develop_work.state_of(scheme.open_run(folder))["pushed"])

    def test_the_report_is_told_how_often_the_worker_was_compacted(self) -> None:
        original = self.worker

        def compacted(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {**original(*args, **kwargs), "compactions": 1}

        with mock.patch.object(common, "dispatch_worker", side_effect=compacted):
            folder = self.to_closeout("small")
        _, printed = self.drive(folder)
        self.assertIn("the worker's history was compacted 1 time in implement (under `### Details` only)", printed)

    def test_the_commit_holds_only_the_owned_paths(self) -> None:
        litter = [sys.executable, "-c",
                  "import os, pathlib; assert os.environ['PYTHONDONTWRITEBYTECODE'] == '1'; "
                  "pathlib.Path('__pycache__').mkdir(exist_ok=True); pathlib.Path('__pycache__/a.pyc').write_bytes(b'x'); "
                  "pathlib.Path('scratch.tmp').write_text('x')"]
        folder = self.to_closeout(verify=[{"name": "value", "cwd": ".", "argv": [sys.executable, "-c", CHECK_VALUE]},
                                          {"name": "litter", "cwd": ".", "argv": litter}])
        files = git(self.temp / "origin.git", "diff", "--name-only", "main", "fix/latest").split()
        self.assertEqual(files, ["value.txt"])
        marks = scheme.open_run(folder).data["marks"]
        self.assertTrue(any("scratch.tmp" in m for m in marks) and not any("__pycache__" in m for m in marks))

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
        self.assertFalse([event for event in self.events if event.startswith("dispatch:")])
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
        work = develop_work.worktree(run)
        (work / "value.txt").write_text("good\n", encoding="utf-8")
        git(work, "add", "value.txt")
        git(work, "commit", "-qm", "ours")
        self.push_elsewhere("theirs.txt", branch="main")
        self.push_elsewhere("value.txt", branch="main")
        git(work, "fetch", "-q", "origin", "main")
        merge = subprocess.run(["git", "-C", str(work), "merge", "--no-edit", "origin/main"],
                               capture_output=True, text=True, check=False)
        self.assertNotEqual(merge.returncode, 0)
        self.assertTrue(develop_work.merging(work))
        # Resolve only the owned conflict and leave theirs.txt staged from the merge + an untracked file.
        (work / "value.txt").write_text("good\n", encoding="utf-8")
        git(work, "add", "value.txt")
        (work / "scratch.txt").write_text("untracked\n", encoding="utf-8")
        develop_work._check_unowned(run, work)
        self.assertTrue(any("?? scratch.txt" in mark for mark in run.data["marks"]))
        # A worktree edit to an unowned file still stops even while merging, without resetting the merge index.
        (work / "theirs.txt").write_text("dirty in worktree\n", encoding="utf-8")
        with self.assertRaises(common.Stop) as caught:
            develop_work._check_unowned(run, work)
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

    def test_the_report_of_a_ticket_says_what_the_ticket_shows(self) -> None:
        folder = self.to_closeout("small", "ABC-12")
        elsewhere = REPORT.replace("### Details\n\nnone", "### Details\n\n- **Tracker:** In Review")
        for report in (REPORT, elsewhere, *(REPORT.replace("### State\n\nnone", f"### State\n\n{state}")
                                            for state in ("- **Tracker:**", "**Tracker:** In Review"))):
            (folder / scheme.REPORT_FILE).write_text(report, encoding="utf-8")
            code, printed = self.drive(folder)
            self.assertEqual(code, scheme.EXIT_DONE)
            self.assertIn("the report does not say what ABC-12 shows in the tracker", printed)
        (folder / scheme.REPORT_FILE).write_text(
            REPORT.replace("### State\n\nnone", "### State\n\n- **Ticket:** ABC-12\n- **Tracker:** In Review, with the report"),
            encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertEqual(self.status(folder), "completed")

    def test_a_stop_of_an_interactive_run_with_a_ticket_says_what_the_ticket_shows(self) -> None:
        note = (SKILLS / "develop-task" / "steps" / "stop.md").read_text(encoding="utf-8").strip()
        # Each size is a run folder of its own.
        for size, target, mode, told in (("small", "ABC-12", "interactive", True), ("standard", None, "interactive", False),
                                         ("hard", "ABC-13", "headless", False)):
            with self.subTest(target=target, mode=mode):
                folder = self.create(size, target)
                self.drive(folder)
                run = scheme.open_run(folder)
                run.update(mode=mode)
                (folder / scheme.QUESTION_FILE).write_text("Which table?\n", encoding="utf-8")
                code, printed = self.drive(folder)
                self.assertEqual(code, scheme.EXIT_STOP)
                self.assertEqual(note in printed, told, printed)
                # The report the run writes for the stop is not asked for the ticket's state.
                self.assertNotIn("Tracker", (folder / scheme.REPORT_FILE).read_text(encoding="utf-8"))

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
        for name in ("sync-verify", "checks-verify", "fix", "fix-2-verify"):
            (folder / f"{name}.md").write_text("x\n", encoding="utf-8")
        names = [path.name for path in steps_develop.CHAT_FILES["closeout"](scheme.open_run(folder))]
        for name in ("sync-verify.md", "checks-verify.md", "fix.md", "fix-2-verify.md", steps_develop.SETUP_FILE,
                     develop_fix.NOT_FIXED_FILE):
            self.assertEqual(names.count(name), 1, name)

    def test_hard_gets_three_reviews_and_fixes_their_union(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")],
                              "review-3": [confirmed("F1", "A second save is dropped")]}
        folder = self.to_closeout("hard")
        self.assertEqual([event for event in self.events if event.startswith("nested:review")],
                         ["nested:review:hard:gemini", "nested:review-2:hard:codex", "nested:review-3:hard:claude"])
        for launch in self.launches.values():
            self.assertIsNone(launch["options"]["pair_role"])
            self.assertEqual(launch["options"]["main_vendor"], "claude")
        fix = (folder / "fix.md").read_text(encoding="utf-8")
        self.assertIn("review/F1: The old value wins", fix)
        self.assertIn("review-3/F1: A second save is dropped", fix)
        self.assertIn("dispatch:fix-round-1-review-F1", self.events)
        self.assertIn("dispatch:fix-round-1-review-3-F1", self.events)
        self.assertLess(self.events.index("worker:fix"), self.events.index("gh:pr create"))

    def test_draft_opens_a_draft_pr_and_promote_reviews_before_making_it_ready(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder = self.to_closeout("draft")
        self.assertNotIn("nested:review:small:gemini", self.events)
        self.assertIn("gh:draft", self.events)
        self.assertNotIn("worker:fix", self.events)
        for name in ("review", "fix", "final-check"):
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
        self.assertLess(self.events.index("nested:review-2:standard:codex"), self.events.index("gh:pr ready"))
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
        frame = folder / develop_work.MEDIA_FRAMES_DIR / "2-bug" / "frame-004.5s.png"
        with mock.patch.object(common, "video_frames", return_value=([(frame, 4.5)], "")) as cut:
            prompt = self.implement_prompt(folder)
        cut.assert_called_once_with(folder.resolve() / "media" / "bug.webm", folder / develop_work.MEDIA_FRAMES_DIR / "2-bug")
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
        orig, n = self.worker, [0]
        def changing_bad(*a: Any, **kw: Any) -> dict[str, Any]:
            n[0] += 1; self.worker_value = f"still bad {n[0]}"
            return orig(*a, **kw)
        folder = self.create("small"); self.drive(folder); self.contract(folder)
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
        folder = self.create("small"); self.drive(folder); self.contract(folder)
        self.assertEqual((self.drive(folder)[0], [e for e in self.events if e.startswith("worker:")]),
                         (scheme.EXIT_STOP, ["worker:implement", "worker:verify-fix-1"]))
        self.assertEqual(list((self.repo / ".agent-reports").glob("*-develop*.md")), [])

    def test_command_env_and_tail(self) -> None:
        clipped = develop_work.tail("HEAD_ERR " + ("x" * 1000) + " TAIL_ERR", "", limit=120)
        self.assertTrue("HEAD_ERR" in clipped and "TAIL_ERR" in clipped)
        fake_home = self.temp / "fh"
        chrome = fake_home / ".cache/ms-playwright/chromium-1/chrome-linux64/chrome"
        chrome.parent.mkdir(parents=True); chrome.write_text("#!/bin/sh\n"); chrome.chmod(0o755)
        with mock.patch("pathlib.Path.home", return_value=fake_home), mock.patch("shutil.which", return_value=None):
            self.assertEqual((common.command_env({"PATH": "/e"})["CHROME_BIN"], common.command_env({"PATH": "/e", "CHROME_BIN": "/c"})["CHROME_BIN"]), (str(chrome), "/c"))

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
    def test_a_branch_name_gives_no_ticket_and_the_readers_are_told_to_find_it(self) -> None:
        git(self.repo, "checkout", "-qb", "abc-12-latest-value")
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder = self.to_closeout("small")
        self.assertEqual([self.launches[name]["options"]["ticket"] for name in ("review", "fix-round-1-review-1")],
                         [None, None])
        self.assertIn(wctx.TICKET_FINDING, (folder / "ticket.md").read_text(encoding="utf-8"))
        worker = (folder / steps_develop.WORKER_REQUEST_FILE).read_text(encoding="utf-8")
        self.assertNotIn("## Ticket", worker)
        self.assertNotIn(wctx.TICKET_READING, worker)

    def test_a_ticket_target_reaches_the_review_and_the_recheck_but_not_the_worker_as_a_reading_task(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder = self.to_closeout("small", "ABC-12")
        self.assertEqual([self.launches[name]["options"]["ticket"] for name in ("review", "fix-round-1-review-1")],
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
        self.assertNotIn("fix-round-1-review-1", self.launches)

    def test_a_large_test_only_fix_gets_a_recheck_review(self) -> None:
        self.review_claims, orig = {"review": [confirmed("F1", "old")]}, self.worker
        def big_fix(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kw: Any) -> dict[str, Any]:
            if name != "fix": return orig(jobs_dir, job, name, prompt, **kw)
            work = Path(wctx.load_yaml_mapping(Path(kw["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
            (work / "app_test.py").write_text("\n".join(f"assert {i} == {i}" for i in range(120)) + "\n")
            return {"code": 0, "job": "job-fix", "role": job.role, "execution_status": "completed"}
        with mock.patch.object(common, "dispatch_worker", side_effect=big_fix):
            self.to_closeout("small", owned_paths=["app.py", "value.txt", "app_test.py"])
        self.assertIn("nested:fix-round-1-review-1:small:gemini", self.events)

    def test_nothing_confirmed_skips_the_fix_round(self) -> None:
        folder = self.to_closeout("small")
        self.assertNotIn("worker:fix", self.events)
        self.assertEqual(self.record(folder, "final-check")["pushes"], 1)

    def test_duplicate_confirmed_defects_share_one_fix_card_and_one_recheck(self) -> None:
        first = {**confirmed("F1", "The old value wins"), "source": "review"}
        second = {**confirmed("F2", "Latest value is dropped"), "source": "watch", "severity": "P2",
                  "where": "other.py:9", "same_as": "F1"}
        self.review_claims = {"review": [first, second]}
        folder = self.to_closeout("small")
        fix = (folder / "fix.md").read_text(encoding="utf-8")
        self.assertIn("### review/F1 (also review/F2): The old value wins (defect P1)", fix)
        self.assertNotIn("### review/F2:", fix)
        self.assertEqual([event for event in self.events if event.startswith("dispatch:")],
                         ["dispatch:fix-round-1-review-F1"])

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
        self.assertIn("### review/F1: Missing signature check (defect P1)", fix)
        self.assertIn("### review/F2: Expired token accepted (defect P2)", fix)
        self.assertIn("exp == now passes", fix)
        self.assertIn("reject exp <= now", fix)
        self.assertNotIn("Older issue on base", fix)
        self.assertEqual(sorted(event for event in self.events if event.startswith("dispatch:")),
                         ["dispatch:fix-round-1-review-F1", "dispatch:fix-round-1-review-F2", "dispatch:left-review-F3"])


class DevelopChecksTest(DevelopRunCase):
    def test_polling_waits_until_the_checks_finish(self) -> None:
        self.checks_answers = [[{"name": "ci", "bucket": "pending"}], [{"name": "ci", "bucket": "pass"}]]
        self.to_closeout("small")
        self.assertEqual(steps_develop.sleep.call_count, 1)

    def test_red_checks_get_two_fixes_then_stop(self) -> None:
        red = [{"name": "ci", "bucket": "fail", "state": "FAILURE"}]
        self.checks_answers = [red, [{"name": "ci", "bucket": "pass"}]]
        self.to_closeout("small")
        self.assertEqual(self.events.count("worker:fix-2"), 1)

        self.events.clear()
        self.checks_answers = [red, red, red]
        self.temp = self.temp / "again"
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, branch="fix/again")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        question = scheme.open_run(folder).data["question"]
        self.assertIn("Open after 3 pushes of code", question)
        self.assertIn("checks are red:\n- ci: FAILURE", question)
        self.assertEqual([event for event in self.events if event.startswith("worker:fix")], ["worker:fix-2", "worker:fix-3"])

    def test_the_developers_answer_settles_a_red_check_the_change_did_not_cause(self) -> None:
        self.checks_answers = [[{"name": "flaky", "bucket": "fail", "state": "FAILURE"}]] * 12
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            scheme.main("develop-task", ["next", str(folder), "--answer", "flaky is broken on main too, hand it over"])
        self.assertIn("Decide on the pull request's checks", out.getvalue())
        self.assertIn("flaky is broken on main too", out.getvalue())
        self.assertIn("flaky: FAILURE", (folder / "checks" / "wait-1.txt").read_text())
        (folder / "checks" / "decision-1.yaml").write_text("{decision: done, reason: broken on main too}\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("## Step closeout", printed)
        self.assertNotIn("worker:fix-4", self.events)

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
        self.assertEqual(self.events.count("worker:fix-2"), 1)
        self.assertIn(str(folder / "checks" / "wait-2.txt"), printed)

        (folder / "checks" / "decision-2.yaml").write_text("decision: done\nreason: all green\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("## Step closeout", printed)
        self.assertEqual(develop_work.state_of(scheme.open_run(folder))["wait_exits"], 2)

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
        self.assertEqual(self.events.count("worker:fix-2"), 1)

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
        # A chat decision has the chat look at fresh output once more, and does not reset real_waits.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scheme.main("develop-task", ["next", str(folder), "--chat-decision", "keep waiting"])
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("wait-9.txt", out.getvalue())
        self.assertEqual(develop_work.state_of(scheme.open_run(folder))["real_waits"], steps_develop.MAX_WAIT_EXITS)
        # The look is still owed when the run is continued before the decision is written.
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        # Another `wait` stops with the same question, and a second chat decision buys no second look.
        (folder / "checks" / "decision-9.yaml").write_text("decision: wait\nreason: still going\n", encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        self.assertIn(f"waited {steps_develop.MAX_WAIT_EXITS} times", scheme.open_run(folder).data["question"])
        # It is refused before it is recorded, so the report gets no decision that decided nothing.
        recorded = scheme.open_run(folder).data
        for text in ("keep waiting", "the e2e job is slow today, wait for it"):
            refusal = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(refusal):
                code = scheme.main("develop-task", ["next", str(folder), "--chat-decision", text])
            self.assertEqual(code, 2)
            self.assertIn("only the developer's answer continues the run now", refusal.getvalue())
            after = scheme.open_run(folder).data
            self.assertEqual((after["answers"], after.get("marks"), after["status"]),
                             (recorded["answers"], recorded.get("marks"), "needs_user_input"))
        self.assertFalse((folder / "checks" / "wait-10.txt").exists())
        # Answering resets real_waits and advances monotonically to wait-10.txt.
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scheme.main("develop-task", ["next", str(folder), "--answer", "keep waiting"])
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("wait-10.txt", out.getvalue())
        self.assertTrue((folder / "checks" / "wait-10.txt").is_file())
        self.assertEqual(develop_work.state_of(scheme.open_run(folder))["real_waits"], 0)
        (folder / "checks" / "decision-10.yaml").write_text("decision: done\nreason: all green\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("## Step closeout", printed)
        self.assertEqual(develop_work.state_of(scheme.open_run(folder))["wait_exits"], 10)

    def test_a_later_stop_takes_a_chat_decision_after_the_look_at_the_limit_of_waits_settled(self) -> None:
        wait = [sys.executable, "-c", "print('STATUS: pending')"]
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, wait=wait)
        self.drive(folder)
        for index in range(1, steps_develop.MAX_WAIT_EXITS + 1):
            (folder / "checks" / f"decision-{index}.yaml").write_text("decision: wait\nreason: going\n", encoding="utf-8")
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(scheme.main("develop-task", ["next", str(folder), "--chat-decision", "look again"]), scheme.EXIT_DONE)
        look = steps_develop.MAX_WAIT_EXITS + 1
        (folder / "checks" / f"decision-{look}.yaml").write_text("decision: done\nreason: all green\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertIn("## Step closeout", printed)
        # The closeout stops with a question of its own: the used look at the checks does not close it to the chat.
        (folder / scheme.QUESTION_FILE).write_text("Which of the two follow-ups is filed?\n", encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        with contextlib.redirect_stdout(io.StringIO()):
            code = scheme.main("develop-task", ["next", str(folder), "--chat-decision", "both go under Follow-ups"])
        self.assertEqual(code, scheme.EXIT_DONE)

    def test_the_wait_limit_counts_the_waits_for_one_pushed_head(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, wait=[sys.executable, "-c", "print('STATUS: pending')"])
        self.drive(folder)
        limit = steps_develop.MAX_WAIT_EXITS

        def decide(index: int, choice: str) -> int:
            (folder / "checks" / f"decision-{index}.yaml").write_text(f"decision: {choice}\nreason: round {index}\n",
                                                                      encoding="utf-8")
            return self.drive(folder)[0]

        def look_again(index: int) -> None:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = scheme.main("develop-task", ["next", str(folder), "--chat-decision", f"look again at {index}"])
            self.assertEqual((code, f"wait-{index}.txt" in out.getvalue()), (scheme.EXIT_DONE, True), out.getvalue())

        for index in range(1, limit + 1):
            if index == 2:
                # A state an older version wrote names no head beside the count, and the count goes on.
                run = scheme.open_run(folder)
                del develop_work.state_of(run)["wait_head"]
                run.save()
            self.assertEqual(decide(index, "wait"), scheme.EXIT_DONE if index < limit else scheme.EXIT_STOP, index)
        state = develop_work.state_of(scheme.open_run(folder))
        self.assertEqual((state["real_waits"], state["wait_head"]), (limit, state["pushed"]))
        # The one more look of this head is used, and its fix pushes another head.
        look_again(limit + 1)
        self.assertEqual(decide(limit + 1, "fix"), scheme.EXIT_DONE)
        first = limit + 2
        for index in range(first, first + limit):
            self.assertEqual(decide(index, "wait"), scheme.EXIT_DONE if index < first + limit - 1 else scheme.EXIT_STOP, index)
        state = develop_work.state_of(scheme.open_run(folder))
        self.assertEqual((state["real_waits"], state["pushes"]), (limit, 2))
        # The new head has a look of its own.
        look_again(first + limit)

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
        develop_work.catch_up(scheme.open_run(folder), work, "fix/latest")
        self.assertEqual(git(work, "rev-parse", "HEAD"), head)
        self.assertTrue(git(work, "rev-parse", "--verify", "--quiet", "MERGE_HEAD").strip())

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

    def install_commit_editmsg_hook(self, log_file: Path, pre_sentinel: Path) -> None:
        hooks = self.repo / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        commit_msg = hooks / "commit-msg"
        commit_msg.write_text(
            "#!/bin/sh\n"
            "gitdir=$(git rev-parse --path-format=absolute --git-dir)\n"
            "editmsg=\"$gitdir/COMMIT_EDITMSG\"\n"
            f"echo \"call:$editmsg\" >> {str(log_file)!r}\n"
            "if [ ! -f \"$editmsg\" ]; then\n"
            "  echo \"Error: ENOENT: no such file or directory, open '$editmsg'\" >&2\n"
            "  exit 1\n"
            "fi\n"
            "grep -q '^Merge ' \"$editmsg\" || { echo 'expected Merge message' >&2; exit 1; }\n",
            encoding="utf-8",
        )
        commit_msg.chmod(0o755)
        pre_commit = hooks / "pre-commit"
        pre_commit.write_text(f"#!/bin/sh\necho ran >> {str(pre_sentinel)!r}\n", encoding="utf-8")
        pre_commit.chmod(0o755)

    def test_clean_merge_retries_once_when_commit_msg_hook_reads_missing_commit_editmsg(self) -> None:
        self.push_elsewhere("branch-work.txt", branch="fix/latest")
        self.push_elsewhere("target.txt", branch="main")
        log_file, pre_sentinel = self.temp / "hook.log", self.temp / "pre-commit.ran"
        self.install_commit_editmsg_hook(log_file, pre_sentinel)
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        run = scheme.open_run(folder)
        work = develop_work.worktree(run)
        self.assertEqual(develop_work.merge_target(run, work, "before the work begins"), [])
        self.assertTrue((work / "target.txt").is_file())
        self.assertEqual(len(git(work, "log", "-1", "--format=%P").split()), 2)
        self.assertEqual(len(log_file.read_text(encoding="utf-8").splitlines()), 2)
        self.assertFalse(pre_sentinel.exists())

    def test_dirty_tree_autostash_keeps_changes_across_commit_editmsg_retry(self) -> None:
        self.push_elsewhere("branch-work.txt", branch="fix/latest")
        self.push_elsewhere("target.txt", branch="main")
        log_file, pre_sentinel = self.temp / "hook-dirty.log", self.temp / "pre-dirty.ran"
        self.install_commit_editmsg_hook(log_file, pre_sentinel)
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        run = scheme.open_run(folder)
        work = develop_work.worktree(run)
        (work / "app.py").write_text("VALUE = 'dirty-local-edit'\n", encoding="utf-8")
        self.assertEqual(develop_work.merge_target(run, work, "dirty tree"), [])
        self.assertTrue((work / "target.txt").is_file())
        self.assertEqual((work / "app.py").read_text(encoding="utf-8"), "VALUE = 'dirty-local-edit'\n")
        self.assertEqual(len(log_file.read_text(encoding="utf-8").splitlines()), 2)

    def test_catch_up_merge_retries_on_missing_commit_editmsg(self) -> None:
        self.push_elsewhere("branch-work.txt", branch="fix/latest")
        self.push_elsewhere("target.txt", branch="main")
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        run = scheme.open_run(folder)
        work = develop_work.worktree(run)
        # Create a local merge commit so catch_up uses `git merge` instead of rebase.
        git(work, "fetch", "-q", "origin", "main")
        git(work, "merge", "--no-edit", "origin/main")
        (develop_work._git_dir(work) / "COMMIT_EDITMSG").unlink(missing_ok=True)
        self.push_elsewhere("remote-extra.txt", branch="fix/latest")
        log_file, pre_sentinel = self.temp / "hook-catchup.log", self.temp / "pre-catchup.ran"
        self.install_commit_editmsg_hook(log_file, pre_sentinel)
        develop_work.catch_up(run, work, "fix/latest")
        self.assertTrue((work / "remote-extra.txt").is_file())
        self.assertEqual(len(log_file.read_text(encoding="utf-8").splitlines()), 2)

    def test_commit_msg_hook_rejecting_for_another_reason_still_stops(self) -> None:
        self.push_elsewhere("branch-work.txt", branch="fix/latest")
        self.push_elsewhere("target.txt", branch="main")
        hook = self.repo / ".git" / "hooks" / "commit-msg"
        hook.write_text("#!/bin/sh\necho 'policy rejected commit' >&2\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        run = scheme.open_run(folder)
        work = develop_work.worktree(run)
        with self.assertRaisesRegex(common.Stop, "policy rejected commit"):
            develop_work.merge_target(run, work, "policy hook")
        self.assertFalse(develop_work.merging(work))

    def test_merge_with_real_conflicts_is_untouched_by_commit_editmsg_retry(self) -> None:
        self.push_elsewhere("value.txt", branch="fix/latest")
        self.push_elsewhere("value.txt-2", branch="main")
        clone = self.temp / "other-value.txt-2"
        (clone / "value.txt").write_text("theirs\n", encoding="utf-8")
        git(clone, "commit", "-qam", "main edits value.txt")
        git(clone, "push", "-q", "origin", "main")
        log_file, pre_sentinel = self.temp / "hook-conflict.log", self.temp / "pre-conflict.ran"
        self.install_commit_editmsg_hook(log_file, pre_sentinel)
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        run = scheme.open_run(folder)
        work = develop_work.worktree(run)
        with self.conflicts_resolved_as(folder, {"sync-conflicts": "good\n"}):
            # Conflict goes to worker, never aborted/retried as a clean merge.
            jobs = develop_work.merge_target(run, work, "real conflict")
        self.assertEqual(len(jobs), 1)
        self.assertIn("worker:sync-conflicts", self.events)
        self.assertEqual((work / "value.txt").read_text(encoding="utf-8"), "good\n")
        self.assertEqual(len(log_file.read_text(encoding="utf-8").splitlines()), 1)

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
            steps_develop._finish_merge_left_open(scheme.open_run(folder))
        self.assertIn("conflict markers are left", stopped.exception.question)
        self.assertNotIn("worker:fix-2", self.events)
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
        verify = develop_work.verify_until_green

        def moved(run: scheme.Run, name: str) -> list[dict[str, Any]]:
            if name == "sync-verify":
                self.push_elsewhere("other.txt")
            return verify(run, name)

        with patch_work("verify_until_green", side_effect=moved):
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
        verify = develop_work.verify_until_green

        def litter(run: scheme.Run, name: str) -> list[dict[str, Any]]:
            (folder / steps_develop.WORK_DIR / "base.txt").write_text("changed outside owned_paths\n", encoding="utf-8")
            return verify(run, name)

        with patch_work("verify_until_green", side_effect=litter):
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

        with patch_work("run_command", side_effect=setup):
            self.to_closeout("small", setup=["install"])
        self.assertEqual(seen[:2], ["dependencies", "setup work=True"])

    def test_setup_runs_on_the_next_turn_when_the_catch_up_stopped_first(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, setup=["install"])
        ran: list[str] = []
        with patch_work("run_command", side_effect=lambda work, command: ran.append("setup") or (True, "installed")):
            with patch_work("catch_up", side_effect=common.Stop("fix/latest moved")):
                with self.assertRaises(common.Stop):
                    develop_work.worktree(scheme.open_run(folder))
            self.assertEqual(ran, [])
            develop_work.worktree(scheme.open_run(folder))
            develop_work.worktree(scheme.open_run(folder))
        self.assertEqual(ran, ["setup"])

    def test_a_failed_setup_is_a_warning(self) -> None:
        folder = self.to_closeout("small", setup=[sys.executable, "-c", "raise SystemExit(3)"])
        self.assertIn("exit 3", (folder / steps_develop.SETUP_FILE).read_text(encoding="utf-8"))
        self.assertTrue(any("setup command failed" in line for line in scheme.open_run(folder).data["warnings"]))

    def test_setup_runs_in_existing_checkout_when_node_modules_or_husky_missing(self) -> None:
        git(self.repo, "checkout", "-qb", "fix/latest"); (self.repo / "package.json").write_text("{}\n")
        ran, folder = [], self.create("small"); self.drive(folder); self.contract(folder, setup=["install"])
        with patch_work("run_command", side_effect=lambda w, c: ran.append(c.name) or (True, "ok")):
            develop_work.worktree(scheme.open_run(folder)); develop_work.worktree(scheme.open_run(folder))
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
            "os.environ.get('AGENT_DEV_PR'), os.environ.get('AGENT_DEV_HEAD'))",
            "--pr", "{pr}", "--branch", "{branch}", "--head", "{head}",
        ]
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, wait=wait)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        head = develop_work.state_of(scheme.open_run(folder))["pushed"]
        wait_text = (folder / "checks" / "wait-1.txt").read_text(encoding="utf-8")
        self.assertIn(f"ARGS: --pr 7 --branch fix/latest --head {head} ENV: fix/latest 7 {head}", wait_text)

    def test_push_syncs_behind_base_and_resumes_sync_verify_before_pushing(self) -> None:
        folder = self.create("small"); self.drive(folder)
        self.contract(folder, wait=[sys.executable, "-c", "import os; print('HEAD:', os.environ.get('AGENT_DEV_HEAD'))"])
        sync_runs, real_verify = [0], develop_work.verify_until_green
        def fail_first(run: scheme.Run, label: str) -> list[dict[str, Any]]:
            if label == "verify": self.push_elsewhere("base-before-push.txt", branch="main")
            if label == "sync-verify":
                sync_runs[0] += 1
                if sync_runs[0] == 1: raise common.Stop("sync check failed")
            return real_verify(run, label)
        with patch_work("verify_until_green", side_effect=fail_first):
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
            self.assertNotIn("fix/latest", git(self.temp / "origin.git", "branch", "--list", "fix/latest"))
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertEqual((sync_runs[0], bool(develop_work.state_of(scheme.open_run(folder)).get("sync_verify_pending"))), (2, False))
        self.push_elsewhere("base-after-push.txt", branch="main"); (folder / "checks/decision-1.yaml").write_text('{decision: sync, reason: "conflict"}\n')
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertIn(f"HEAD: {develop_work.state_of(scheme.open_run(folder))['pushed']}", (folder / "checks/wait-2.txt").read_text())

    def test_visible_change_uses_nested_review_and_ui_extensions_not_bare_component_ts(self) -> None:
        folder = self.create("small"); self.drive(folder); self.contract(folder, owned_paths=["app.py", "value.txt", "w.component.ts", "v.html"])
        run = scheme.open_run(folder); work = develop_work.worktree(run)
        (work / "w.component.ts").write_text("export class W {}\n"); git(work, "add", "."); git(work, "commit", "-qm", "w")
        self.assertFalse(steps_develop._visible_change(run))
        (folder / "review").mkdir(exist_ok=True); (folder / "review" / scheme.RUN_FILE).write_text("visible_change: true\n")
        develop_work.state_of(run)["reviews"] = ["review"]
        self.assertTrue(steps_develop._visible_change(run))
        (folder / "review" / scheme.RUN_FILE).write_text("visible_change: false\n"); (work / "v.html").write_text("<div/>\n"); git(work, "add", "."); git(work, "commit", "-qm", "h")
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
        draft_commit = develop_work.state_of(run)["commits"][0]
        # Simulate a draft run created before start_head existed, with a draft PR already at draft_commit.
        develop_work.state_of(run).pop("start_head", None)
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
        self.assertEqual(self.launches["review"]["options"]["base"], git(self.repo, "rev-parse", "main").strip())

    def test_the_review_gets_the_scope_and_the_saved_ticket_and_no_notes_of_the_contract(self) -> None:
        folder = self.to_closeout("small", "ABC-12")
        for name in ("review", "review-2"):
            options = self.launches[name]["options"]
            self.assertEqual((options["scope_file"], options["ticket_file"], options["notes_file"]),
                             (str(folder / steps_develop.SCOPE_FILE), str(folder / steps_develop.TICKET_TEXT_FILE), None))
            self.assertIsNone(options["decisions_file"])

    def test_the_criteria_of_a_promoted_draft_never_reach_a_review(self) -> None:
        folder = self.to_closeout("draft")
        (folder / scheme.REPORT_FILE).write_text(REPORT, encoding="utf-8")
        self.drive(folder)
        run = scheme.open_run(folder)
        scheme.promote(run, "standard")
        run.save()
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        options = self.launches["review"]["options"]
        self.assertEqual((options["notes_file"], options["scope_file"]), (None, None))
        self.assertNotIn("the latest value wins", Path(options["request_file"]).read_text(encoding="utf-8"))

    def test_a_promoted_draft_takes_the_scope_its_ticket_has_by_now(self) -> None:
        folder = self.to_closeout("draft", "ABC-12")
        (folder / scheme.REPORT_FILE).write_text(REPORT, encoding="utf-8")
        self.drive(folder)
        filed = self.temp / "filed.md"
        filed.write_text(f"Base-SHA: {git(self.repo, 'rev-parse', 'origin/main').strip()}\nOwning-modules: app.py\n\n"
                         "Requirements:\n- the filed one\n", encoding="utf-8")
        run = scheme.open_run(folder)
        with mock.patch.object(wctx, "find_local_scope_file", return_value=filed):
            scheme.promote(run, "standard")
        run.save()
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertIn("- the filed one", Path(self.launches["review"]["options"]["scope_file"]).read_text(encoding="utf-8"))
        # The draft's own definition of done goes when the Scope comes.
        self.assertNotIn("criteria", yaml.safe_load((folder / steps_develop.CONTRACT_FILE).read_text(encoding="utf-8")))

    def test_a_contract_with_criteria_beside_a_scope_is_refused(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, criteria=["the latest value wins"])
        _, printed = self.drive(folder)
        self.assertIn("leave `criteria` out", printed)
        self.assertNotIn("worker:implement", self.events)


class DevelopInputTest(DevelopRunCase):
    """What the coder and the reviewers are given, and against which base."""

    def pull_request_behind_its_target(self) -> str:
        self.push_elsewhere("prior.txt")
        self.push_elsewhere("target.txt", branch="main")
        head = git(self.temp / "origin.git", "rev-parse", "fix/latest").strip()
        self.pr = {"number": 5, "url": "https://example.test/pull/5", "isDraft": False, "state": "OPEN", "headRefOid": head}
        return head

    def reviewed_files(self, folder: Path, review: str = "review") -> list[str]:
        base = self.launches[review]["options"]["base"]
        head = scheme.record_of(scheme.open_run(folder), 6, scheme.load("develop-task").steps[6])["head_sha"]
        return git(self.repo, "diff", "--name-only", base, head).split()

    def test_a_run_on_an_open_pull_request_reviews_no_commit_of_the_target_branch(self) -> None:
        self.pull_request_behind_its_target()
        folder = self.to_closeout("small")
        self.assertEqual(self.reviewed_files(folder), ["value.txt"])
        work = folder / steps_develop.WORK_DIR
        self.assertTrue(develop_work.is_ancestor(work, "origin/main", self.launches["review"]["options"]["base"]))
        self.assertNotIn("sync-verify.md", [path.name for path in folder.iterdir()])

    def test_the_target_branch_is_merged_before_the_code_is_written(self) -> None:
        self.pull_request_behind_its_target()
        original, seen = self.worker, []

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            seen.append((name, (Path(kwargs["read_dirs"][0]) / steps_develop.WORK_DIR / "target.txt").is_file()))
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            self.to_closeout("small")
        self.assertEqual(seen, [("implement", True)])

    def test_a_first_review_starts_where_the_fresh_target_branch_was_merged(self) -> None:
        self.push_elsewhere("target.txt", branch="main")
        folder = self.to_closeout("small")
        self.assertEqual(self.launches["review"]["options"]["base"],
                         git(self.temp / "origin.git", "rev-parse", "main").strip())
        self.assertEqual(self.reviewed_files(folder), ["value.txt"])

    def test_a_conflict_with_the_target_has_the_whole_pull_request_reviewed(self) -> None:
        self.push_elsewhere("app.py")
        self.push_elsewhere("app.py-2", branch="main")
        clone = self.temp / "other-app.py-2"
        (clone / "app.py").write_text("VALUE = 'theirs'\n", encoding="utf-8")
        git(clone, "commit", "-qam", "the target changes app.py")
        git(clone, "push", "-q", "origin", "main")
        self.pr = {"number": 5, "url": "https://example.test/pull/5", "isDraft": False, "state": "OPEN"}
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "sync-conflicts":
                (Path(kwargs["read_dirs"][0]) / steps_develop.WORK_DIR / "app.py").write_text("VALUE = 'both'\n")
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            folder = self.to_closeout("small")
        self.assertEqual(self.launches["review"]["options"]["base"],
                         git(self.temp / "origin.git", "rev-parse", "main").strip())
        self.assertEqual(self.reviewed_files(folder), ["app.py", "value.txt"])
        self.assertTrue(any("whole pull request" in mark for mark in scheme.open_run(folder).data["marks"]))

    def test_setup_runs_again_when_the_merge_moved_the_tree(self) -> None:
        self.pull_request_behind_its_target()
        ran: list[bool] = []
        real = develop_work.run_command

        def command(work: Path, item: Any) -> tuple[bool, str]:
            if item.name != "setup":
                return real(work, item)
            ran.append((work / "target.txt").is_file())
            return True, "installed"

        with patch_work("run_command", side_effect=command):
            self.to_closeout("small", setup=["install"])
        self.assertEqual(ran, [False, True])

    def local_scope(self, *header: str) -> str:
        text = "\n".join([*header, "", "Requirements:", "- the latest value wins on a slow network", ""])
        reports = self.repo / ".agent-reports"
        reports.mkdir()
        (reports / "2026-01-02-abc-12-scope.md").write_text(text, encoding="utf-8")
        return text.strip()

    def test_an_old_scope_reaches_the_coder_and_the_reviewers_whole_with_what_changed_since(self) -> None:
        scope = self.local_scope(f"Base-SHA: {git(self.repo, 'rev-parse', 'HEAD').strip()}", "Owning-modules: lib, app.py",
                                 "Fresh-plan-checked: no")
        self.push_elsewhere("app.py", branch="main")
        folder = self.to_closeout("small", "ABC-12")
        self.assertEqual(self.record(folder, "scope")["status"], "skipped")
        given = Path(self.launches["review-2"]["options"]["scope_file"])
        self.assertTrue(given.is_absolute())
        on_disk = given.read_text(encoding="utf-8")
        self.assertIn(scope, on_disk)
        self.assertIn(task_context.without_base_sha(scope), self.prompts["implement"])
        self.assertNotIn("Base-SHA:", self.prompts["implement"])
        for text in (on_disk, self.prompts["implement"]):
            self.assertIn(f"{develop_work.SCOPE_CHANGES}\n\n- app.py\n", text)
            self.assertIn("Not compared: in neither revision: lib.", text)

    def test_the_coder_gets_the_ticket_the_scope_and_the_contract(self) -> None:
        folder = self.to_closeout("small", "ABC-12")
        prompt = self.prompts["implement"]
        self.assertIn("A second save is lost.\n\nAda: also on slow networks.", prompt)
        self.assertIn("Requirements:\n- the latest value wins", prompt)
        self.assertIn((folder / steps_develop.CONTRACT_FILE).read_text(encoding="utf-8").strip(), prompt)
        self.assertIn(develop_fix.REMARKS_RULE, prompt)

    def test_a_contract_waits_for_the_words_of_the_ticket(self) -> None:
        folder = self.create("small", "ABC-12")
        self.drive(folder)
        self.contract(folder)
        (folder / steps_develop.TICKET_TEXT_FILE).unlink()
        _, printed = self.drive(folder)
        self.assertIn("save the description of ABC-12 and its comments word for word", printed)
        self.assertNotIn("worker:implement", self.events)

    def test_a_contract_of_a_ticket_says_what_was_set_in_the_tracker(self) -> None:
        folder = self.create("small", "ABC-12")
        self.drive(folder)
        self.contract(folder)
        path = folder / steps_develop.CONTRACT_FILE
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        del data["tracker"]
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        _, printed = self.drive(folder)
        self.assertIn("the contract of ABC-12 has no `tracker`: read the repository's rules for the tracker", printed)
        self.assertNotIn("worker:implement", self.events)
        # A run without a ticket needs none and may have one.
        other = self.create("standard")
        self.drive(other)
        self.contract(other, tracker="no ticket, nothing to set")
        self.assertIn("## Step closeout", self.drive(other)[1])

    def test_a_run_without_a_scope_asks_the_chat_for_one_and_goes_on_by_itself(self) -> None:
        folder = self.create("small", "ABC-12")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("## Step scope", printed)
        self.assertIn("agent-brainstorm start", printed)
        self.assertIn("## Step contract", printed)
        self.contract(folder)
        inner = folder / steps_develop.BRAINSTORM_DIR / scheme.RUN_FILE
        inner.parent.mkdir(exist_ok=True)
        inner.write_text("status: completed\n", encoding="utf-8")
        (folder / steps_develop.SCOPE_FILE).write_text("a summary of the Scope\n", encoding="utf-8")
        _, printed = self.drive(folder)
        self.assertIn("must be the whole Scope", printed)
        self.scope(folder)
        inner.write_text("status: waiting\n", encoding="utf-8")
        _, printed = self.drive(folder)
        self.assertIn("is not finished; continue it", printed)
        inner.write_text("status: completed\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual((code, self.record(folder, "scope")["status"]), (scheme.EXIT_DONE, "done"), printed)
        self.assertIn("worker:implement", self.events)

    def test_a_draft_needs_no_scope_but_then_the_contract_needs_criteria(self) -> None:
        self.local_scope("Base-SHA: abcdef1", "Owning-modules: app.py")
        folder = self.create("draft", "ABC-12")
        _, printed = self.drive(folder)
        self.assertNotIn("## Step scope", printed)
        self.contract(folder)
        contract = yaml.safe_load((folder / "contract.yaml").read_text())
        contract.pop("criteria")
        (folder / "contract.yaml").write_text(yaml.safe_dump(contract), encoding="utf-8")
        _, printed = self.drive(folder)
        self.assertIn("a draft has no Scope, so the contract needs `criteria`", printed)

    def test_replan_required_stops_with_the_reason_as_the_question(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        answer = {"code": 3, "job": "job-implement", "role": "implementation-worker", "execution_status": "blocked",
                  "summary": "replan_required", "report": "The Scope keeps the value in a table that no longer exists."}
        with mock.patch.object(common, "dispatch_worker", return_value=answer):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        question = scheme.open_run(folder).data["question"]
        self.assertIn("changing it is your decision", question)
        self.assertIn("a table that no longer exists", question)
        self.assertFalse(any(event.startswith("nested:") for event in self.events))

    def test_a_scope_of_the_tracker_without_the_header_is_kept_whole_and_said_not_compared(self) -> None:
        folder = self.create("small", "ABC-12")
        self.drive(folder)
        (folder / steps_develop.SCOPE_FILE).write_text("Scope-source: the comment of Ada in ABC-12\nGoal: the latest value wins.\n\nRequirements:\n- on a slow network\n",
                                                       encoding="utf-8")
        self.contract(folder)
        code, printed = self.drive(folder)
        self.assertEqual((code, self.record(folder, "scope")["status"]), (scheme.EXIT_DONE, "done"), printed)
        self.assertIn("- on a slow network", self.prompts["implement"])
        self.assertIn("Not compared: the Scope names no Base-SHA or no Owning-modules.", self.prompts["implement"])

    def test_only_a_scope_with_a_known_origin_is_taken(self) -> None:
        whole = "Goal: the latest value wins.\n\nRequirements:\n- on a slow network\n"
        for target, text, refused in (
                (None, "a summary of the Scope\n", "comes from a finished brainstorm-task run"),
                (None, f"Scope-source: a chat\n{whole}", "comes from a finished brainstorm-task run"),
                ("ABC-12", whole, "the first line is `Scope-source:`"),
                ("ABC-12", f"Scope-source:\n{whole}", "the first line is `Scope-source:`"),
                ("ABC-12", "Scope-source: ABC-12\na summary of the Scope\n", "it has no Goal and no Requirements section"),
                ("ABC-12", f"Scope-source: the description of ABC-12\n{whole}", None)):
            with self.subTest(target=target, text=text):
                run = scheme.open_run(self.create("small", target)) if not (self.temp / "runs" / "small").exists() else None
                run = run or scheme.open_run(self.temp / "runs" / "small")
                run.data["ticket"] = target
                (run.dir / steps_develop.SCOPE_FILE).write_text(text, encoding="utf-8")
                if refused is None:
                    steps_develop._check_scope(run)
                    continue
                with self.assertRaisesRegex(ValueError, refused):
                    steps_develop._check_scope(run)

    def test_a_conflict_resolved_before_the_work_tells_the_reviewers_what_the_branch_held(self) -> None:
        self.push_elsewhere("app.py")
        self.push_elsewhere("app.py-2", branch="main")
        clone = self.temp / "other-app.py-2"
        (clone / "app.py").write_text("VALUE = 'theirs'\n", encoding="utf-8")
        git(clone, "commit", "-qam", "the target changes app.py")
        git(clone, "push", "-q", "origin", "main")
        self.pr = {"number": 5, "url": "https://example.test/pull/5", "isDraft": False, "state": "OPEN"}
        held, original = git(self.temp / "origin.git", "rev-parse", "fix/latest").strip(), self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "sync-conflicts":
                for words in ("A second save is lost.", develop_work.SCOPE_CHANGES, "# This turn"):
                    self.assertIn(words, kwargs["session_task"])
                (Path(kwargs["read_dirs"][0]) / steps_develop.WORK_DIR / "app.py").write_text("VALUE = 'theirs'\n")
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            self.to_closeout("small", "ABC-12")
        request = Path(self.launches["review"]["options"]["request_file"]).read_text(encoding="utf-8")
        self.assertRegex(request, rf"git diff [0-9a-f]{{40}} {held} -- app\.py")
        self.assertEqual(self.launches["review"]["options"]["before_merge"], held)


class DevelopSeatsTest(DevelopRunCase):
    def low(self, *vendors: str) -> Any:
        return mock.patch.object(common, "below_reserve", side_effect=lambda vendor, model: {
            "vendor": vendor, "left": 6.0, "reserve": 15} if vendor in vendors else None)

    def test_two_reviews_run_on_the_two_other_vendors(self) -> None:
        folder = self.to_closeout("small")
        self.assertEqual({name: (item["vendor"], item["data"]) for name, item in self.launches.items()}, {
            "review": ("gemini", {"seated": True, "lower_models": False}),
            "review-2": ("codex", {"seated": True, "lower_models": False})})
        self.assertEqual(scheme.open_run(folder).data["marks"], [])

    def test_without_the_third_vendor_the_second_review_runs_on_the_own_one_and_is_marked(self) -> None:
        patcher = mock.patch.object(vendor_routing, "is_vendor_installed", side_effect=lambda vendor: vendor != "codex")
        patcher.start()
        self.addCleanup(patcher.stop)
        for size in ("small", "standard"):
            with self.subTest(size):
                self.launches.clear()
                self.temp = self.temp / size
                folder = self.to_closeout(size, branch=f"fix/{size}")
                self.assertEqual({name: (item["vendor"], item["data"]) for name, item in self.launches.items()}, {
                    "review": ("gemini", {"seated": True, "lower_models": False}),
                    "review-2": ("claude", {"seated": True, "lower_models": False})})
                self.assertIn("Review 2 of the change ran on Claude in a clean session: Codex is not installed.",
                              scheme.open_run(folder).data["marks"])

    def test_a_vendor_under_the_reserve_moves_its_review_with_a_mark(self) -> None:
        with self.low("gemini", "codex"):
            folder = self.to_closeout("small")
        self.assertEqual([(item["vendor"], item["data"]["lower_models"]) for item in self.launches.values()],
                         [("claude", False), ("claude", True)])
        marks = "\n".join(scheme.open_run(folder).data["marks"])
        self.assertIn("Review 1 of the change ran on Claude in a clean session: Antigravity had 6%", marks)
        self.assertIn("Review 2 of the change ran on Claude with a lower model", marks)

    def test_without_any_review_the_run_fails_and_pushes_nothing(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        with mock.patch.object(vendor_routing, "is_vendor_installed", return_value=False):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_FAILED)
        self.assertIn("no review of the change can run", scheme.open_run(folder).data["error"])
        self.assertNotIn("fix/latest", git(self.temp / "origin.git", "branch", "--list", "fix/latest"))

    def test_a_small_run_with_a_large_diff_is_reviewed_as_standard(self) -> None:
        original = self.worker
        for lines, size in ((598, "small"), (599, "standard")):
            with self.subTest(lines):
                def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
                    result = original(jobs_dir, job, name, prompt, **kwargs)
                    # value.txt adds one line and removes one; app.py removes one.
                    (Path(kwargs["read_dirs"][0]) / steps_develop.WORK_DIR / "app.py").write_text("x = 1\n" * (lines - 2))
                    return result
                self.launches.clear()
                self.temp = self.temp / str(lines)
                with mock.patch.object(common, "dispatch_worker", side_effect=worker):
                    self.to_closeout("small", branch=f"fix/lines-{lines}")
                self.assertEqual({item["size"] for item in self.launches.values()}, {size})

    def test_the_review_of_a_fix_asks_for_the_limit_of_the_model_it_runs_on(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        asked: list[str] = []
        folder = self.create("hard")
        run = scheme.open_run(folder)
        run.data["ceiling"] = "T4"
        run.save()
        self.drive(folder)
        self.contract(folder)
        with mock.patch.object(common, "below_reserve", side_effect=lambda vendor, model: asked.append(model)):
            code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("nested:fix-round-1-review-1:small:gemini", self.events)
        # The reviews of the change run on T4 here, the review of the fix does not.
        self.assertEqual(asked.count("gemini-4-carbon"), 1)


class DevelopFixTest(DevelopRunCase):
    """Which findings are fixed, how they are given, and how a fix is checked."""

    def to_stop(self, size: str = "small", **changes: Any) -> tuple[Path, str]:
        folder = self.create(size)
        self.drive(folder)
        self.contract(folder, **changes)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP, printed)
        self.assertNotIn("## Step closeout", printed)
        return folder, scheme.open_run(folder).data["question"]

    def test_the_check_of_a_fix_is_given_the_ticket_and_its_saved_text(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder = self.create("small")
        self.drive(folder)
        run = scheme.open_run(folder)
        run.update(ticket="ABC-7")
        self.contract(folder)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        prompt = self.prompts["fix-round-1-review-F1"]
        self.assertIn(f"## Ticket ABC-7\n\n{steps_develop.wctx.TICKET_READING}", prompt)
        saved = next((folder / steps_review.VERIFIER_INPUTS_DIR).glob(f"fix-round-1-check-*/{steps_develop.TICKET_TEXT_FILE}"))
        self.assertIn(str(saved), prompt)
        self.assertIn("also on slow networks", saved.read_text(encoding="utf-8"))

    def test_only_defects_p0_to_p2_and_cuts_are_fixed_and_the_rest_is_listed(self) -> None:
        older = confirmed("F5", "An older problem")
        older["result"]["on_base"] = True
        self.review_claims = {"review": [
            confirmed("F1", "The old value wins"), {**confirmed("F2", "A label is off"), "severity": "P3"},
            {**confirmed("F3", "The helper is not needed"), "kind": "simpler", "severity": "P3"},
            {**confirmed("F4", "No test for the save"), "kind": "test"}, older]}
        # Each still holds when it is asked once more after the fix.
        self.recheck_verdicts = {f"left-review-F{number}": "confirmed" for number in (2, 4, 5)}
        folder = self.to_closeout("small")
        self.assertNotIn("worker:fix-2", self.events)
        fix = (folder / "fix.md").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"^### (\S+):", fix, re.M), ["review/F1", "review/F3"])
        rows = yaml.safe_load((folder / develop_fix.NOT_FIXED_FILE).read_text(encoding="utf-8"))
        self.assertEqual([(row["id"], row["kind"], row["severity"], row["title"], row["where"]) for row in rows], [
            ("review/F2", "defect", "P3", "A label is off", "app.py:1"),
            ("review/F4", "test", "P1", "No test for the save", "app.py:1"),
            ("review/F5", "defect", "P1", "An older problem", "app.py:1")])
        self.assertTrue(rows[2]["why"].startswith("older than this change"))

        (folder / scheme.REPORT_FILE).write_text(REPORT, encoding="utf-8")
        _, printed = self.drive(folder)
        self.assertIn("leaves out findings that were not fixed: review/F2, review/F4, review/F5", printed)
        (folder / scheme.REPORT_FILE).write_text(reviewed(
            "open: 2 P1 (1 defect, 1 test), 1 P3 (1 defect)", "`review/F2` P3 A label is off",
            "`review/F4` P1 No test for the save", "`review/F5` P1 An older problem"), encoding="utf-8")
        self.drive(folder)
        self.assertEqual(self.status(folder), "completed")

    def test_a_run_with_nothing_worth_a_fix_goes_on(self) -> None:
        self.review_claims = {"review": [{**confirmed("F1", "A label is off"), "severity": "P3"}]}
        folder = self.to_closeout("small")
        self.assertNotIn("worker:fix", self.events)
        self.assertEqual(self.record(folder, "fix")["not_fixed"], 1)

    def test_the_fix_gets_the_reviewers_words_and_no_order(self) -> None:
        self.review_claims = {"review": [{**confirmed("F1", "The old value wins"), "check_run": "ran save.py: old"}]}
        self.to_closeout("small")
        prompt = self.prompts["fix"]
        for words in ("- What happens: the old value wins", "- Why it matters: edits are lost", "ran save.py: old",
                      "A possible direction, advice only: keep the latest value", "not reproduced", "no new mechanism"):
            self.assertIn(words, prompt)
        self.assertNotIn("Fix each one", prompt)

    def test_a_production_fix_is_reviewed_by_the_vendors_of_the_first_two_reviews(self) -> None:
        self.review_claims = {"review-3": [confirmed("F1", "The old value wins")]}
        folder = self.to_closeout("hard")
        reviews = {name: item for name, item in self.launches.items() if name.startswith("fix-round")}
        self.assertEqual({name: item["vendor"] for name, item in reviews.items()},
                         {"fix-round-1-review-1": "gemini", "fix-round-1-review-2": "codex"})
        options = reviews["fix-round-1-review-1"]["options"]
        self.assertEqual(options["base"], self.record(folder, "review")["head_sha"])
        request = Path(options["request_file"]).read_text(encoding="utf-8")
        for words in ("everyone who uses what it changed", "behaves differently now", "before the pull request",
                      "may itself be wrong", "whether each finding below is closed", "`not reproduced` answer holds",
                      "review-3/F1: The old value wins"):
            self.assertIn(words, " ".join(request.split()))

    def test_the_check_of_a_fix_runs_on_t3_for_every_size_and_hears_the_author(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        original, worker, jobs = self.dispatch, self.worker, []

        def dispatch(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            jobs.append(job)
            return original(jobs_dir, job, name, prompt, **kwargs)

        def denies(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name != "fix":
                return worker(jobs_dir, job, name, prompt, **kwargs)
            return {"code": 0, "job": "job-fix", "role": job.role, "execution_status": "completed",
                    "report": "review/F1: not reproduced. `python check.py` printed the latest value."}

        with mock.patch.object(common, "dispatch", side_effect=dispatch), \
                mock.patch.object(common, "dispatch_worker", side_effect=denies):
            self.to_closeout("small")
        self.assertEqual([(job.role, job.model) for job in jobs], [("finding-verifier", "gemini-4-neon")])
        self.assertIn("printed the latest value", self.prompts["fix-round-1-review-F1"])

    def test_check_again_copies_each_reviews_probes_under_its_name_only_for_claims_in_group(self) -> None:
        self.review_claims = {
            "review": [{**confirmed("F1", "The old value wins"), "source": "review", "where": "a/one.py:1"}],
            "review-2": [{**confirmed("F1", "Null value breaks"), "source": "review", "where": "a/two.py:1"}],
            "review-3": [],
        }
        original_nested = self.nested

        def nested_with_probes(run: scheme.Run, skill: str, size: str, launch: dict[str, Any]) -> dict[str, Any]:
            result = original_nested(run, skill, size, launch)
            folder = run.dir / launch["folder"]
            if launch["folder"] == "review":
                (folder / "probes" / "review").mkdir(parents=True, exist_ok=True)
                (folder / "probes" / "review" / "old.py").write_text("earlier attempt\n", encoding="utf-8")
                (folder / "probes" / "review-gemini").mkdir(parents=True, exist_ok=True)
                (folder / "probes" / "review-gemini" / "check.spec.ts").write_text("probe from review\n", encoding="utf-8")
                (folder / scheme.RUN_FILE).write_text(
                    yaml.safe_dump({"probes": {"attempt": "review-gemini", "attempts": ["review-gemini"]}}),
                    encoding="utf-8",
                )
            elif launch["folder"] in ("review-2", "review-3"):
                (folder / "probes" / "review").mkdir(parents=True, exist_ok=True)
                (folder / "probes" / "review" / "check.spec.ts").write_text(
                    f"probe from {launch['folder']}\n", encoding="utf-8"
                )
                (folder / scheme.RUN_FILE).write_text(
                    yaml.safe_dump({"probes": {"attempt": "review", "attempts": ["review"]}}),
                    encoding="utf-8",
                )
            return result

        with mock.patch.object(scheme, "nested", side_effect=nested_with_probes):
            folder = self.to_closeout("hard")

        check_calls = {name: kwargs for name, kwargs in self.checked_with.items() if name.startswith("fix-round-1-check-")}
        self.assertEqual(len(check_calls), 1)
        call_name, kwargs = next(iter(check_calls.items()))
        inputs = Path(kwargs["read_dirs"][0])
        self.assertEqual((inputs / "probes" / "review" / "review-gemini" / "check.spec.ts").read_text(encoding="utf-8"),
                         "probe from review\n")
        self.assertEqual((inputs / "probes" / "review" / "review" / "old.py").read_text(encoding="utf-8"),
                         "earlier attempt\n")
        self.assertEqual((inputs / "probes" / "review-2" / "review" / "check.spec.ts").read_text(encoding="utf-8"),
                         "probe from review-2\n")
        self.assertFalse((inputs / "probes" / "review-3").exists())
        prompt = self.prompts["fix-round-1-review-F1"]
        self.assertIn("## Probes from the review", prompt)
        self.assertIn("For `review`, the claims come from reviewer attempt `review-gemini`.", prompt)
        self.assertIn("For `review-2`, the claims come from reviewer attempt `review`.", prompt)
        self.assertIn(str(inputs / "probes" / "review" / "review-gemini" / "check.spec.ts"), prompt)
        self.assertIn(str(inputs / "probes" / "review-2" / "review" / "check.spec.ts"), prompt)
        self.assertNotIn(str(folder / "review" / "probes"), prompt)
        self.assertNotIn("review-3", prompt)
        self.assertTrue(call_name.startswith("fix-round-1-check-"))

    def test_check_again_handles_partial_copy_error_and_reports_left_out_without_copied_files(self) -> None:
        self.review_claims = {
            "review": [{**confirmed("F1", "The old value wins"), "source": "review", "where": "a/one.py:1"}],
        }
        original_nested = self.nested

        def nested_two_probes(run: scheme.Run, skill: str, size: str, launch: dict[str, Any]) -> dict[str, Any]:
            result = original_nested(run, skill, size, launch)
            if launch["folder"] == "review":
                folder = run.dir / "review"
                (folder / "probes" / "review").mkdir(parents=True, exist_ok=True)
                (folder / "probes" / "review" / "a.py").write_text("a = 1\n", encoding="utf-8")
                (folder / "probes" / "review" / "b.py").write_text("b = 2\n", encoding="utf-8")
                (folder / scheme.RUN_FILE).write_text(
                    yaml.safe_dump({"probes": {"attempt": "review"}}), encoding="utf-8"
                )
            return result

        real_copy = verification.shutil.copyfile

        def fail_b(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
            if Path(src).name == "b.py":
                raise OSError("disk error")
            return real_copy(src, dst, *args, **kwargs)

        with mock.patch.object(scheme, "nested", side_effect=nested_two_probes), \
                mock.patch.object(verification.shutil, "copyfile", side_effect=fail_b):
            folder = self.to_closeout("small")

        check_calls = {name: kwargs for name, kwargs in self.checked_with.items() if name.startswith("fix-round-1-check-")}
        self.assertEqual(len(check_calls), 1)
        _call_name, kwargs = next(iter(check_calls.items()))
        self.assertIn("read_dirs", kwargs)
        inputs = Path(kwargs["read_dirs"][0])
        self.assertTrue((inputs / "probes" / "review" / "review" / "a.py").is_file())
        prompt = self.prompts["fix-round-1-review-F1"]
        self.assertIn(str(inputs / "probes" / "review" / "review" / "a.py"), prompt)
        self.assertIn("1 file was left out", prompt)
        warnings = scheme.open_run(folder).data.get("warnings") or []
        self.assertTrue(any("disk error" in w for w in warnings), warnings)

        # When no probe file was copied (e.g. only a 3 MB file or skipped folder), still report left-out info without read_dirs.
        self.prompts.clear()
        self.checked_with.clear()
        self.events.clear()

        def nested_only_skipped(run: scheme.Run, skill: str, size: str, launch: dict[str, Any]) -> dict[str, Any]:
            result = original_nested(run, skill, size, launch)
            if launch["folder"] == "review":
                folder = run.dir / "review"
                (folder / scheme.RUN_FILE).write_text(
                    yaml.safe_dump({"probes": {
                        "attempt": "review",
                        "skipped": {"review": 1},
                        "skipped_dirs": {"review": ["build"]},
                    }}),
                    encoding="utf-8",
                )
            return result

        with mock.patch.object(scheme, "nested", side_effect=nested_only_skipped):
            self.to_closeout("standard")

        check_calls2 = {name: kwargs for name, kwargs in self.checked_with.items() if name.startswith("fix-round-1-check-")}
        self.assertEqual(len(check_calls2), 1)
        _call_name2, kwargs2 = next(iter(check_calls2.items()))
        self.assertNotIn("read_dirs", kwargs2)
        prompt2 = self.prompts["fix-round-1-review-F1"]
        self.assertIn("## Probes from the review", prompt2)
        self.assertIn("1 file was left out", prompt2)
        self.assertIn("Folder skipped by name: `build`.", prompt2)

    def test_an_open_finding_gets_a_second_round_with_reviews_of_its_own(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        self.recheck_verdicts = {"fix-round-1-review-F1": "confirmed"}
        folder = self.to_closeout("small")
        self.assertEqual([event for event in self.events if event.startswith("worker:fix")], ["worker:fix", "worker:fix-2"])
        self.assertIn("Checked again after the last fix: confirmed. rerun", self.prompts["fix-2"])
        self.assertIn("dispatch:fix-round-2-review-F1", self.events)
        rounds = [Path(self.launches[f"fix-round-{number}-review-1"]["options"]["request_file"]).read_text()
                  for number in (1, 2)]
        self.assertNotEqual(*rounds)
        # The second review sees both fixes: it starts from the head the reviews of the change saw.
        self.assertEqual(self.launches["fix-round-2-review-2"]["options"]["base"], self.record(folder, "review")["head_sha"])

    def test_a_defect_the_fix_brought_gets_a_second_round_and_its_own_check(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")],
                              "fix-round-1-review-2": [confirmed("F1", "The fix drops the first save"),
                                                       {**confirmed("F2", "A label is off"), "severity": "P3"}]}
        self.recheck_verdicts = {"left-fix-round-1-review-2-F2": "confirmed"}
        folder = self.to_closeout("small")
        self.assertIn("fix-round-1-review-2/F1: The fix drops the first save", self.prompts["fix-2"])
        self.assertNotIn("The old value wins", self.prompts["fix-2"])
        self.assertIn("dispatch:fix-round-2-fix-round-1-review-2-F1", self.events)
        self.assertIn("dispatch:fix-round-2-review-F1", self.events)
        self.assertIn("fix-round-1-review-2/F2", (folder / develop_fix.NOT_FIXED_FILE).read_text(encoding="utf-8"))

    def test_what_is_open_after_the_third_push_stops_the_run(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins"),
                                         {**confirmed("F2", "A label is off"), "severity": "P3"}]}
        self.recheck_verdicts = {f"fix-round-{number}-review-F1": "confirmed" for number in (1, 2, 3)}
        folder, question = self.to_stop()
        self.assertIn("Open after 3 pushes of code", question)
        self.assertIn("review/F1 [P1] The old value wins: confirmed", question)
        self.assertIn("- `review/F2` P3 A label is off (app.py:1)", (folder / scheme.REPORT_FILE).read_text(encoding="utf-8"))
        self.assertNotIn("worker:fix-4", self.events)
        # The answer is heard first by the check, which may close the finding with it.
        self.recheck_verdicts = {}
        self.assertEqual(self.answer(folder, "F1 is fine as it is"), scheme.EXIT_DONE)
        self.assertIn("F1 is fine as it is", self.prompts["fix-round-3-review-F1"])
        self.assertNotIn("worker:fix-4", self.events)

    def test_the_report_of_a_stop_counts_a_finding_that_a_later_fix_broke_again(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins"), confirmed("F2", "A label is off")]}
        self.recheck_verdicts = {f"fix-round-{number}": "confirmed"
                                 for number in ("1-review-F2", "2-review-F1", "3-review-F1")}
        folder, _ = self.to_stop()
        self.assertEqual([row["id"] for row in develop_fix.open_at_stop(scheme.open_run(folder))], ["review/F1"])

    def test_an_answer_to_leave_a_finding_does_not_close_it_in_its_last_check(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins"),
                                         {**confirmed("F2", "No test for the save"), "kind": "test"}]}
        self.recheck_verdicts = {"fix-round-1-review-F1": "could_not_check"}
        folder, _ = self.to_stop()
        self.recheck_verdicts = {"left-review-F2": "confirmed"}
        self.assertEqual(self.answer(folder, "fix F1, leave review/F2"), scheme.EXIT_DONE)
        self.assertIn("an answer of the developer to leave one does not close it", self.prompts["left-review-F2"])

    def test_an_answer_that_does_not_close_the_finding_gets_one_more_fix(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        self.recheck_verdicts = {"fix-round-1-review-F1": "could_not_check"}
        folder, question = self.to_stop()
        self.assertIn("could_not_check", question)
        self.assertNotIn("worker:fix-2", self.events)
        self.recheck_verdicts = {"fix-round-1-review-F1": "confirmed"}
        self.assertEqual(self.answer(folder, "keep the value in app.py"), scheme.EXIT_DONE)
        self.assertIn("keep the value in app.py", self.prompts["fix-2"])
        self.assertIn("gh:pr create", self.events)

    def test_a_continued_round_does_not_ask_the_worker_or_the_reviews_twice(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        self.recheck_verdicts = {"fix-round-1-review-F1": "confirmed"}
        real, failed = develop_work.verify_until_green, []

        def verify(run: scheme.Run, label: str) -> list[dict[str, Any]]:
            if label == "fix-2-verify" and not failed:
                failed.append(label)
                raise common.Stop("the machine is out of disk")
            return real(run, label)

        with patch_work("verify_until_green", side_effect=verify):
            folder, _ = self.to_stop()
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertEqual(self.events.count("worker:fix-2"), 1)
        self.assertEqual(self.events.count("nested:fix-round-1-review-1:small:gemini"), 1)
        self.assertEqual(self.events.count("nested:fix-round-2-review-1:small:gemini"), 1)

    def test_a_fix_of_red_checks_is_pushed_and_then_reviewed(self) -> None:
        self.checks_answers = [[{"name": "ci", "bucket": "fail", "state": "FAILURE"}]]
        self.review_claims = {"fix-round-2-review-1": [confirmed("F1", "The green value is wrong")]}
        original, pushed = self.nested, []

        def nested(run: scheme.Run, skill: str, size: str, launch: dict[str, Any]) -> dict[str, Any]:
            if launch["folder"].startswith("fix-round"):
                pushed.append(git(self.temp / "origin.git", "show", "fix/latest:app.py"))
            return original(run, skill, size, launch)

        with mock.patch.object(scheme, "nested", side_effect=nested):
            folder = self.to_closeout("small")
        self.assertEqual(pushed, ["VALUE = 'fix-2'\n"] * 2 + ["VALUE = 'fix-3'\n"] * 2)
        self.assertIn("ci: FAILURE", (folder / "fix-round-2-request.md").read_text(encoding="utf-8"))
        self.assertIn("The green value is wrong", self.prompts["fix-3"])

    def test_the_answer_about_an_undecided_check_closes_it_without_another_push(self) -> None:
        self.checks_answers = [[{"name": "ci", "bucket": "fail", "state": "FAILURE"}]]
        self.review_claims = {"fix-round-2-review-1": [confirmed("F1", "The green value is wrong")]}
        self.recheck_verdicts = {"fix-round-3-fix-round-2-review-1-F1": "could_not_check"}
        folder, _ = self.to_stop()
        self.recheck_verdicts = {}
        self.assertEqual(self.answer(folder, "it is fine"), scheme.EXIT_DONE)
        self.assertEqual((self.events.count("worker:fix-2"), self.events.count("worker:fix-3")), (1, 1))
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:app.py"), "VALUE = 'fix-3'\n")

    def test_a_resolved_conflict_in_production_code_is_reviewed_against_the_target_before_the_push(self) -> None:
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            work = Path(kwargs["read_dirs"][0]) / steps_develop.WORK_DIR
            if name == "sync-conflicts":
                (work / "app.py").write_text("VALUE = 'both'\n", encoding="utf-8")
            result = original(jobs_dir, job, name, prompt, **kwargs)
            if name == "implement":
                (work / "app.py").write_text("VALUE = 'ours'\n", encoding="utf-8")
                self.push_elsewhere("app.py", branch="main")
            return result

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            folder = self.to_closeout("small")
        self.assertIn("worker:sync-conflicts", self.events)
        launch = self.launches["sync-fix-1-round-1-review-1"]
        self.assertEqual(launch["options"]["base"], git(self.temp / "origin.git", "rev-parse", "main").strip())
        self.assertLess(self.events.index("nested:sync-fix-1-round-1-review-1:small:gemini"), self.events.index("gh:pr create"))
        self.assertIn("changed these files by hand to finish the merge: app.py", (folder / "sync-fix-1-round-1-request.md").read_text())

    def test_a_sync_without_conflicts_is_not_reviewed(self) -> None:
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "implement":
                self.push_elsewhere("target.txt", branch="main")
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            folder = self.to_closeout("small")
        self.assertTrue((folder / "sync-verify.md").is_file())
        self.assertEqual(sorted(self.launches), ["review", "review-2"])

    def test_a_finding_of_the_first_round_of_a_red_fix_is_checked_when_the_second_leaves_nothing_to_review(self) -> None:
        self.checks_answers = [[{"name": "ci", "bucket": "fail", "state": "FAILURE"}]]
        self.review_claims = {"fix-round-2-review-1": [confirmed("F1", "The green value is wrong")]}
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            result = original(jobs_dir, job, name, prompt, **kwargs)
            if name == "fix-3":
                # The second fix takes the first one back, so the fix as a whole changes nothing.
                (Path(kwargs["read_dirs"][0]) / steps_develop.WORK_DIR / "app.py").write_text("VALUE = 'old'\n")
            return result

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            self.to_closeout("small")
        self.assertIn("dispatch:fix-round-3-fix-round-2-review-1-F1", self.events)

    def test_a_cut_found_in_the_review_of_a_fix_goes_into_the_next_round(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")], "fix-round-1-review-1": [
            {**confirmed("F1", "The helper is not needed"), "kind": "simpler", "severity": "P3"}]}
        folder = self.to_closeout("small")
        self.assertIn("fix-round-1-review-1/F1: The helper is not needed", self.prompts["fix-2"])
        self.assertEqual((folder / develop_fix.NOT_FIXED_FILE).read_text(encoding="utf-8"), "[]\n")

    def test_only_cuts_open_at_the_limit_of_pushes_stop_no_run(self) -> None:
        cut = {**confirmed("F1", "The helper is not needed"), "kind": "simpler", "severity": "P3"}
        defect = {**confirmed("F2", "The old value wins"), "severity": "P2"}
        self.review_claims = {"review": [cut]}
        self.recheck_verdicts = {f"fix-round-{number}-review-F{claim}": "confirmed"
                                 for number in (1, 2, 3) for claim in (1, 2)}
        folder = self.to_closeout("small")
        self.assertIn("gh:pr create", self.events)
        self.assertEqual(develop_work.state_of(scheme.open_run(folder))["pushes"], develop_final.MAX_PUSHES)
        rows = yaml.safe_load((folder / develop_fix.NOT_FIXED_FILE).read_text(encoding="utf-8"))
        self.assertEqual([(row["id"], row["why"]) for row in rows],
                         [("review/F1", "a cut still open at the limit of 3 pushes of code")])
        # The cut was checked on this head a moment ago: it is not asked again.
        self.assertFalse([event for event in self.events if event.startswith("dispatch:left-")])
        # A run that stops later counts it once.
        self.assertEqual([row["id"] for row in develop_fix.open_at_stop(scheme.open_run(folder))], ["review/F1"])

        # A defect open beside it stops the run, as before.
        self.temp, self.pr = self.temp / "with-a-defect", None
        self.review_claims = {"review": [cut, defect]}
        _, question = self.to_stop(branch="fix/with-a-defect")
        self.assertIn("Open after 3 pushes of code", question)

        # A cut its check cannot decide stops no run either.
        self.temp, self.pr = self.temp / "undecided", None
        self.review_claims = {"review": [cut]}
        self.recheck_verdicts = {"fix-round-1-review-F1": "could_not_check"}
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, branch="fix/undecided")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        rows = yaml.safe_load((folder / develop_fix.NOT_FIXED_FILE).read_text(encoding="utf-8"))
        self.assertEqual([row["why"] for row in rows], ["a cut that its check could not decide (could_not_check)"])

    def test_a_finding_left_before_a_later_fix_is_listed_only_while_it_holds(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")], "fix-round-1-review-1": [
            confirmed("F1", "The fix drops the first save"), {**confirmed("F2", "No test for it"), "kind": "test"}]}
        original = self.dispatch

        def unfinished(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name.startswith("left-"):
                return {"code": 0, "job": name, "role": job.role, "execution_status": "completed", "output": "fine"}
            return original(jobs_dir, job, name, prompt, **kwargs)

        # What the last check says of the finding: closed by the later fix, or nothing, because it did not finish.
        for name, dispatch, listed in (("closed", original, []), ("unfinished", unfinished, ["fix-round-1-review-1/F2"])):
            with self.subTest(name):
                self.temp, self.pr = self.temp / name, None
                self.events.clear()
                with mock.patch.object(common, "dispatch", side_effect=dispatch):
                    folder = self.create("small")
                    self.drive(folder)
                    self.contract(folder, branch=f"fix/{name}")
                    code, printed = self.drive(folder)
                self.assertEqual(code, scheme.EXIT_DONE, printed)
                self.assertIn("## Step closeout", printed)
                rows = yaml.safe_load((folder / develop_fix.NOT_FIXED_FILE).read_text(encoding="utf-8"))
                self.assertEqual([row["id"] for row in rows], listed)
                self.assertNotIn("worker:fix-3", self.events)

    def test_only_cuts_open_after_the_rounds_of_a_merge_do_not_stop_the_push(self) -> None:
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            work = Path(kwargs["read_dirs"][0]) / steps_develop.WORK_DIR
            if name == "sync-conflicts":
                (work / "app.py").write_text("VALUE = 'both'\n", encoding="utf-8")
            result = original(jobs_dir, job, name, prompt, **kwargs)
            if name == "implement":
                (work / "app.py").write_text("VALUE = 'ours'\n", encoding="utf-8")
                self.push_elsewhere("app.py", branch="main")
            return result

        cut = {**confirmed("F1", "The helper is not needed"), "kind": "simpler", "severity": "P3"}
        self.recheck_verdicts = {f"sync-fix-1-round-{number}-sync-fix-1-round-1-review-1-F{claim}": "confirmed"
                                 for number in (2, 3) for claim in (1, 2)}
        self.review_claims = {"sync-fix-1-round-1-review-1": [cut]}
        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            folder = self.to_closeout("small")
        self.assertIn("gh:pr create", self.events)
        rows = yaml.safe_load((folder / develop_fix.NOT_FIXED_FILE).read_text(encoding="utf-8"))
        self.assertEqual([row["why"] for row in rows],
                         ["a cut still open at the limit of 2 rounds of fix and check before the push of a merge"])

        self.doCleanups()
        self.setUp()
        original = self.worker
        self.recheck_verdicts = {f"sync-fix-1-round-{number}-sync-fix-1-round-1-review-1-F{claim}": "confirmed"
                                 for number in (2, 3) for claim in (1, 2)}
        self.review_claims = {"sync-fix-1-round-1-review-1": [cut, {**confirmed("F2", "Lost"), "severity": "P2"}]}
        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            _, question = self.to_stop()
        self.assertIn("open after 2 rounds of fix and check, so nothing was pushed", question)

    def test_a_verdict_without_evidence_leaves_the_finding_open(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        for output in ({"verdict": "did_not_hold_up", "evidence": "  "}, {"verdict": "fixed", "evidence": "rerun"}, "fine"):
            with self.subTest(output=output):
                self.events.clear()
                self.temp = self.temp / "next"
                answer = {"code": 0, "job": "check", "role": "finding-verifier", "execution_status": "completed", "output": output}
                with mock.patch.object(common, "dispatch", return_value=answer):
                    _, question = self.to_stop(branch=f"fix/{len(str(output))}")
                self.assertIn("the check of the fix did not finish: no vendor is left to check review/F1", question)
                self.assertNotIn("worker:fix-2", self.events)

    def test_a_check_of_a_fix_whose_vendor_hits_its_limit_is_made_by_another(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        original, vendors = self.dispatch, []

        def dispatch(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            vendors.append(job.vendor)
            if job.vendor == "gemini":
                return {"code": 3, "job": name, "execution_status": "failed", "error": {"message": "You've hit your usage limit."}}
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch", side_effect=dispatch):
            folder = self.to_closeout("small")
        self.assertEqual(vendors, ["gemini", "codex"])
        self.assertTrue(any("The check of the findings ran on Codex, because Antigravity did not finish it" in mark
                            for mark in scheme.open_run(folder).data["marks"]))

    def test_only_a_path_that_is_certainly_a_test_is_one(self) -> None:
        for path in ("src/test-connection.service.ts", "src/openapi-spec.ts", "src/spec/openapi.ts", "app/test.service.ts",
                     "src/app/tests-list/tests-list.component.ts", "lib/latest.py", "test-connection/index.ts", "spec.yaml",
                     "src/test_connection/api.ts", "config/test.json", "connectors/test_connection.py", "src/main/java/io/ConnectionTest.java", "app/tests/list.tsx"):
            self.assertTrue(develop_fix.is_production(path), path)
        for path in ("src/a.spec.ts", "src/a.test.tsx", "tests/test_app.py", "lib/tests/test_app.py", "lib/test/app_test.py", "pkg/a_test.go",
                     "back/src/test/java/io/A.java", "web/__tests__/a.js", "tests/data.json",
                     "spec/models/user_spec.rb", "conftest.py", "a/__snapshots__/a.snap", "front/e2e/login.e2e-spec.ts"):
            self.assertFalse(develop_fix.is_production(path), path)

    def test_a_fix_of_a_production_file_named_like_a_test_is_reviewed(self) -> None:
        self.fix_file = "test-connection.service.ts"
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        self.to_closeout("small", owned_paths=["app.py", "value.txt", self.fix_file])
        self.assertIn("nested:fix-round-1-review-1:small:gemini", self.events)

    def resolves_to_the_target(self, *, keeps_value: bool = True) -> Any:
        """A worker whose change of app.py is lost when it resolves a conflict with the target branch."""
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            work = Path(kwargs["read_dirs"][0]) / steps_develop.WORK_DIR
            if name == "sync-conflicts":
                (work / "app.py").write_text("from someone else\n", encoding="utf-8")
            result = original(jobs_dir, job, name, prompt, **kwargs)
            if name == "implement":
                (work / "app.py").write_text("VALUE = 'ours'\n", encoding="utf-8")
                (work / "value.txt").write_text("bad\n", encoding="utf-8")
                if keeps_value:
                    (work / "app_test.py").write_text("assert True\n", encoding="utf-8")
                self.push_elsewhere("app.py", branch="main")
            return result

        return mock.patch.object(common, "dispatch_worker", side_effect=worker)

    def test_a_conflict_resolved_to_the_targets_version_is_reviewed_against_what_the_branch_held(self) -> None:
        with self.resolves_to_the_target():
            folder = self.to_closeout("small", owned_paths=["app.py", "value.txt", "app_test.py"],
                                      verify=[{"name": "ok", "cwd": ".", "argv": [sys.executable, "-c", "pass"]}])
        self.assertIn("nested:sync-fix-1-round-1-review-1:small:gemini", self.events)
        held = self.record(folder, "review")["head_sha"]
        request = (folder / "sync-fix-1-round-1-request.md").read_text(encoding="utf-8")
        self.assertRegex(request, rf"git diff [0-9a-f]{{40}} {held} -- app\.py")
        self.assertIn("See what the branch held before the merge", request)
        self.assertEqual(self.launches["sync-fix-1-round-1-review-1"]["options"]["before_merge"], held)

    def test_a_production_edit_the_worker_made_beside_the_conflict_is_reviewed(self) -> None:
        for turn in ("sync-conflicts", "sync-conflicts-hooks"):
            with self.subTest(turn=turn):
                folder = self.to_closeout("small", owned_paths=["app.py", "value.txt", "app.test.js"])
                run, work, held = scheme.open_run(folder), folder / steps_develop.WORK_DIR, None
                (work / "app.test.js").write_text("ours\n", encoding="utf-8")
                git(work, "add", "app.test.js")
                git(work, "commit", "-qm", "a test")
                held = git(work, "rev-parse", "HEAD").strip()
                self.push_elsewhere("app.test.js", branch="main")
                if turn.endswith("hooks"):
                    hook = Path(git(work, "rev-parse", "--path-format=absolute", "--git-path", "hooks").strip()) / "commit-msg"
                    hook.parent.mkdir(exist_ok=True)
                    hook.write_text("#!/bin/sh\ngrep -q repaired app.py\n", encoding="utf-8")
                    hook.chmod(0o755)
                original = self.worker

                def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
                    if name == "sync-conflicts":
                        (work / "app.test.js").write_text("both\n", encoding="utf-8")
                    if name == turn:
                        (work / "app.py").write_text("VALUE = 'repaired'\n", encoding="utf-8")
                    return original(jobs_dir, job, name, prompt, **kwargs)

                with mock.patch.object(common, "dispatch_worker", side_effect=worker):
                    steps_develop._sync(run, "the base moved")
                launch = self.launches["sync-fix-1-round-1-review-1"]
                self.assertEqual(launch["options"]["before_merge"], held)
                self.assertIn("app.py", Path(launch["options"]["request_file"]).read_text(encoding="utf-8").partition("finish the merge")[2][:60])
            self.doCleanups()
            self.setUp()

    def test_a_resolution_whose_check_a_stop_left_out_is_checked_before_the_push(self) -> None:
        folder = self.to_closeout("small")
        run, work = scheme.open_run(folder), folder / steps_develop.WORK_DIR
        develop_work.state_of(run).pop("pushed")
        (work / "app.py").write_text("VALUE = 'ours'\n", encoding="utf-8")
        git(work, "commit", "-qam", "ours")
        self.push_elsewhere("app.py", branch="main")
        with mock.patch.object(develop_work, "_finish_merge", side_effect=common.Stop("the hooks refuse")), \
                self.assertRaises(common.Stop):
            steps_develop.push(run, None)
        (work / "app.py").write_text("VALUE = 'both'\n", encoding="utf-8")
        # The merge is finished, and then the fetch of the target fails.
        git(work, "remote", "set-url", "origin", str(self.temp / "gone.git"))
        with self.assertRaisesRegex(common.Stop, "git fetch of origin/main failed"):
            steps_develop.push(scheme.open_run(folder), None)
        git(work, "remote", "set-url", "origin", str(self.temp / "origin.git"))
        self.assertFalse(develop_work.merging(work))
        run = scheme.open_run(folder)
        with self.assertRaisesRegex(common.StepFailed, "is not checked yet"):
            steps_develop._push(run)
        steps_develop.push(run, None)
        self.assertIn("nested:sync-fix-1-round-1-review-1:small:gemini", self.events)
        self.assertFalse(develop_work.merge_owed(run, work))
        self.assertEqual(git(self.temp / "origin.git", "rev-parse", "fix/latest"), git(work, "rev-parse", "HEAD"))

    def test_a_conflict_whose_resolution_leaves_nothing_of_the_change_stops_the_run(self) -> None:
        with self.resolves_to_the_target(keeps_value=False):
            _, question = self.to_stop(verify=[{"name": "ok", "cwd": ".", "argv": [sys.executable, "-c", "pass"]}])
        self.assertIn("nothing of the change is left", question)

    def test_the_report_names_what_was_not_fixed_in_its_own_place(self) -> None:
        self.review_claims = {"review": [{**confirmed("F2", "A label is off"), "severity": "P2", "kind": "test"},
                                         {**confirmed("F3", "A name is off"), "severity": "P3"}]}
        folder = self.to_closeout("small")
        line, first, second = ("open: 1 P2 (1 test), 1 P3 (1 defect)", "`review/F2` P2 A label is off (app.py:1)",
                               "`review/F3` P3 A name is off (app.py:1)")
        self.assertIn(line, (folder / develop_fix.FINAL_REVIEW_FILE).read_text(encoding="utf-8"))

        def refused(report: str) -> str:
            (folder / scheme.REPORT_FILE).write_text(report, encoding="utf-8")
            _, printed = self.drive(folder)
            self.assertNotEqual(self.status(folder), "completed")
            return printed.rpartition("The last attempt was refused: ")[2].partition("\n")[0]

        for report in (REPORT.replace("### Details\n\nnone", "### Details\n\nThe review found review/F2 and review/F3."),
                       reviewed(line).replace("### State\n\nnone", f"### State\n\n- {first}\n- {second}")):
            self.assertIn("leaves out findings that were not fixed: review/F2, review/F3", refused(report))
        # No severity, no title, and both on the entry of another finding.
        for entries in (("`review/F2` A label is off", second), ("`review/F2` P2", second),
                        ("`review/F2`", f"{second}, and P2 A label is off")):
            self.assertIn("leaves out findings that were not fixed: review/F2;", refused(reviewed(line, *entries)))
        for verdict in ("clean", "чисто", f"{line}, ready to merge"):
            self.assertIn(f"the run's own line and nothing else: `- **Verdict:** {line}`",
                          refused(reviewed(verdict, first, second)))
        (folder / scheme.REPORT_FILE).write_text(
            reviewed(line, "`review/F2` P2 *a label*\n    is off: тесты без тебя не чинятся", second), encoding="utf-8")
        self.drive(folder)
        self.assertEqual(self.status(folder), "completed")

    def test_every_turn_carries_the_task_for_a_worker_session_that_starts_fresh(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        original, tasks = self.worker, {}

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            tasks[name] = kwargs["session_task"]
            return original(jobs_dir, job, name, prompt, **kwargs)

        folder = self.create("small", "ABC-12")
        shot = folder.resolve() / "bug.png"
        shot.write_bytes(b"png")
        self.drive(folder)
        self.contract(folder, media=["bug.png"])
        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            _, printed = self.drive(folder)
        self.assertIn("## Step closeout", printed)
        for words in ("A second save is lost.\n\nAda: also on slow networks.", "- the latest value wins", develop_work.SCOPE_CHANGES,
                      (folder / steps_develop.CONTRACT_FILE).read_text(encoding="utf-8").strip(), develop_fix.REMARKS_RULE,
                      f"## Ticket media\n\nOpen each file and match it.\n\n- {shot}"):
            self.assertIn(words, tasks["fix"])
        # The same packet, whole, that the first session had.
        first, fresh = (re.sub(r"UNTRUSTED-\w+", "UNTRUSTED", text) for text in (self.prompts["implement"], tasks["fix"]))
        self.assertTrue(fresh.startswith(first.strip()))
        # The packet of the first turn already holds the task.
        self.assertEqual(tasks["implement"], "")

    def test_a_promoted_draft_starts_a_new_worker_session_and_sets_its_worktree_up_again(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder = self.to_closeout("draft", setup=[sys.executable, "-c", "pass"])
        (folder / scheme.REPORT_FILE).write_text(REPORT, encoding="utf-8")
        self.drive(folder)
        (folder / develop_work.SETUP_FILE).unlink()
        self.push_elsewhere("target.txt", branch="main")
        run = scheme.open_run(folder)
        scheme.promote(run, "standard")
        run.save()
        original, resumed = self.worker, []

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            resumed.append((name, kwargs["resume_job"]))
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertEqual(resumed, [("fix", None)])
        self.assertTrue((folder / develop_work.SETUP_FILE).is_file())
        self.assertIn("target.txt", git(self.temp / "origin.git", "ls-tree", "--name-only", "fix/latest").split())

    def test_the_checks_of_the_old_head_are_not_read_right_after_a_fix_is_pushed(self) -> None:
        red = [{"name": "ci", "bucket": "fail", "state": "FAILURE"}]
        self.checks_answers = [red, red, red]
        # GitHub shows the checks of the pushed head only after the usual wait.
        with mock.patch.object(steps_develop, "sleep", side_effect=lambda _seconds: self.checks_answers.clear()):
            self.to_closeout("small")
        self.assertNotIn("worker:fix-3", self.events)

    def test_a_merge_left_open_is_reviewed_before_a_fix_of_red_checks_is_pushed(self) -> None:
        folder = self.to_closeout("small")
        run, work = scheme.open_run(folder), folder / steps_develop.WORK_DIR
        (work / "app.py").write_text("VALUE = 'ours'\n", encoding="utf-8")
        git(work, "commit", "-qam", "ours")
        self.push_elsewhere("app.py", branch="main")
        with mock.patch.object(develop_work, "_finish_merge", side_effect=common.Stop("the hooks refuse")), \
                self.assertRaises(common.Stop):
            steps_develop._sync(run, "the base moved")
        (work / "app.py").write_text("VALUE = 'both'\n", encoding="utf-8")
        steps_develop._finish_merge_left_open(scheme.open_run(folder))
        self.assertIn("nested:sync-fix-1-round-1-review-1:small:gemini", self.events)
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:app.py"), "VALUE = 'old'\n")

    def chat_decision(self, folder: Path, text: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = scheme.main("develop-task", ["next", str(folder), "--chat-decision", text])
        return code, out.getvalue() + err.getvalue()

    def test_fix_stop_with_confirmed_p1_refuses_chat_decision(self) -> None:
        # Path of run 2026-12-23-develop-task-uib-7044-91bfcb: fix stops with replan_required while fix.md has a confirmed P1.
        self.review_claims = {"review-2": [confirmed("F1", "Unescaped badge text injects HTML")]}
        original = self.worker

        def stop_on_fix(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "fix":
                return {"code": 3, "job": "job-fix", "role": job.role, "execution_status": "blocked",
                        "summary": "replan_required", "report": "Escaping needs a new template helper."}
            return original(jobs_dir, job, name, prompt, **kwargs)

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        with mock.patch.object(common, "dispatch_worker", side_effect=stop_on_fix):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("(defect P1)", (folder / "fix.md").read_text(encoding="utf-8"))
        code, output = self.chat_decision(folder, "Use the helper from utils.")
        self.assertEqual(code, 2)
        self.assertIn("--answer", output)
        self.assertEqual(scheme.open_run(folder).data.get("answers") or [], [])

    def test_chat_decision_allowed_on_implement_replan_goes_to_notes_not_decisions_and_never_dismisses_in_recheck(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        original, stopped = self.worker, []

        def stop_once(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "implement" and not stopped:
                stopped.append(True)
                return {"code": 3, "job": "job-implement", "role": job.role, "execution_status": "blocked",
                        "summary": "replan_required", "report": "Pre-v17 models regenerate stepId on load."}
            return original(jobs_dir, job, name, prompt, **kwargs)

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        with mock.patch.object(common, "dispatch_worker", side_effect=stop_once):
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
            code, output = self.chat_decision(folder, "Option A: fallback to workflow.id for pre-v17 models.")
        self.assertEqual(code, scheme.EXIT_DONE, output)
        self.assertIn("## Step closeout", output)
        self.assertIn("## Decisions taken by the chat without asking the developer", self.prompts["implement"])
        self.assertNotIn("## The developer's answers", self.prompts["implement"])
        launch_opts = self.launches["review"]["options"]
        self.assertIsNone(launch_opts["decisions_file"])
        self.assertIsNotNone(launch_opts["notes_file"])
        self.assertIn("Option A: fallback to workflow.id", Path(launch_opts["notes_file"]).read_text(encoding="utf-8"))
        recheck = self.prompts["fix-round-1-review-F1"]
        self.assertNotIn("If the developer's answer resolves or dismisses a claim", recheck)
        self.assertIn("never use them to dismiss a confirmed finding", recheck)
        (folder / scheme.REPORT_FILE).write_text(REPORT, encoding="utf-8")
        _, refused = self.drive(folder)
        self.assertIn("Decided without you", refused)
        (folder / scheme.REPORT_FILE).write_text(
            REPORT.replace("### Needs from you\n\nnone",
                           "### Needs from you\n\n- Decided without you: Option A: fallback to workflow.id for pre-v17 models."),
            encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertEqual(self.status(folder), "completed")

    def test_chat_decision_followed_by_changed_scope_stops_and_names_the_change(self) -> None:
        original, stopped = self.worker, []

        def stop_once(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "implement" and not stopped:
                stopped.append(True)
                return {"code": 3, "job": "job-implement", "role": job.role, "execution_status": "blocked",
                        "summary": "replan_required", "report": "Need clarification."}
            return original(jobs_dir, job, name, prompt, **kwargs)

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        with mock.patch.object(common, "dispatch_worker", side_effect=stop_once):
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
            scope_path = folder / steps_develop.SCOPE_FILE
            scope_path.write_text(scope_path.read_text(encoding="utf-8") + "\n- R11: backticks not supported\n",
                                  encoding="utf-8")
            code, _ = self.chat_decision(folder, "Use fallback without changing requirements.")
        self.assertEqual(code, scheme.EXIT_STOP)
        question = scheme.open_run(folder).data["question"]
        self.assertIn("scope.md changed without the developer's approval", question)
        self.assertIn("R11: backticks not supported", question)
        self.assertEqual(self.answer(folder, "approve-scope: Approved the R11 scope edit."), scheme.EXIT_DONE)
        # Editing scope.md later, after a chat decision is already on record, also stops with a diff.
        scope_path.write_text(scope_path.read_text(encoding="utf-8") + "\n- R12: silently dropped\n", encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("R12: silently dropped", scheme.open_run(folder).data["question"])

    def test_chat_decision_is_refused_on_final_check_stop_and_never_unlocks_push(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        self.recheck_verdicts = {f"fix-round-{n}-review-F1": "confirmed" for n in (1, 2, 3)}
        folder, _ = self.to_stop()
        code, output = self.chat_decision(folder, "Use the helper from utils.")
        self.assertEqual(code, 2)
        self.assertIn("--answer", output)
        run = scheme.open_run(folder)
        self.assertFalse(develop_final.may_push(run))
        run.data.setdefault("answers", []).append({"question": "q", "answer": "chat says push", "by": common.ANSWER_BY_CHAT})
        run.save()
        self.assertFalse(develop_final.may_push(scheme.open_run(folder)))

    def test_chat_decision_trying_to_dismiss_p0_p2_finding_is_refused_anywhere(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        run = scheme.open_run(folder)
        # No findings yet: bare "P1" + "skips" must NOT be refused.
        steps_develop.check_chat_decision(run, "the hook no longer skips lint and the P1 fix is kept")
        # Add a real confirmed P1 finding with a grouped duplicate (also_ids).
        review_dir = folder / "review"
        review_dir.mkdir(exist_ok=True)
        (review_dir / steps_review.FINDINGS_FILE).write_text(yaml.safe_dump({"claims": [
            confirmed("F1", "The old value wins"),
            {**confirmed("F2", "Same bug in recording"), "same_as": "F1"},
        ]}), encoding="utf-8")
        develop_work.state_of(run)["reviews"] = ["review"]
        run.save()
        run = scheme.open_run(folder)
        with self.assertRaisesRegex(scheme.SchemeError, "--answer"):
            steps_develop.check_chat_decision(run, "Skip F1 as out of scope.")
        with self.assertRaisesRegex(scheme.SchemeError, "--answer"):
            steps_develop.check_chat_decision(run, "Waive review/F2 for follow-up.")
        with self.assertRaisesRegex(scheme.SchemeError, "--answer"):
            steps_develop.check_chat_decision(run, "Leave F2 unfixed.")
        # Still allows unrelated text that mentions P1 without naming any confirmed finding id.
        steps_develop.check_chat_decision(run, "the hook no longer skips lint and the P1 fix is kept")
        # Fix step ending as failed or stopped with confirmed P1 also refuses neutral chat decisions.
        fix_index, fix_step = next((i, s) for i, s in enumerate(run.scheme.steps) if s.name == "fix")
        for status in ("failed", "stopped"):
            with self.subTest(fix_status=status):
                scheme._write_record(run, fix_index, fix_step, {"status": status})
                with self.assertRaisesRegex(scheme.SchemeError, "--answer"):
                    steps_develop.check_chat_decision(scheme.open_run(folder), "Use the helper from utils.")

    def test_scope_step_refusal_applies_only_while_scope_is_missing_or_invalid(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        # Question written while scope.md is missing: both scope and contract become needs_user_input.
        (folder / scheme.QUESTION_FILE).write_text("Need gh auth.\n", encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        code, output = self.chat_decision(folder, "Logged gh in.")
        self.assertEqual(code, 2)
        self.assertIn("stopped scope step", output)
        # Now scope.md is complete and valid, while contract stopped on a question.
        self.scope(folder)
        steps_develop.check_chat_decision(scheme.open_run(folder), "Logged gh in.")

    def test_inner_brainstorm_decisions_are_carried_into_develop_report(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.scope(folder)
        inner_dir = folder / steps_develop.BRAINSTORM_DIR
        (inner_dir / scheme.RUN_FILE).write_text(yaml.safe_dump({
            "kind": scheme.RUN_KIND, "status": "completed",
            "answers": [{"question": "Tooling?", "answer": "Repaired missing tool file.", "by": common.ANSWER_BY_CHAT}],
        }), encoding="utf-8")
        (inner_dir / "approve.yaml").write_text(yaml.safe_dump({
            "holes": {},
            "decisions": [{"decision": "No grace period", "why": "simplest", "settled_by": "autopilot default"}],
            "questions": [],
        }), encoding="utf-8")
        self.contract(folder)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("Decided without you: Repaired missing tool file.", printed)
        self.assertIn("Decided without you: No grace period (simplest)", printed)
        run = scheme.open_run(folder)
        self.assertEqual(common.developer_answer_count(run.data), 0)
        self.assertEqual(len(common.answers_by(run.data, common.ANSWER_BY_CHAT)), 2)
        # Report listing only one of the two decisions is refused; listing both passes.
        (folder / scheme.REPORT_FILE).write_text(
            REPORT.replace("### Needs from you\n\nnone",
                           "### Needs from you\n\n- Decided without you: Repaired missing tool file."),
            encoding="utf-8",
        )
        _, refused = self.drive(folder)
        self.assertIn("lists 1 of 2 chat decisions", refused)
        (folder / scheme.REPORT_FILE).write_text(
            REPORT.replace("### Needs from you\n\nnone",
                           "### Needs from you\n\n- Decided without you: Repaired missing tool file.\n"
                           "- Decided without you: No grace period (simplest)"),
            encoding="utf-8",
        )
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertEqual(self.status(folder), "completed")

    def test_inner_brainstorm_decisions_settled_by_developer_or_code_are_not_chat_decisions(self) -> None:
        folder = self.create("small")
        self.drive(folder)
        self.scope(folder)
        inner_dir = folder / steps_develop.BRAINSTORM_DIR
        (inner_dir / scheme.RUN_FILE).write_text(yaml.safe_dump({
            "kind": scheme.RUN_KIND, "status": "completed",
        }), encoding="utf-8")
        (inner_dir / "approve.yaml").write_text(yaml.safe_dump({
            "holes": {},
            "decisions": [
                {"decision": "Keep CSV export", "why": "Ada chose it in the ticket", "settled_by": "the developer"},
                {"decision": "Use UTF-8 encoding", "why": "already in export.py", "settled_by": "the code"},
                {"decision": "No grace period", "why": "simplest", "settled_by": "autopilot default"},
                {"decision": "Reuse existing modal", "why": "blind approach fit best", "settled_by": "the blind approach"},
            ],
            "questions": [],
        }), encoding="utf-8")
        self.contract(folder)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("Decided without you: No grace period (simplest)", printed)
        self.assertIn("Decided without you: Reuse existing modal (blind approach fit best)", printed)
        self.assertNotIn("Keep CSV export", printed)
        self.assertNotIn("Use UTF-8 encoding", printed)
        run = scheme.open_run(folder)
        self.assertEqual(len(common.answers_by(run.data, common.ANSWER_BY_CHAT)), 2)
        notes = (folder / develop_fix.NOTES_FILE).read_text(encoding="utf-8")
        self.assertNotIn("Keep CSV export", notes)
        self.assertNotIn("Use UTF-8 encoding", notes)
        self.assertIn("No grace period (simplest)", notes)
        self.assertIn("Reuse existing modal (blind approach fit best)", notes)
        (folder / scheme.REPORT_FILE).write_text(
            REPORT.replace("### Needs from you\n\nnone",
                           "### Needs from you\n\n- Decided without you: No grace period (simplest)\n"
                           "- Decided without you: Reuse existing modal (blind approach fit best)"),
            encoding="utf-8",
        )
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertEqual(self.status(folder), "completed")

    def test_scope_edit_without_chat_decision_or_with_unrelated_or_no_answer_still_stops(self) -> None:
        original, stops = self.worker, [0]

        def stop_twice(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "implement" and stops[0] < 2:
                stops[0] += 1
                return {"code": 3, "job": f"job-implement-{stops[0]}", "role": job.role, "execution_status": "blocked",
                        "summary": "replan_required", "report": f"Which helper #{stops[0]}?"}
            return original(jobs_dir, job, name, prompt, **kwargs)

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        # Complete scope, contract, prepare and stop at implement (scope_hash is set, no chat decision on record).
        with mock.patch.object(common, "dispatch_worker", side_effect=stop_twice):
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
            scope_path = folder / steps_develop.SCOPE_FILE
            # (a) Plain next with no chat decision on record must still stop when scope.md changed.
            scope_path.write_text(scope_path.read_text(encoding="utf-8") + "\n- R11: backticks not supported\n", encoding="utf-8")
            code, _ = self.drive(folder)
            self.assertEqual(code, scheme.EXIT_STOP)
            question = scheme.open_run(folder).data["question"]
            self.assertIn("R11: backticks not supported", question)
            self.assertIn("approve-scope", question)
            # A developer "no" without restoring scope.md must NOT approve the edit.
            self.assertEqual(self.answer(folder, "No, keep the old Scope."), scheme.EXIT_STOP)
            self.assertIn("R11: backticks not supported", scheme.open_run(folder).data["question"])
            # Explicit agreement starting with approve-scope moves the baseline and continues to the second stop.
            self.assertEqual(self.answer(folder, "approve-scope: keep R11"), scheme.EXIT_STOP)
            self.assertIn("Which helper #2?", scheme.open_run(folder).data["question"])
            # (b) Stopped on an unrelated question: editing scope.md and answering that question must NOT approve it.
            scope_path.write_text(scope_path.read_text(encoding="utf-8") + "\n- R12: silently dropped\n", encoding="utf-8")
            self.assertEqual(self.answer(folder, "Use helper A."), scheme.EXIT_STOP)
            self.assertIn("R12: silently dropped", scheme.open_run(folder).data["question"])
            # Restoring scope.md to baseline lets the run continue without approving R12.
            scope_path.write_bytes((folder / steps_develop.SCOPE_SNAPSHOT).read_bytes())
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)

    def test_fix_stop_refusal_tells_chat_to_run_plain_next_after_environment_repair(self) -> None:
        self.review_claims = {"review-2": [confirmed("F1", "Unescaped badge text injects HTML")]}
        original, fail_once = self.worker, [True]

        def fail_verify_once(run: scheme.Run, name: str) -> list[str]:
            if name == "fix-verify" and fail_once[0]:
                fail_once[0] = False
                raise common.Stop("verify failed because a tool file is missing")
            return []

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        with mock.patch.object(develop_fix, "verify_until_green", side_effect=fail_verify_once):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        code, output = self.chat_decision(folder, "Restored the missing tool file.")
        self.assertEqual(code, 2)
        self.assertIn("plain `next`", output)
        # Plain next continues fix without calling the worker a second time.
        with mock.patch.object(develop_fix, "verify_until_green", side_effect=fail_verify_once), \
                mock.patch.object(common, "dispatch_worker", side_effect=original):
            code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertEqual(self.events.count("worker:fix"), 1)

    def test_chat_decision_repolls_red_checks_at_push_limit_and_limit_told_clears_after_developer_answer(self) -> None:
        self.checks_answers = [
            [{"name": "ci", "state": "FAILURE", "bucket": "fail", "link": "https://ci/1"}],
            [{"name": "ci", "state": "FAILURE", "bucket": "fail", "link": "https://ci/2"}],
            [{"name": "ci", "state": "FAILURE", "bucket": "fail", "link": "https://ci/3"}],
        ]
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        pushes_before = develop_work.state_of(scheme.open_run(folder))["pushes"]
        self.assertEqual(pushes_before, develop_final.MAX_PUSHES)
        # Runner disk freed: CI is now green, no findings open. Chat decision re-polls without pushing.
        self.checks_answers = []
        code, printed = self.chat_decision(folder, "Freed runner disk and reran CI.")
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("## Step closeout", printed)
        self.assertEqual(develop_work.state_of(scheme.open_run(folder))["pushes"], pushes_before)
        # limit_told must not keep refusing after a developer answer was recorded.
        run = scheme.open_run(folder)
        develop_work.state_of(run)["limit_told"] = 0
        run.data.setdefault("answers", []).append({"question": "Push?", "answer": "Yes"})
        run.save()
        steps_develop.check_chat_decision(scheme.open_run(folder), "Repaired tooling.")

    def test_final_check_open_p0_p2_refusal_does_not_recommend_plain_next(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        self.recheck_verdicts = {"fix-round-1-review-F1": "could_not_check"}
        folder, _ = self.to_stop()
        events_before = len(self.events)
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        self.assertEqual(self.events[events_before:], [])
        code, output = self.chat_decision(folder, "Preview is back up.")
        self.assertEqual(code, 2)
        self.assertIn("--answer", output)
        self.assertNotIn("plain `next`", output)

    def test_chat_decision_reopening_red_checks_clears_limit_told(self) -> None:
        red = [{"name": "ci", "state": "FAILURE", "bucket": "fail", "link": "https://ci/1"}]
        self.checks_answers = [red, red, red]
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        self.assertIn("limit_told", develop_work.state_of(scheme.open_run(folder)))
        self.checks_answers = []
        code, printed = self.chat_decision(folder, "Freed runner disk and reran CI.")
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertNotIn("limit_told", develop_work.state_of(scheme.open_run(folder)))
        (folder / scheme.QUESTION_FILE).write_text("Closeout tooling broke.\n", encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        code, printed = self.chat_decision(folder, "Fixed closeout tooling.")
        self.assertEqual(code, scheme.EXIT_DONE, printed)

    def test_scope_question_answer_does_not_unlock_push_or_reopen_round(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        self.recheck_verdicts = {f"fix-round-{n}-review-F1": "confirmed" for n in (1, 2, 3, 4)}
        folder, _ = self.to_stop()
        scope_path = folder / steps_develop.SCOPE_FILE
        pushes_before = develop_work.state_of(scheme.open_run(folder))["pushes"]
        self.assertEqual(pushes_before, develop_final.MAX_PUSHES)
        # Approving a scope edit while stopped at the push limit must not reopen the round or permit a 4th push.
        scope_path.write_text(scope_path.read_text(encoding="utf-8") + "\n- R11: extra note\n", encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        self.assertIn("approve-scope", scheme.open_run(folder).data["question"])
        self.assertEqual(self.answer(folder, "approve-scope: yes"), scheme.EXIT_STOP)
        run = scheme.open_run(folder)
        self.assertEqual(develop_work.state_of(run)["pushes"], pushes_before)
        self.assertEqual(common.developer_answer_count(run.data), 0)
        self.assertFalse(develop_final.may_push(run))
        # Rejecting a scope edit after restoring the file also must not unlock a push.
        scope_path.write_text(scope_path.read_text(encoding="utf-8") + "\n- R12: rejected note\n", encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        scope_path.write_bytes((folder / steps_develop.SCOPE_SNAPSHOT).read_bytes())
        self.assertEqual(self.answer(folder, "No, keep the old Scope."), scheme.EXIT_STOP)
        run = scheme.open_run(folder)
        self.assertEqual(develop_work.state_of(run)["pushes"], pushes_before)
        self.assertEqual(common.developer_answer_count(run.data), 0)
        self.assertFalse(develop_final.may_push(run))

    def test_scope_edit_during_step_is_caught_by_scope_changes_before_rewriting_baseline(self) -> None:
        self.checks_answers = [[{"name": "ci", "state": "FAILURE", "bucket": "fail", "link": "https://ci/1"}]]
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        original_poll = steps_develop._poll
        edited = [False]

        def edit_during_poll(run: scheme.Run, work: Path, pr: int) -> dict[str, Any]:
            if not edited[0]:
                edited[0] = True
                (run.dir / steps_develop.SCOPE_FILE).write_text(
                    f"Base-SHA: {git(self.repo, 'rev-parse', 'origin/main').strip()}\n"
                    "Owning-modules: app.py\n\nGoal: latest\n\nRequirements:\n- R1: latest\n- R11: added mid-step\n",
                    encoding="utf-8",
                )
            return original_poll(run, work, pr)

        with mock.patch.object(steps_develop, "_poll", side_effect=edit_during_poll):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        run = scheme.open_run(folder)
        self.assertIn("R11: added mid-step", run.data["question"])
        self.assertIn("approve-scope", run.data["question"])
        self.assertNotIn("worker:fix-2", self.events)
        self.assertNotIn("R11: added mid-step", (folder / steps_develop.SCOPE_SNAPSHOT).read_text(encoding="utf-8"))

    def test_truncated_scope_diff_names_cut_characters_and_both_files(self) -> None:
        import difflib

        original, stopped = self.worker, []

        def stop_once(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "implement" and not stopped:
                stopped.append(True)
                return {"code": 3, "job": "job-implement", "role": job.role, "execution_status": "blocked",
                        "summary": "replan_required", "report": "Need clarification."}
            return original(jobs_dir, job, name, prompt, **kwargs)

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        with mock.patch.object(common, "dispatch_worker", side_effect=stop_once):
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        scope_path = folder / steps_develop.SCOPE_FILE
        baseline_text = (folder / steps_develop.SCOPE_SNAPSHOT).read_text(encoding="utf-8")
        long_lines = "\n".join(f"- Wording line {i:02d}: " + ("word " * 10) for i in range(80))
        scope_path.write_text(baseline_text + "\n" + long_lines + "\n- R9 is dropped\n", encoding="utf-8")
        full_diff = "\n".join(difflib.unified_diff(
            baseline_text.splitlines(), scope_path.read_text(encoding="utf-8").splitlines(),
            fromfile="scope.md (before)", tofile="scope.md (now)", n=1, lineterm="",
        ))
        expected_cut = len(full_diff) - 2000
        self.assertGreater(expected_cut, 0)
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        question = scheme.open_run(folder).data["question"]
        self.assertIn(str(expected_cut), question)
        self.assertIn(str(folder / steps_develop.SCOPE_SNAPSHOT), question)
        self.assertIn(str(folder / steps_develop.SCOPE_FILE), question)

    def test_restored_scope_allows_chat_decision_even_while_pending_flag_is_set(self) -> None:
        original, stopped = self.worker, []

        def stop_once(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "implement" and not stopped:
                stopped.append(True)
                return {"code": 3, "job": "job-implement", "role": job.role, "execution_status": "blocked",
                        "summary": "replan_required", "report": "Which helper?"}
            return original(jobs_dir, job, name, prompt, **kwargs)

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        with mock.patch.object(common, "dispatch_worker", side_effect=stop_once):
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
            scope_path = folder / steps_develop.SCOPE_FILE
            scope_path.write_text(scope_path.read_text(encoding="utf-8") + "\n- R11: unauthorized\n", encoding="utf-8")
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
            self.assertTrue(develop_work.state_of(scheme.open_run(folder)).get("scope_change_pending"))
            scope_path.write_bytes((folder / steps_develop.SCOPE_SNAPSHOT).read_bytes())
            code, output = self.chat_decision(folder, "Use helper A.")
        self.assertEqual(code, scheme.EXIT_DONE, output)
        self.assertNotIn("scope_change_pending", develop_work.state_of(scheme.open_run(folder)))

    def test_promoted_draft_with_existing_scope_md_records_hash_and_guards_edits(self) -> None:
        folder = self.to_closeout("draft")
        (folder / scheme.REPORT_FILE).write_text(REPORT, encoding="utf-8")
        self.drive(folder)
        scope_path = folder / steps_develop.SCOPE_FILE
        scope_path.write_text(
            f"Base-SHA: {git(self.repo, 'rev-parse', 'origin/main').strip()}\n"
            "Owning-modules: app.py\n\nGoal: latest\n\nRequirements:\n- R1: keep latest\n",
            encoding="utf-8",
        )
        run = scheme.open_run(folder)
        self.assertIsNone(develop_work.state_of(run).get("scope_hash"))
        scheme.promote(run, "standard")
        run.save()
        promoted_run = scheme.open_run(folder)
        self.assertTrue(develop_work.state_of(promoted_run).get("scope_hash"))
        self.assertTrue((folder / steps_develop.SCOPE_SNAPSHOT).is_file())
        scope_path.write_text(scope_path.read_text(encoding="utf-8") + "\n- R2: silent edit\n", encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        self.assertIn("R2: silent edit", scheme.open_run(folder).data["question"])

    def test_chat_decision_continues_when_only_simpler_cut_is_open(self) -> None:
        cut = {**confirmed("C1", "Drop unused helper"), "kind": "simpler", "severity": "P3"}
        # Part A: red checks + confirmed simpler cut at push limit -> chat decision re-polls and re-checks without pushing.
        red = [{"name": "ci", "state": "FAILURE", "bucket": "fail", "link": "https://ci/1"}]
        self.review_claims = {"review": [cut]}
        self.recheck_verdicts = {f"fix-round-{n}-review-C1": "confirmed" for n in (1, 2, 3)}
        self.checks_answers = [red, red, red]
        folder, _ = self.to_stop()
        pushes_before = develop_work.state_of(scheme.open_run(folder))["pushes"]
        self.assertEqual(pushes_before, develop_final.MAX_PUSHES)
        self.checks_answers = []
        self.recheck_verdicts["fix-round-3-review-C1"] = "did_not_hold_up"
        code, printed = self.chat_decision(folder, "Freed runner disk and repaired verifier stand.")
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertIn("## Step closeout", printed)
        self.assertEqual(develop_work.state_of(scheme.open_run(folder))["pushes"], pushes_before)


class DevelopFinalCheckTest(DevelopRunCase):
    """What is asked of the pushed head while the pull request's checks run: the place, the walk, one fix for all of it."""

    def setUp(self) -> None:
        super().setUp()
        self.places: list[str] = []
        self.warnings: dict[str, list[str]] = {}
        self.unwatched: dict[str, str] = {}
        for patcher in (mock.patch.object(develop_final, "_place", self.real_place),
                        mock.patch.object(stand_place, "silent", return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    real_place = staticmethod(develop_final._place)

    def nested(self, run: scheme.Run, skill: str, size: str, launch: dict[str, Any]) -> dict[str, Any]:
        result = super().nested(run, skill, size, launch)
        (run.dir / launch["folder"] / scheme.RUN_FILE).write_text(
            yaml.safe_dump({"warnings": self.warnings.get(launch["folder"], []),
                            **({"unwatched": self.unwatched[launch["folder"]]} if launch["folder"] in self.unwatched else {})}),
            encoding="utf-8")
        return result

    def start(self, size: str = "small", **changes: Any) -> tuple[Path, str]:
        folder = self.create(size)
        self.drive(folder)
        self.contract(folder, **changes)
        return folder, self.go(folder)

    def go(self, folder: Path, code: int = scheme.EXIT_DONE) -> str:
        got, printed = self.drive(folder)
        self.assertEqual(got, code, printed)
        return printed

    def place(self, folder: Path, name: str, **changes: Any) -> None:
        pushed = develop_work.state_of(scheme.open_run(folder))["pushed"]
        (folder / name / stand_place.STAND_FILE).write_text(yaml.safe_dump({
            "status": "ready", "kind": "preview", "url": "https://pr-7.example.com/app", "head": pushed, **changes}), encoding="utf-8")

    def walk(self, folder: Path, place: str, result: str = "passed", cases: list[dict[str, str]] | None = None,
             **changes: Any) -> None:
        media = folder / place / "evidence" / "saved.png"
        media.parent.mkdir(parents=True, exist_ok=True)
        media.write_bytes(b"png")
        (folder / place / evidence.EVIDENCE_FILE).write_text(yaml.safe_dump({"status": "done", "scenarios": [{
            "name": "Save twice", "ran_on": "preview", "expected": ["the latest value"], "screenshots": ["evidence/saved.png"],
            "assertions": [{"check": "the page shows the latest value", "result": result}], **changes}],
            "cases": cases or [
                {"surface": "form", "outcome": "success", "case": "the last save wins", "file": "evidence/saved.png"},
                {"surface": "form", "outcome": "failure", "case": "a refused save", "reason": "nothing refuses it"}]}),
            encoding="utf-8")

    def test_what_is_open_and_walked_and_handed_over_after_each_walk_answer_and_limit(self) -> None:
        """One row: the pushes the run may make, the first walk, what moves the run then with the walk asked for after it,
        and how it ends: what is open, the verdict line and the walks whose files the closing step is given. Each place is
        a local stand, asked for once for its folder and still there when the walk on it is asked for."""
        # What the chat passes to `--answer`: the developer's words with its `next:` line; `record` has none.
        record, fix, skip = "the cause is gone", "fix it\nnext: fix", "go on without the walk\nnext: skip walk"
        chat, alone = "chat", None
        one, two = "open: 1 P1 (1 defect)", "nothing open"
        first_walk, claim, scenario = ["final-1"], ["final-1-recording/F2"], ["final-1/S1"]
        gap_walks = [*first_walk, "final-1-repeat-1", "final-1-repeat-2"]
        answered, chatted = "final-1-answered-1", "final-1-chat-1"
        rows = [
            # Nothing falls short.
            (1, "done", [], "closeout", [], two, first_walk),
            (1, "not_needed", [], "closeout", [], two, first_walk),
            # Only the recording: repeated twice, then the developer or a chat decision.
            (3, "gap", [(skip, None)], "closeout", [], two, ["final-1-repeat-2", answered]),
            (1, "gap", [(record, "done")], "closeout", [], two, [answered]),
            (1, "gap", [(record, "skipped")], "stop", [], two, []),
            (1, "gap", [(skip, None)], "closeout", [], two, ["final-1-repeat-2", answered]),
            (1, "gap", [(chat, "done")], "closeout", [], two, [chatted]),
            (1, "gap", [(chat, "skipped")], "stop", [], two, []),
            (1, "gap", [(chat, "not_needed")], "refused", [], two, []),
            (3, "skipped", [(record, "done")], "closeout", [], two, [answered]),
            (1, "skipped", [(record, "skipped")], "stop", [], two, []),
            (1, "skipped", [(record, "not_needed")], "closeout", [], two, [answered]),
            (1, "skipped", [(chat, "done")], "closeout", [], two, [chatted]),
            (1, "skipped", [(chat, "skipped")], "stop", [], two, []),
            (1, "skipped", [(chat, "not_needed")], "closeout", [], two, [chatted]),
            # A defect the walk showed, at the limit: gone in the walk made after the answer, or fixed.
            (1, "claim", [(record, "done")], "closeout", [], two, [answered]),
            (1, "failed", [(record, "done")], "closeout", [], two, [answered]),
            # The walk made after the answer shows it again: open, so the fix follows.
            (1, "claim+repeated", [(record, "done"), (alone, "done")], "closeout", [], two, ["final-2"]),
            (1, "failed", [(record, "failed"), (alone, "done")], "closeout", [], two, ["final-2"]),
            # Only a claim about the code is open: no place and no walk, the fix follows.
            (1, "done+code", [(fix, "done")], "closeout", [], two, ["final-2"]),
            (1, "claim", [(fix, "done")], "closeout", [], two, ["final-2"]),
            (1, "failed", [(fix, "done")], "closeout", [], two, ["final-2"]),
            (1, "failed", [(fix, "skipped")], "stop", scenario, one, []),
            (1, "gap+claim", [(record, "done")], "closeout", [], two, [answered]),
            (1, "gap+claim", [(record, "skipped")], "stop", claim, one, []),
            (1, "gap+claim", [(skip, None)], "closeout", claim, one, ["final-1", answered]),
            (1, "gap+claim", [(fix, "done")], "closeout", [], two, ["final-2"]),
            # Before the limit the fix goes first, and the walk after it may not be declared needless.
            (3, "claim", [(alone, "done")], "closeout", [], two, ["final-2"]),
            # A head nobody walked keeps what the walk of the head before showed.
            (2, "claim", [(alone, "skipped")], "stop", claim, one, []),
            (3, "claim", [(alone, "not_needed")], "refused", claim, one, []),
            (3, "gap+claim", [(alone, "done")], "closeout", [], two, ["final-2"]),
            (3, "gap+claim", [(alone, "not_needed")], "refused", claim, one, []),
            # After the answer nothing of the earlier head is handed over.
            (2, "claim", [(alone, "skipped"), (skip, None)], "closeout", claim, one, ["final-2-answered-1"]),
            (2, "claim", [(alone, "skipped"), (record, "done")], "closeout", [], two, ["final-2-answered-1"]),
            # A red check beside what the walk showed or lacked, green when it is asked again.
            (1, "red+gap", [(skip, None)], "closeout", [], two, ["final-1", answered]),
            (1, "red+failed", [(record, "done")], "closeout", [], two, [answered]),
        ]
        root, red = self.temp, [{"name": "ci", "bucket": "fail", "state": "FAILURE"}]
        for number, (limit, first, moves, end, open_ids, verdict, handed) in enumerate(rows):
            with self.subTest(row=number, limit=limit, first=first, moves=moves), \
                    mock.patch.object(develop_final, "MAX_PUSHES", limit):
                self.temp, self.pr, self.events, self.launches = root / f"row-{number}", None, [], {}
                self.asked_places: list[str] = []
                self.checks_answers = [red] if first.startswith("red+") else []
                kind = first.removeprefix("red+")
                recording = [*([self.gap()] if "gap" in kind else []),
                             *([{**confirmed("F2", "The label is cut off"), "check_run": "read it", "base_behaviour": "whole"}]
                               if "claim" in kind else [])]
                self.review_claims = {f"{name}-recording": recording
                                      for name in (*gap_walks, *([answered] if "repeated" in kind else []))}
                code = [confirmed("F1", "The old value wins")] if "code" in kind else []
                self.review_claims["review"] = code
                self.recheck_verdicts = {"fix-round-1-review-F1": "confirmed"} if code else {}
                folder = self.create("small")
                self.drive(folder)
                self.contract(folder, branch=f"fix/row-{number}", visible_change=True)
                self.go(folder)
                printed = self.record_row(folder, kind)
                while "Find where the pushed change runs" in printed and "-repeat-" in self.walk_folder(folder):
                    printed = self.record_row(folder, kind)
                for moved, then in moves:
                    # A head nobody walks keeps these: the check of its fix finds them still there.
                    self.recheck_verdicts = {}
                    if then == "skipped":
                        self.recheck_verdicts.update({f"fix-round-2-{cid}": "confirmed"
                                                      for cid in ("final-1-recording-F2", "final-1-S1")})
                    if moved == chat:
                        with contextlib.redirect_stdout(io.StringIO()):
                            scheme.main("develop-task", ["next", str(folder), "--chat-decision", "Walk it again."])
                        printed = self.drive(folder)[1]
                    elif moved:
                        self.assertEqual(self.answer(folder, moved), scheme.EXIT_DONE)
                        printed = self.drive(folder)[1]
                    if then:
                        printed = self.record_row(folder, then)
                run = scheme.open_run(folder)
                if "## Step closeout" in printed:
                    got = "closeout"
                else:
                    got = "refused" if "status must be done or skipped" in printed else run.data["status"]
                    got = "stop" if got == "needs_user_input" else got
                self.assertEqual(got, end, printed)
                rows_open = develop_fix.open_at_stop(run)
                self.assertEqual([row["id"] for row in rows_open], open_ids)
                self.assertEqual(develop_fix.verdict_line(rows_open), verdict)
                for name in (evidence.EVIDENCE_FILE, stand_place.STAND_FILE):
                    # Going on without the walk asks for no place: its folder holds the `not_needed` alone.
                    wanted = {walk for walk in handed if not (name == stand_place.STAND_FILE and moves[-1:] == [(skip, None)]
                                                              and "-answered-" in walk)}
                    self.assertEqual({path.name for path in folder.glob("final-*")
                                      if end == "closeout" and f"{path / name}" in printed}, wanted, name)
                if moves[-1:] == [(skip, None)]:
                    self.assertEqual(evidence.recording(folder / handed[-1]),
                                     {"status": "not_needed", "reason": skip})
                    self.assertEqual(self.record(folder, "final-check")["pushes"], min(limit, 1 + (first == "claim")))
                if "code" in kind:
                    self.assertNotIn(answered, self.asked_places)
                    self.assertFalse((folder / answered / evidence.EVIDENCE_FILE).exists())
                if first == "claim" and moves == [(record, "done")]:
                    # The walk alone answers: no verifier is asked about what the old one showed.
                    self.assertNotIn("dispatch:fix-round-1-final-1-recording-F2", self.events)

    def test_each_kind_of_answer_and_what_the_run_does_next(self) -> None:
        """One row: where the run stopped, the answer with its `next:` lines, and what follows it: the jobs and workers
        before anything is asked of the chat, the folder a walk is asked in, and what stays open at the end."""
        label = {**confirmed("F2", "The label is cut off"), "check_run": "read it", "base_behaviour": "whole"}
        answered = "final-1-answered-1"
        rows = [
            # stopped at, pushes, answer, jobs and workers, walk asked in, open at the end
            ("failed", 1, "the cause is gone", [], answered, []),
            ("unwalked", 2, "go on without the walk\nnext: skip walk", [], None, ["final-1-recording/F2"]),
            ("red+gap", 1, "fix it\nnext: fix", ["worker:fix-2"], "final-2", []),
            ("failed", 1, "that one stays\nnext: leave final-1/S1", [], None, []),
            ("code", 1, "the mail server works now", ["dispatch:fix-round-1-review-F1"], None, []),
            # The fixed head is walked clean, so nothing of the walk before it stays listed.
            ("code+label", 1, "fix the code\nnext: skip walk\nnext: fix", ["worker:fix-2"], "final-2", []),
            # Left stays left after the next push: no check of the code finding, the walk shows the scenario again, and
            # the review of the fix reports the code finding anew.
            ("red+failed+code", 1, "fix only the check\nnext: leave review/F1\nnext: leave final-1/S1\nnext: fix",
             ["worker:fix-2"], "final-2", []),
            # Another check of the left scenario fails on the next head: that one was never left.
            ("red+failed+other", 1, "fix only the check\nnext: leave final-1/S1\nnext: fix", ["worker:fix-2"], "final-2",
             ["final-2/S1"]),
            # A walk that was not needed is not walked again for an answer about the code.
            ("unneeded+code", 1, "the mail server works now", ["dispatch:fix-round-1-review-F1"], None, []),
        ]
        root, red = self.temp, [{"name": "ci", "bucket": "fail", "state": "FAILURE"}]
        for number, (at, limit, answer, jobs, walked, open_ids) in enumerate(rows):
            with self.subTest(at=at, answer=answer), mock.patch.object(develop_final, "MAX_PUSHES", limit):
                self.temp, self.pr, self.events, self.launches = root / f"answer-{number}", None, [], {}
                self.asked_places = []
                self.checks_answers = [red] if "red" in at else []
                shown = [*([self.gap()] if "gap" in at else []),
                         *([label] if at in ("unwalked", "code+label") else [])]
                self.review_claims = {"final-1-recording": shown,
                                      "review": [confirmed("F1", "The old value wins")] if "code" in at else [],
                                      "fix-round-2-review-1": [confirmed("F1", "The old value wins")] if "failed+code" in at else []}
                self.recheck_verdicts = {"fix-round-1-review-F1": "confirmed", "fix-round-2-final-1-recording-F2": "confirmed"}
                folder = self.create("small")
                self.drive(folder)
                self.contract(folder, branch=f"fix/answer-{number}", visible_change=at != "code")
                self.go(folder)
                if at == "code":
                    self.place(folder, "final-1")
                    self.go(folder, scheme.EXIT_STOP)
                else:
                    self.record_row(folder, "not_needed" if "unneeded" in at else "failed" if "failed" in at else "done")
                if at == "unwalked":
                    self.record_row(folder, "skipped")
                    # A5: the walk before the fix is not given to the verifier that is asked about the code after it.
                    asked = self.prompts["fix-round-2-final-1-recording-F2"]
                    self.assertNotIn(str(folder / "final-1"), asked + str(self.checked_with))
                self.assertEqual(scheme.open_run(folder).data["status"], "needs_user_input")
                pushed, before = develop_work.state_of(scheme.open_run(folder))["pushes"], len(self.events)
                # A verifier, were it asked, would still hold what the old walk showed.
                self.recheck_verdicts = {f"fix-round-1-{cid}": "confirmed" for cid in ("final-1-S1", "final-1-recording-F2")}
                self.recheck_verdicts["left-final-1-recording-F2"] = "could_not_check"
                self.assertEqual(self.answer(folder, answer), scheme.EXIT_DONE)
                printed = self.drive(folder)[1]
                self.assertEqual([event for event in self.events[before:] if not event.startswith("gh:")], jobs)
                if at == "code":
                    # The place that still answers is named to the verifier, and the chat is not asked for it again.
                    self.assertIn("https://pr-7.example.com/app serves this change",
                                  self.prompts["fix-round-1-review-F1"])
                if walked:
                    self.assertIn("Find where the pushed change runs", printed)
                    self.assertEqual(self.walk_folder(folder), walked)
                    other = {"assertions": [{"check": "saving keeps the other fields", "result": "failed"}]}
                    printed = self.record_row(folder, "failed" if "+failed" in at else "done", **(other if "other" in at else {}))
                self.assertEqual("## Step closeout" in printed, "final-2/S1" not in open_ids)
                # Only a fix of the code finding has it checked on the new head.
                self.assertEqual("dispatch:fix-round-2-review-F1" in self.events, at == "code+label")
                self.assertEqual([row["id"] for row in develop_fix.open_at_stop(scheme.open_run(folder))], open_ids)
                self.assertEqual(develop_work.state_of(scheme.open_run(folder))["pushes"], pushed + ("worker:fix-2" in jobs))

    def test_an_answer_with_a_line_nothing_follows_is_refused_and_the_question_names_the_lines(self) -> None:
        misplaced = [f"fix it\n{line}" for line in
                     ("- next: fix", "`next: fix`", "next: Fix", "Next: fix", "next: fix it", "next: leave S1", "1. next: fix")]
        rows = [
            # stopped at, whether the question offers a fix, going on without the walk and another walk, and the answers
            # refused before they count, each with what the refusal says
            ("failed", True, True, True, [
                *((answer, "nothing would follow") for answer in (
                    *misplaced, "fix it next: fix", "fix it\\nnext: fix", "it stays\\nnext: leave final-1/S1",
                    "next: skip walk\nnext: fix", "next: leave final-1/S1\nnext: fix", "next: record\nnext: skip walk")),
                ("leave it, but record it again\nnext: leave final-1/S1\nnext: record", "do not go together")]),
            ("gap", False, True, True, [("fix it\nnext: fix", "nothing would follow `next: fix`")]),
            ("code", True, False, False, [("go on\nnext: skip walk", "nothing would follow `next: skip walk`"),
                                          ("record it\nnext: record", "never walked")]),
        ]
        root = self.temp
        for at, fixable, walk_open, walked, answers in rows:
            with self.subTest(at=at), mock.patch.object(develop_final, "MAX_PUSHES", 1):
                self.temp, self.pr, self.asked_places, self.launches = root / at, None, [], {}
                self.review_claims = {"review": [confirmed("F1", "The old value wins")] if at == "code" else [],
                                      **{f"final-1{name}-recording": [self.gap()] if at == "gap" else []
                                         for name in ("", "-repeat-1", "-repeat-2")}}
                self.recheck_verdicts = {"fix-round-1-review-F1": "confirmed"}
                folder = self.create("small")
                self.drive(folder)
                self.contract(folder, branch=f"fix/refused-{at}", visible_change=at != "code")
                self.go(folder)
                if at == "code":
                    self.place(folder, "final-1")
                    self.go(folder, scheme.EXIT_STOP)
                else:
                    for _ in range(3 if at == "gap" else 1):
                        self.record_row(folder, "failed" if at == "failed" else "done")
                question = scheme.open_run(folder).data["question"]
                self.assertEqual(tuple(f"`next: {line}`" in question for line in ("fix", "skip walk", "record")),
                                 (fixable, walk_open, walked))
                for answer, said in answers:
                    refused = io.StringIO()
                    with self.subTest(answer=answer), contextlib.redirect_stderr(refused):
                        self.assertEqual(self.answer(folder, answer), 2)
                        self.assertIn(said, refused.getvalue())
                self.assertEqual(scheme.open_run(folder).data.get("answers") or [], [])

    def test_a_record_line_after_the_walk_was_given_up_walks_again(self) -> None:
        self.asked_places = []
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        self.recheck_verdicts = {"fix-round-1-review-F1": "confirmed"}
        with mock.patch.object(develop_final, "MAX_PUSHES", 1):
            folder = self.create("small")
            self.drive(folder)
            self.contract(folder, visible_change=True)
            self.go(folder)
            self.record_row(folder, "skipped")
            self.answer(folder, "go on without the walk\nnext: skip walk")
            self.go(folder, scheme.EXIT_STOP)
            self.answer(folder, "record it after all\nnext: record")
            self.assertIn("Find where the pushed change runs", self.go(folder))
        self.assertEqual(self.walk_folder(folder), "final-1-answered-2")

    def test_a_walk_skipped_after_an_answer_below_the_limit_buys_no_push_past_it(self) -> None:
        self.asked_places = []
        folder = self.create("small")
        self.drive(folder)
        self.contract(folder, visible_change=True)
        self.go(folder)
        for _ in range(2):
            self.record_row(folder, "skipped")
            self.answer(folder, "record again")
        for _ in range(3):
            self.record_row(folder, "failed")
        run = scheme.open_run(folder)
        self.assertEqual((run.data["status"], develop_work.state_of(run)["pushes"]), ("needs_user_input", 3))

    def test_an_answer_that_starts_no_walk_records_none_of_the_repeats_again(self) -> None:
        self.asked_places = []
        label = {**confirmed("F2", "The label is cut off"), "check_run": "read it", "base_behaviour": "whole"}
        names = ["final-1", "final-1-repeat-1", "final-1-repeat-2"]
        self.review_claims = {f"{name}-recording": [self.gap()] for name in names}
        self.review_claims["final-1-repeat-2-recording"] = [self.gap(), label]
        with mock.patch.object(develop_final, "MAX_PUSHES", 1):
            folder = self.create("small")
            self.drive(folder)
            self.contract(folder, visible_change=True)
            self.go(folder)
            for _ in names:
                self.record_row(folder, "done")
            self.answer(folder, "leave the label\nnext: leave final-1-repeat-2-recording/F2")
            self.go(folder, scheme.EXIT_STOP)
        self.assertEqual(develop_work.state_of(scheme.open_run(folder))["final"]["rounds"][-1]["walks"], names)

    def test_a_walk_asked_for_again_is_heard_though_its_place_died(self) -> None:
        self.asked_places = []
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        with mock.patch.object(develop_final, "MAX_PUSHES", 1):
            folder = self.create("small")
            self.drive(folder)
            self.contract(folder, visible_change=True)
            self.go(folder)
            self.record_row(folder, "failed")
            self.answer(folder, "the cause is gone")
            self.go(folder)
            self.place(folder, "final-1-answered-1", kind="local", url="http://127.0.0.1:4200", why="a test")
            self.go(folder)
            self.walk(folder, "final-1-answered-1")
            # The claim about the code is closed, so nothing is left that needs the place.
            with mock.patch.object(stand_place, "silent", return_value="http://127.0.0.1:4200 does not answer"):
                self.assertIn("## Step closeout", self.go(folder))

    def walk_folder(self, folder: Path) -> str:
        rounds = develop_work.state_of(scheme.open_run(folder))["final"]["rounds"]
        return rounds[-1].get("folder", f"final-{len(rounds)}")

    def record_row(self, folder: Path, kind: str, **changes: Any) -> str:
        """Gives each place that is asked for, then records the walk that is asked for as `kind` says."""
        code, printed = self.drive(folder)
        while "Find where the pushed change runs" in printed:
            name = self.walk_folder(folder)
            self.assertNotIn(name, self.asked_places)
            self.asked_places.append(name)
            self.place(folder, name, kind="local", url="http://127.0.0.1:4200", why="a row")
            code, printed = self.drive(folder)
        name = self.walk_folder(folder)
        self.assertIn("Walk the scenarios", printed, f"{code} {name}")
        self.assertEqual(stand_place.read(folder / name / stand_place.STAND_FILE)["status"], "ready")
        if kind in ("skipped", "not_needed"):
            (folder / name / evidence.EVIDENCE_FILE).write_text(f"status: {kind}\nreason: a row\n", encoding="utf-8")
        else:
            self.walk(folder, name, "failed" if kind == "failed" else "passed", **changes)
        return self.drive(folder)[1]

    def test_the_address_of_the_pushed_head_reaches_the_checks_and_the_reviews_of_the_fix(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder, printed = self.start()
        self.assertIn("Find where the pushed change runs", printed)
        # The fix is pushed by now, and nothing has checked it or read the pull request's checks.
        self.assertEqual(git(self.temp / "origin.git", "show", "fix/latest:app.py"), "VALUE = 'latest'\n")
        self.assertFalse([event for event in self.events if event.startswith(("dispatch:", "nested:fix-round", "gh:pr checks"))])
        self.place(folder, "final-1", head="0" * 40)
        self.assertIn("the place serves", self.go(folder))
        self.place(folder, "final-1")
        self.assertIn("## Step closeout", self.go(folder))
        self.assertIn("https://pr-7.example.com/app serves this change", self.prompts["fix-round-1-review-F1"])
        self.assertEqual([item["read_hosts"] for item in self.checked_with.values()], [["pr-7.example.com"]])
        for number in (1, 2):
            self.assertEqual(self.launches[f"fix-round-1-review-{number}"]["options"]["stand_file"],
                             str(folder / "final-1" / stand_place.STAND_FILE))
        self.assertLess(max(index for index, event in enumerate(self.events) if event.startswith("nested:fix-round")),
                        self.events.index("gh:pr checks"))

    def test_a_finding_left_by_the_check_of_a_fix_is_fixed_before_any_walk_or_wait(self) -> None:
        red = [{"name": "e2e", "bucket": "fail", "state": "FAILURE"}, {"name": "ci", "bucket": "pending"}]
        root, original_gh, failed = self.temp, self.gh, []

        def gh(work: Path, *args: str) -> subprocess.CompletedProcess[str]:
            if args[:2] == ("pr", "checks") and not failed:
                failed.append(args)
                raise common.StepFailed("gh pr checks: timed out")
            return original_gh(work, *args)

        for limit in (3, 1):
            with self.subTest(limit=limit), mock.patch.object(develop_final, "MAX_PUSHES", limit):
                self.temp, self.pr, self.events, self.launches = root / f"limit-{limit}", None, [], {}
                self.checks_answers = [red]
                self.review_claims = {"review": [{**confirmed("F1", "The old value wins"), "severity": "P2"}]}
                self.recheck_verdicts = {"fix-round-1-review-F1": "confirmed"}
                folder = self.create("small")
                self.drive(folder)
                self.contract(folder, branch=f"fix/limit-{limit}", visible_change=True)
                self.go(folder)
                self.place(folder, "final-1")
                if limit == 3:
                    # The check of the fix stops and the developer answers. Then `gh` fails while the run reads what is
                    # red: continued, it still goes to the fix.
                    with mock.patch.object(develop_final, "check_again", side_effect=common.Stop("the verifier was blocked")):
                        self.go(folder, scheme.EXIT_STOP)
                    with mock.patch.object(steps_develop, "gh", side_effect=gh):
                        self.assertEqual(self.answer(folder, "try again"), scheme.EXIT_FAILED)
                    self.assertNotIn("was not walked", str(scheme.open_run(folder).data.get("marks")))
                printed = self.go(folder)
                if limit == 1:
                    # No push is left: the head is walked, and nothing is read from the pull request before that.
                    self.assertIn("Walk the scenarios", printed)
                    self.assertNotIn("gh:pr checks", self.events)
                    # The developer was not told of the limit yet, so an answer to a question of the walk buys no push.
                    (folder / scheme.QUESTION_FILE).write_text("The mail server is down, may I wait?\n", encoding="utf-8")
                    self.go(folder, scheme.EXIT_STOP)
                    self.assertEqual(self.answer(folder, "wait for it"), scheme.EXIT_DONE)
                    self.go(folder)
                    self.walk(folder, "final-1")
                    self.go(folder, scheme.EXIT_STOP)
                    self.assertNotIn("worker:fix-2", self.events)
                    continue
                self.assertNotIn("Walk the scenarios", printed)
                # The continued run does not check the fix again.
                self.assertEqual(self.events.count("dispatch:fix-round-1-review-F1"), 1)
                self.assertIn(str(folder / "final-2" / stand_place.STAND_FILE), printed)
                self.assertEqual(self.events.count("gh:pr checks"), 1)
                self.assertLess(self.events.index("gh:pr checks"), self.events.index("worker:fix-2"))
                self.assertFalse([name for name in self.launches if name.endswith("-recording")])
                self.assertIn("e2e: FAILURE", self.prompts["fix-2"])
                self.assertIn("Run a red e2e test against https://pr-7.example.com/app before you finish", self.prompts["fix-2"])
                self.place(folder, "final-2")
                self.assertIn("Walk the scenarios", self.go(folder))
                self.walk(folder, "final-2")
                printed = self.go(folder)
                self.assertIn("## Step closeout", printed)
                self.assertIn("was not walked and its checks were not waited for", printed)
                self.assertEqual(self.events.count("gh:pr checks"), 2)

    def commit_by_hand(self, folder: Path, name: str) -> None:
        work = folder / steps_develop.WORK_DIR
        (work / name).parent.mkdir(exist_ok=True)
        (work / name).write_text("by hand\n", encoding="utf-8")
        git(work, "add", name)
        git(work, "commit", "-qm", f"hand edit of {name}")

    def test_a_head_the_run_did_not_push_gets_a_round_of_its_own(self) -> None:
        """One row: when the commit is made by hand: while the chat walks, during the check of a fix, during the wait, and
        before an answer that asks for a fix."""
        root, original_nested, original_gh = self.temp, self.nested, self.gh
        for when, limit in (("walk", 3), ("check", 3), ("wait", 3), ("answer", 1)):
            with self.subTest(when), mock.patch.object(develop_final, "MAX_PUSHES", limit):
                self.temp, self.pr, self.events, self.launches = root / when, None, [], {}
                found = [confirmed("F1", "The old value wins")] if when in ("check", "answer") else []
                self.review_claims = {"review": found}
                self.recheck_verdicts = {"fix-round-1-review-F1": "confirmed", "fix-round-2-review-F1": "confirmed"}
                if when == "check":
                    del self.recheck_verdicts["fix-round-2-review-F1"]
                name = "tests/test_save.py" if when == "walk" else "app.py"
                committed: list[str] = []
                placed: list[bool] = []

                def nested(run: scheme.Run, skill: str, size: str, launch: dict[str, Any]) -> dict[str, Any]:
                    if when == "check" and launch["folder"] == "fix-round-1-review-1":
                        self.commit_by_hand(folder, name)
                    if launch["folder"] == "fix-round-2-review-1":
                        placed.append(Path(launch["options"]["stand_file"]).is_file())
                    return original_nested(run, skill, size, launch)

                def gh(work: Path, *args: str) -> subprocess.CompletedProcess[str]:
                    if when == "wait" and args[:2] == ("pr", "checks") and not committed:
                        committed.append(name)
                        self.commit_by_hand(folder, name)
                    return original_gh(work, *args)

                folder = self.create("small")
                with mock.patch.object(scheme, "nested", side_effect=nested), mock.patch.object(steps_develop, "gh", side_effect=gh):
                    self.drive(folder)
                    self.contract(folder, branch=f"fix/{when}", visible_change=when == "walk")
                    printed = self.go(folder)
                    if when == "walk":
                        self.place(folder, "final-1", kind="local", url="http://127.0.0.1:4200", why="a test")
                        self.assertIn("Walk the scenarios", self.go(folder))
                        # A merge of the target by hand: its commits are not named.
                        (self.repo / "target.txt").write_text("from someone else\n", encoding="utf-8")
                        git(self.repo, "add", "target.txt")
                        git(self.repo, "commit", "-qm", "someone adds target.txt")
                        git(self.repo, "push", "-q", "origin", "main")
                        git(folder / steps_develop.WORK_DIR, "merge", "-q", "--no-edit", "origin/main")
                        self.commit_by_hand(folder, name)
                        printed = self.go(folder)
                        # The closed round's stand is given back before the next one waits for a place.
                        self.assertEqual(stand_place.read(folder / "final-1" / stand_place.STAND_FILE)["status"], "none")
                    elif when in ("check", "answer"):
                        self.place(folder, "final-1")
                        printed = self.go(folder, scheme.EXIT_STOP if when == "answer" else scheme.EXIT_DONE)
                    if when == "answer":
                        self.commit_by_hand(folder, name)
                        self.assertEqual(self.answer(folder, "fix it\nnext: fix"), scheme.EXIT_DONE)
                        printed = self.drive(folder)[1]
                    for number in (2, 3):
                        if "Find where the pushed change runs" in printed:
                            self.place(folder, f"final-{number}")
                            printed = self.go(folder)
                    if when == "walk":
                        self.walk(folder, "final-2")
                        printed = self.go(folder)
                self.assertIn("## Step closeout", printed)
                # The review of the hand commit has the place of its head.
                self.assertEqual(placed, [True])
                marks = "\n".join(scheme.open_run(folder).data["marks"])
                self.assertIn(f"hand edit of {name}", marks)
                self.assertNotIn("target.txt", marks)
                self.assertEqual("Outside owned_paths: tests/test_save.py." in marks, when == "walk")
                self.assertTrue((folder / "by-hand-1-verify.md").is_file())
                work = folder / steps_develop.WORK_DIR
                self.assertEqual(git(root / "origin.git", "rev-parse", f"fix/{when}"), git(work, "rev-parse", "HEAD"))
                if when in ("check", "answer"):
                    # The fix comes only after the head was reviewed, and in the first case the review leaves none.
                    fixes = [event for event in self.events if event.startswith(("worker:fix-", "nested:fix-round-2-review-1"))]
                    self.assertEqual([event.split(":")[1] for event in fixes],
                                     ["fix-round-2-review-1", *(["fix-3"] if when == "answer" else [])])

    def test_an_empty_commit_by_hand_during_the_wait_has_its_own_wait_and_nothing_to_review(self) -> None:
        heads = self.temp / "heads"
        folder, _ = self.start(wait=[sys.executable, "-c",
                                     f"import os; open({str(heads)!r}, 'a').write(os.environ['AGENT_DEV_HEAD'] + ' ')"])
        pushed = git(self.temp / "origin.git", "rev-parse", "fix/latest").strip()
        git(folder / steps_develop.WORK_DIR, "commit", "-q", "--allow-empty", "-m", "start CI again")
        # The chat judged the checks of the head before its commit.
        (folder / "checks" / "decision-1.yaml").write_text("{decision: done, reason: green}\n", encoding="utf-8")
        self.assertIn("Find where the pushed change runs", self.go(folder))
        self.place(folder, "final-2")
        self.assertIn("decision-2.yaml", self.go(folder))
        self.assertEqual(heads.read_text().split(), [pushed, git(self.temp / "origin.git", "rev-parse", "fix/latest").strip()])
        self.assertFalse([name for name in self.launches if name.startswith("fix-round")])
        (folder / "checks" / "decision-2.yaml").write_text("{decision: done, reason: green}\n", encoding="utf-8")
        self.assertIn("## Step closeout", self.go(folder))

    def test_a_commit_made_during_the_check_of_a_fix_and_dropped_leaves_the_check_standing(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")],
                              "fix-round-1-review-1": [{**confirmed("F1", "New in the fix"), "severity": "P1"}]}
        original = self.nested

        def nested(run: scheme.Run, skill: str, size: str, launch: dict[str, Any]) -> dict[str, Any]:
            if launch["folder"] == "fix-round-1-review-1":
                work = run.dir / steps_develop.WORK_DIR
                (work / "value.txt").write_text("broken\n", encoding="utf-8")
                git(work, "commit", "-qam", "a hand edit that breaks the checks")
                self.worker_value = "broken"
            return original(run, skill, size, launch)

        folder, _ = self.start()
        self.place(folder, "final-1")
        with mock.patch.object(scheme, "nested", side_effect=nested):
            self.go(folder, scheme.EXIT_STOP)
        git(folder / steps_develop.WORK_DIR, "reset", "-q", "--hard", "HEAD~1")
        self.worker_value = "good"
        self.go(folder)
        # The finding of the fix goes to the next one as it is: nobody is asked whether a fix closed it.
        self.assertNotIn("dispatch:fix-round-1-fix-round-1-review-1-F1", self.events)
        self.assertIn("worker:fix-2", self.events)

    def test_what_the_review_of_a_hand_commit_found_is_asked_about_after_a_merge_is_pushed(self) -> None:
        self.review_claims = {"review": [], "fix-round-2-review-1": [{**confirmed("F1", "The hand edit loses data"), "severity": "P0"}]}
        self.recheck_verdicts = {"fix-round-3-fix-round-2-review-1-F1": "confirmed"}
        # The hand commit uses the last push, so its finding cannot be fixed; the merge conflicts and asks for one more.
        with mock.patch.object(develop_final, "MAX_PUSHES", 2):
            folder, _ = self.start(wait=[sys.executable, "-c", "print('checks')"])
            self.commit_by_hand(folder, "app.py")
            self.go(folder)
            self.place(folder, "final-2")
            self.assertIn("decision-2.yaml", self.go(folder))
            self.push_elsewhere("value.txt", branch="main")
            (folder / "checks" / "decision-2.yaml").write_text("{decision: sync, reason: conflict}\n", encoding="utf-8")
            with self.conflicts_resolved_as(folder, {"sync-conflicts": "good\n"}):
                self.go(folder, scheme.EXIT_STOP)
                self.assertIn("Push it?", scheme.open_run(folder).data["question"])
                self.assertEqual(self.answer(folder, "yes, push the merge"), scheme.EXIT_DONE)
                self.assertIn("Find where the pushed change runs", self.drive(folder)[1])
            self.place(folder, "final-3")
            self.assertIn("decision-3.yaml", self.go(folder))
            (folder / "checks" / "decision-3.yaml").write_text("{decision: done, reason: green}\n", encoding="utf-8")
            self.go(folder, scheme.EXIT_STOP)
        self.assertIn("fix-round-2-review-1/F1 [P0] The hand edit loses data: confirmed", scheme.open_run(folder).data["question"])
        # The answer was about the merge: it bought no fix.
        self.assertNotIn("worker:fix-3", self.events)

    def test_a_stand_that_went_with_a_stopped_round_is_brought_up_again_and_a_live_preview_is_kept(self) -> None:
        """One row: the place, and what stops the round: the check of the fix, or a commit made by hand that the run cannot
        take over and that is dropped."""
        root = self.temp
        for local, by_hand in ((True, False), (False, False), (True, True)):
            with self.subTest(local=local, by_hand=by_hand):
                self.temp, self.pr, self.worker_value = root / f"place-{local}-{by_hand}", None, "good"
                self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
                folder = self.create("small")
                self.drive(folder)
                self.contract(folder, branch=f"fix/place-{local}-{by_hand}")
                self.go(folder)
                place = {"kind": "local", "url": "http://127.0.0.1:4200", "why": "the mail server has to refuse"} if local else {}
                self.place(folder, "final-1", **place)
                if by_hand:
                    work = folder / steps_develop.WORK_DIR
                    (work / "value.txt").write_text("broken\n", encoding="utf-8")
                    git(work, "commit", "-qam", "a hand edit that breaks the checks")
                    # The worker leaves it as it is, so the checks stay red.
                    self.worker_value = "broken"
                    with mock.patch.object(common, "release_stands", side_effect=lambda _: self.events.append("release")):
                        self.go(folder, scheme.EXIT_STOP)
                    # The checks of the commit and the worker they call do not hold the stand.
                    self.assertIn("release", self.events[:self.events.index("worker:by-hand-1-verify-fix-1")])
                    git(work, "reset", "-q", "--hard", "HEAD~1")
                else:
                    with mock.patch.object(develop_final, "check_again", side_effect=common.Stop("the verifier was blocked")):
                        self.go(folder, scheme.EXIT_STOP)
                # Something answers at the old address, maybe the stand of another chat.
                printed = self.go(folder)
                self.assertEqual("Find where the pushed change runs" in printed, local)
                if local:
                    self.place(folder, "final-1", **place)
                    printed = self.go(folder)
                self.assertIn("## Step closeout", printed)

    def test_a_place_that_fell_silent_between_the_parts_of_a_round_is_asked_for_again(self) -> None:
        folder, _ = self.start(visible_change=True)
        self.place(folder, "final-1")
        self.assertIn("Walk the scenarios", self.go(folder))
        with mock.patch.object(stand_place, "silent", return_value="it does not answer"):
            self.assertIn("Find where the pushed change runs", self.go(folder))

    def test_what_the_walk_wrote_is_heard_though_its_place_died(self) -> None:
        silent = mock.patch.object(stand_place, "silent", return_value="http://127.0.0.1:4200 does not answer")
        for status in ("question", "skipped", "not_needed", "done"):
            with self.subTest(status=status):
                self.temp, self.pr = self.temp / status, None
                folder = self.create("small")
                self.drive(folder)
                self.contract(folder, branch=f"fix/{status}", visible_change=True)
                self.go(folder)
                self.place(folder, "final-1", kind="local", url="http://127.0.0.1:4200", why="the mail server has to refuse")
                self.assertIn("Walk the scenarios", self.go(folder))
                if status == "question":
                    (folder / scheme.QUESTION_FILE).write_text("The stand died, may I skip the walk?\n", encoding="utf-8")
                elif status == "done":
                    self.walk(folder, "final-1")
                else:
                    (folder / "final-1" / evidence.EVIDENCE_FILE).write_text(
                        f"status: {status}\nreason: the stand died\n", encoding="utf-8")
                with silent:
                    printed = self.go(folder, scheme.EXIT_STOP if status in ("question", "skipped") else scheme.EXIT_DONE)
                self.assertNotIn("Find where the pushed change runs", printed)
                if status == "question":
                    self.assertEqual(scheme.open_run(folder).data["question"], "The stand died, may I skip the walk?")

    def test_an_answered_round_gives_its_stand_back_and_looks_for_it_again_after_a_stop(self) -> None:
        local = {"kind": "local", "url": "http://127.0.0.1:4200", "why": "the mail server has to refuse"}
        folder, _ = self.start(visible_change=True)
        self.place(folder, "final-1")
        self.go(folder)
        (folder / "final-1" / evidence.EVIDENCE_FILE).write_text("status: skipped\nreason: no place\n", encoding="utf-8")
        self.go(folder, scheme.EXIT_STOP)
        with contextlib.redirect_stdout(io.StringIO()):
            scheme.main("develop-task", ["next", str(folder), "--answer", "walk on a local stand"])
        again = develop_work.state_of(scheme.open_run(folder))["final"]["rounds"][0]["folder"]
        self.place(folder, again, **local)
        self.assertIn("Walk the scenarios", self.go(folder))
        scheme.stop_run(folder)
        self.assertIn("Find where the pushed change runs", self.go(folder))
        self.place(folder, again, **local)
        self.go(folder)
        self.walk(folder, again)
        released: list[int] = []
        with mock.patch.object(common, "release_stands", side_effect=lambda _folders: released.append(1)):
            self.assertIn("## Step closeout", self.go(folder))
        self.assertTrue(released)
        self.assertEqual(stand_place.read(folder / again / stand_place.STAND_FILE)["status"], "none")

    def test_reviews_that_move_at_once_do_not_meet(self) -> None:
        folder, _ = self.start()
        work = str(folder / steps_develop.WORK_DIR)
        runs = [scheme.open_run(scheme.create(
            "review-task", target=None, workspace=work, size="small", vendor=self.launches[name]["vendor"], ceiling=None, headless=True,
            run_dir=str(folder / name), project=None, options=self.launches[name]["options"]))
            for name in ("review", "review-2") if not (folder / name / scheme.RUN_FILE).unlink()]
        limit = {"execution_status": "failed", "error": {"type": "worker_turn", "message": "You've hit your usage limit."}}
        landed = []
        for run in runs:
            sent: list[common.Job] = []

            def send(job: common.Job, _name: str) -> dict[str, Any]:
                sent.append(job)
                return limit if len(sent) == 1 else {"execution_status": "completed", "output": {}}

            replacing.dispatch(run, run.job(steps_review._review_step(run)), "review", "The review", send,
                               beside=lambda: steps_review._beside(run))
            landed.append((sent[-1].vendor, sent[-1].model))
        self.assertEqual([vendor for vendor, _model in landed], ["claude", "claude"])
        self.assertNotEqual(*landed)

    def test_a_recording_nobody_judged_is_named_in_the_report(self) -> None:
        self.unwatched = {"final-1-recording": "no frames and no screenshots"}
        folder, _ = self.start(visible_change=True)
        self.place(folder, "final-1")
        self.go(folder)
        self.walk(folder, "final-1")
        printed = self.go(folder)
        self.assertIn("> Nobody judged the recording in final-1: no frames and no screenshots.", printed)

    def test_a_question_at_the_place_leaves_the_round_without_one(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder, _ = self.start()
        (folder / scheme.QUESTION_FILE).write_text("Which stand?\n", encoding="utf-8")
        self.assertIn("## Step closeout", self.go(folder))
        self.assertEqual(stand_place.read(folder / "final-1" / stand_place.STAND_FILE)["status"], "none")
        self.assertNotIn("Where the change runs", self.prompts["fix-round-1-review-F1"])

    def test_a_place_the_chat_gave_up_leaves_no_stand_behind(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        folder, _ = self.start()
        (folder / scheme.QUESTION_FILE).write_text("Which stand?\n", encoding="utf-8")
        released: list[bool] = []
        with mock.patch.object(common, "release_stands",
                               side_effect=lambda _folders: released.append("fix-round-1-review-F1" in self.prompts)):
            self.go(folder)
        self.assertFalse(released[0])

    def test_a_failed_scenario_and_a_red_check_go_into_one_fix_and_the_walk_is_made_again(self) -> None:
        self.checks_answers = [[{"name": "ci", "bucket": "fail", "state": "FAILURE"}]]
        folder, _ = self.start(visible_change=True)
        self.place(folder, "final-1")
        self.assertIn("Walk the scenarios on the pushed change", self.go(folder))
        self.walk(folder, "final-1", "failed")
        printed = self.go(folder)
        self.assertIn("The scenario fails: Save twice", self.prompts["fix-2"])
        self.assertIn("ci: FAILURE", self.prompts["fix-2"])
        self.assertEqual(self.events.count("worker:fix-2"), 1)
        self.assertIn(str(folder / "final-2" / stand_place.STAND_FILE), printed)
        self.place(folder, "final-2")
        self.go(folder)
        self.walk(folder, "final-2", name="Another scenario")
        self.assertIn("the last walk also had Save twice", self.go(folder))
        self.walk(folder, "final-2")
        self.assertIn("## Step closeout", self.go(folder))
        self.assertEqual(self.record(folder, "final-check")["pushes"], 2)

    def test_a_scenario_that_still_fails_after_the_last_push_is_open_in_the_report_of_the_stop(self) -> None:
        folder, _ = self.start(visible_change=True)
        for number in (1, 2, 3):
            self.place(folder, f"final-{number}")
            self.go(folder)
            self.walk(folder, f"final-{number}", "failed")
            if number < 3:
                self.go(folder)
        self.go(folder, scheme.EXIT_STOP)
        self.assertEqual([row["id"] for row in develop_fix.open_at_stop(scheme.open_run(folder))], ["final-3/S1"])

    def test_the_recording_is_judged_and_what_it_shows_is_judged_anew_by_the_next_walk(self) -> None:
        self.review_claims = {"final-1-recording": [confirmed("F1", "The label is cut off")]}
        folder, _ = self.start(visible_change=True)
        self.place(folder, "final-1")
        self.go(folder)
        self.walk(folder, "final-1")
        self.go(folder)
        options = self.launches["final-1-recording"]["options"]
        self.assertEqual(options["recording"], str(folder / "final-1"))
        self.assertIn("The label is cut off", self.prompts["fix-2"])
        self.place(folder, "final-2")
        self.go(folder)
        self.walk(folder, "final-2")
        self.assertIn("## Step closeout", self.go(folder))
        self.assertNotIn("dispatch:fix-round-2-final-1-recording-F1", self.events)

    def gap(self, claim_id: str = "F1", verdict: str = "confirmed") -> dict[str, Any]:
        claim = {**confirmed(claim_id, "Password reset is not recorded"), "about": "recording"}
        claim["result"]["verdict"] = verdict
        return claim

    def record_again(self, folder: Path, name: str, **changes: Any) -> None:
        self.place(folder, name)
        self.assertIn("Walk the scenarios", self.go(folder))
        self.walk(folder, name, **changes)

    def test_a_case_the_recording_lacks_is_recorded_again_without_a_fix_or_a_push(self) -> None:
        label = {**confirmed("F3", "A label is cut off"), "severity": "P3"}
        self.review_claims = {"final-1-recording": [self.gap(), self.gap("F2", "could_not_check"), label]}
        folder, _ = self.start(visible_change=True)
        self.record_again(folder, "final-1")
        self.assertIn("Find where the pushed change runs", self.go(folder))
        self.place(folder, "final-1-repeat-1")
        printed = self.go(folder)
        self.assertIn(evidence.MISSING_FILE, printed)
        self.assertIn("Password reset is not recorded",
                      (folder / "final-1-repeat-1" / evidence.MISSING_FILE).read_text())
        self.walk(folder, "final-1-repeat-1", cases=[
            {"surface": "reset", "outcome": outcome, "case": "a new case", "reason": "no mail server"}
            for outcome in ("success", "failure")])
        self.assertIn("the last walk also had form: the last save wins", self.go(folder))
        self.walk(folder, "final-1-repeat-1")
        printed = self.go(folder)
        self.assertIn("## Step closeout", printed)
        self.assertIn(str(folder / "final-1-repeat-1" / evidence.EVIDENCE_FILE), printed)
        self.assertNotIn(str(folder / "final-1" / evidence.EVIDENCE_FILE), printed)
        self.assertIn("final-1-recording/F3", (folder / develop_fix.NOT_FIXED_FILE).read_text(encoding="utf-8"))
        self.assertIn("final-1-repeat-1-recording", self.launches)
        self.assertNotIn("worker:fix-2", self.events)
        self.assertEqual(develop_work.state_of(scheme.open_run(folder))["pushes"], 1)
        self.assertTrue(any("did not confirm it (could_not_check)" in mark for mark in scheme.open_run(folder).data["marks"]))

    def test_a_recording_incomplete_after_two_repeats_is_a_question_that_names_the_case(self) -> None:
        names = ("final-1", "final-1-repeat-1", "final-1-repeat-2")
        self.review_claims = {f"{name}-recording": [self.gap()] for name in (*names, "final-1-answered-1")}
        folder, _ = self.start(visible_change=True)
        for name in names[:-1]:
            self.record_again(folder, name)
            self.go(folder)
        self.record_again(folder, names[-1])
        self.assertNotIn("## Step closeout", self.go(folder, scheme.EXIT_STOP))
        self.assertIn("The recording still lacks, after 2 repeats: Password reset is not recorded",
                      scheme.open_run(folder).data["question"])
        self.assertNotIn("worker:fix-2", self.events)
        self.assertEqual(self.answer(folder, "the mail server works now"), scheme.EXIT_DONE)
        self.record_again(folder, "final-1-answered-1")
        self.go(folder)
        self.record_again(folder, "final-1-answered-1-repeat-1")
        self.assertIn("## Step closeout", self.go(folder))

    def incomplete_after_repeats(self, *more: dict[str, Any]) -> Path:
        """A run stopped because each of three recordings of one head lacks the same case and shows `more`."""
        names = ("final-1", "final-1-repeat-1", "final-1-repeat-2")
        self.review_claims.update({f"{name}-recording": [self.gap(), *more] for name in names})
        folder, _ = self.start(visible_change=True)
        for name in names:
            self.record_again(folder, name)
            self.go(folder, scheme.EXIT_STOP if name == names[-1] else scheme.EXIT_DONE)
        return folder

    def test_what_the_recordings_of_one_head_say_again_is_counted_once_and_goes_with_the_next_fix(self) -> None:
        label = {**confirmed("F3", "A label is cut off"), "severity": "P3", "check_run": "read it", "base_behaviour": "whole"}
        self.review_claims = {"final-1-answered-1-recording": [confirmed("F4", "The old value wins")]}
        folder = self.incomplete_after_repeats(label)
        report = folder / develop_fix.NOT_FIXED_FILE
        self.assertEqual([row["id"] for row in yaml.safe_load(report.read_text())], ["final-1-repeat-2-recording/F3"])
        # What the recording after the answer shows anew is asked with that answer before it is fixed.
        self.recheck_verdicts = {"fix-round-1-final-1-answered-1-recording-F4": "confirmed"}
        self.answer(folder, "the mail server works now")
        self.record_again(folder, "final-1-answered-1")
        self.go(folder)
        self.record_again(folder, "final-2")
        self.assertIn("## Step closeout", self.go(folder))
        self.assertNotIn("A label is cut off", report.read_text(encoding="utf-8"))

    def test_only_a_watched_recording_shows_that_what_one_lacked_is_there(self) -> None:
        self.review_claims = {"final-1-recording": [self.gap()]}
        self.unwatched = {"final-1-repeat-1-recording": "no frames and no screenshots"}
        folder, _ = self.start(visible_change=True)
        for name in ("final-1", "final-1-repeat-1"):
            self.record_again(folder, name)
            self.go(folder)
        self.place(folder, "final-1-repeat-2")
        self.go(folder)
        self.assertIn("Password reset is not recorded", (folder / "final-1-repeat-2" / evidence.MISSING_FILE).read_text())
        (folder / "final-1-repeat-2" / evidence.EVIDENCE_FILE).write_text("status: skipped\nreason: preview down\n",
                                                                           encoding="utf-8")
        self.go(folder, scheme.EXIT_STOP)
        self.assertIn("The recording still lacks, after 2 repeats: Password reset is not recorded",
                      scheme.open_run(folder).data["question"])

    def test_an_open_defect_stops_the_run_before_a_recording_is_repeated(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")], "final-1-recording": [self.gap()]}
        self.recheck_verdicts = {"fix-round-1-review-F1": "could_not_check"}
        folder, _ = self.start(visible_change=True)
        self.record_again(folder, "final-1")
        self.go(folder, scheme.EXIT_STOP)
        question = scheme.open_run(folder).data["question"]
        self.assertIn("review/F1 [P1] The old value wins: could_not_check", question)
        self.assertIn("The recording still lacks: Password reset is not recorded", question)
        # The fix goes first: the code nobody has changed is not walked again.
        self.answer(folder, "fix it\nnext: fix")
        self.go(folder)
        self.assertIn("worker:fix-2", self.events)
        self.assertFalse((folder / "final-1-answered-1" / evidence.EVIDENCE_FILE).exists())
        self.assertNotIn("final-1-answered-1-recording", self.launches)

    def test_a_defect_is_fixed_first_and_the_recording_after_it_covers_the_missing_case(self) -> None:
        self.review_claims = {"final-1-recording": [self.gap(), confirmed("F2", "The label is cut off")]}
        folder, _ = self.start(visible_change=True)
        self.record_again(folder, "final-1")
        self.go(folder)
        self.assertNotIn("Password reset is not recorded", self.prompts["fix-2"])
        self.place(folder, "final-2")
        self.assertIn("Walk the scenarios", self.go(folder))
        self.assertIn("Password reset is not recorded", (folder / "final-2" / evidence.MISSING_FILE).read_text())
        (folder / "final-2" / evidence.EVIDENCE_FILE).write_text("status: not_needed\nreason: no page changed\n",
                                                                  encoding="utf-8")
        self.assertIn("status must be done or skipped", self.go(folder))
        self.walk(folder, "final-2")
        self.assertIn("## Step closeout", self.go(folder))
        self.assertEqual(self.events.count("worker:fix-2"), 1)
        self.assertNotIn("nested:final-1-repeat-1", str(self.events))

    def test_fixes_that_change_nothing_do_not_go_on_for_ever(self) -> None:
        red = [{"name": "ci", "bucket": "fail", "state": "FAILURE"}]
        self.checks_answers = [red] * 9
        answer = {"code": 0, "job": "job-fix", "role": "implementation-worker", "execution_status": "completed",
                  "report": "not reproduced"}
        original = self.worker

        def denies(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            self.places.append(name)
            return original(jobs_dir, job, name, prompt, **kwargs) if name == "implement" else answer

        folder = self.create("small")
        self.drive(folder)
        self.contract(folder)
        with mock.patch.object(common, "dispatch_worker", side_effect=denies), \
                mock.patch.object(develop_final, "_place", self.no_place):
            self.go(folder, scheme.EXIT_STOP)
        self.assertEqual(self.places, ["implement", "fix-2", "fix-3"])
        self.assertIn("Open after 1 push of code and 2 fixes after the first push", scheme.open_run(folder).data["question"])

    def test_a_failure_the_change_did_not_cause_starts_no_fix(self) -> None:
        folder, _ = self.start(visible_change=True)
        self.place(folder, "final-1")
        self.go(folder)
        self.walk(folder, "final-1", "failed", not_this_change="fails on main in the same step")
        self.assertIn("## Step closeout", self.go(folder))
        self.assertNotIn("worker:fix-2", self.events)

    def test_a_walk_nobody_could_make_is_a_question_and_nothing_is_handed_over(self) -> None:
        folder, _ = self.start(visible_change=True)
        self.place(folder, "final-1", status="none", reason="no server is free")
        self.go(folder)
        (folder / "final-1" / evidence.EVIDENCE_FILE).write_text("status: skipped\nreason: no place came up\n", encoding="utf-8")
        printed = self.go(folder, scheme.EXIT_STOP)
        self.assertNotIn("## Step closeout", printed)
        self.assertIn("The scenarios were not walked: no place came up", scheme.open_run(folder).data["question"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            scheme.main("develop-task", ["next", str(folder), "--answer", "the preview works again"])
        again = develop_work.state_of(scheme.open_run(folder))["final"]["rounds"][0]["folder"]
        self.place(folder, again)
        self.go(folder)
        self.walk(folder, again)
        self.assertIn("## Step closeout", self.go(folder))
        self.assertNotIn("worker:fix-2", self.events)

    def test_a_scenario_a_review_could_not_reach_is_walked_though_nothing_is_visible(self) -> None:
        self.warnings = {"review-2": ["Scenario: save while the mail server refuses; an error must be shown"]}
        folder, _ = self.start()
        self.place(folder, "final-1", kind="local", url="http://127.0.0.1:4200")
        self.assertIn("needs `why`", self.go(folder))
        self.place(folder, "final-1", kind="local", url="http://127.0.0.1:4200", why="the mail server has to refuse")
        self.assertIn(develop_final.WARNINGS_FILE, self.go(folder))
        self.assertIn("review-2: Scenario: save while the mail server refuses", (folder / develop_final.WARNINGS_FILE).read_text())
        self.walk(folder, "final-1", ran_on="local")
        self.assertIn("`why` says what the preview could not do", self.go(folder))
        self.walk(folder, "final-1", ran_on="local", why="the mail server has to refuse")
        released: list[int] = []
        with mock.patch.object(common, "release_stands", side_effect=lambda _folders: released.append(self.events.count("gh:pr checks"))):
            self.assertIn("## Step closeout", self.go(folder))
        # The stand is given back before the wait.
        self.assertEqual(released[0], 0)
        self.assertEqual(stand_place.read(folder / "final-1" / stand_place.STAND_FILE)["status"], "none")

    def test_the_review_of_a_fix_holds_no_commit_of_the_target_that_came_after_the_reviews(self) -> None:
        self.review_claims = {"review": [confirmed("F1", "The old value wins")]}
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "fix":
                self.push_elsewhere("target.txt", branch="main")
            return original(jobs_dir, job, name, prompt, **kwargs)

        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            folder, _ = self.start()
        self.place(folder, "final-1")
        self.go(folder)
        options, work = self.launches["fix-round-1-review-1"]["options"], folder / steps_develop.WORK_DIR
        self.assertTrue(options["exact_base"])
        self.assertTrue((work / "target.txt").is_file())
        self.assertEqual(git(work, "diff", "--name-only", options["base"], "HEAD").split(), ["app.py"])

    def test_a_merge_the_author_took_part_in_starts_the_final_check_again(self) -> None:
        original = self.worker

        def worker(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if name == "sync-conflicts":
                (Path(kwargs["read_dirs"][0]) / steps_develop.WORK_DIR / "value.txt").write_text("good\n", encoding="utf-8")
            return original(jobs_dir, job, name, prompt, **kwargs)

        folder, _ = self.start(visible_change=True, wait=[sys.executable, "-c", "print('conflict')"])
        self.place(folder, "final-1")
        self.go(folder)
        self.walk(folder, "final-1")
        self.go(folder)
        self.push_elsewhere("value.txt", branch="main")
        (folder / "checks" / "decision-1.yaml").write_text("{decision: sync, reason: conflict}\n", encoding="utf-8")
        with mock.patch.object(common, "dispatch_worker", side_effect=worker):
            printed = self.go(folder)
        self.assertIn(str(folder / "final-2" / stand_place.STAND_FILE), printed)
        self.assertEqual(develop_work.state_of(scheme.open_run(folder))["pushes"], 2)

    def test_chat_decision_rewalks_skipped_walk_without_push(self) -> None:
        folder, _ = self.start(visible_change=True)
        self.place(folder, "final-1")
        self.go(folder)
        (folder / "final-1" / evidence.EVIDENCE_FILE).write_text("status: skipped\nreason: preview down\n", encoding="utf-8")
        self.go(folder, scheme.EXIT_STOP)
        pushes_before = develop_work.state_of(scheme.open_run(folder))["pushes"]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = scheme.main("develop-task", ["next", str(folder), "--chat-decision", "Preview is up again."])
        self.assertEqual(code, scheme.EXIT_DONE, out.getvalue() + err.getvalue())
        self.assertIn("Find where the pushed change runs", out.getvalue())
        again = develop_work.state_of(scheme.open_run(folder))["final"]["rounds"][0]["folder"]
        self.place(folder, again)
        self.assertIn("Walk the scenarios", self.go(folder))
        self.walk(folder, again)
        self.assertIn("## Step closeout", self.go(folder))
        self.assertEqual(develop_work.state_of(scheme.open_run(folder))["pushes"], pushes_before)


class DevelopLaunchTest(unittest.TestCase):
    def test_project_master_starts_develop_on_the_scheme(self) -> None:
        temp = temp_folder.make(self, "develop-launch-")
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
