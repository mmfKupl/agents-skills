from __future__ import annotations

import argparse
import contextlib
import errno
import io
import json
import os
import shlex
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import closed_folders
import develop_final
import develop_fix
import develop_work
import scheme
import stand_place
import steps_common as common
import steps_develop
import steps_review
import temp_folder
import vendor_routing
import verified_checks
import workflow_context as wctx

SKILLS = Path(__file__).resolve().parents[2] / "skills"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout


def counter_check(name: str, counter_file: Path, *, payload: str = "PASS_BODY", sleep_seconds: float = 0.0,
                  exit_code: int = 0, cwd: str = ".") -> dict[str, Any]:
    script = (
        "import fcntl, pathlib, sys, time; "
        f"p = pathlib.Path({str(counter_file)!r}); "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        f"time.sleep({sleep_seconds!r}); "
        "fh = p.open('a+', encoding='utf-8'); "
        "fcntl.flock(fh.fileno(), fcntl.LOCK_EX); "
        "fh.write('1\\n'); fh.flush(); fh.close(); "
        f"print({payload!r}); sys.exit({exit_code!r})"
    )
    return {"name": name, "cwd": cwd, "argv": [sys.executable, "-c", script]}


def count_runs(counter_file: Path) -> int:
    if not counter_file.is_file():
        return 0
    return len(counter_file.read_text(encoding="utf-8").splitlines())


class VerifiedChecksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = temp_folder.make(self, "verified-checks-")
        self.repo = self.temp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        (self.repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.repo / "sub").mkdir()
        (self.repo / "sub" / "mod.py").write_text("X = 1\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "checkout", "-qb", "feature")
        (self.repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        git(self.repo, "commit", "-qam", "change-1")
        scheme._reset_stop_for_tests()
        self.addCleanup(scheme._reset_stop_for_tests)
        for patcher in (
            mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(SKILLS)}),
            mock.patch.object(common.projects, "home", return_value=self.temp / "no-home"),
            mock.patch.object(vendor_routing, "is_vendor_installed", return_value=True),
            mock.patch.object(common, "below_reserve", return_value=None),
            mock.patch.object(common, "release_stands"),
            mock.patch.object(stand_place, "silent", return_value=None),
            mock.patch.object(steps_review.run_dispatch, "populate_worktree_dependencies"),
            mock.patch.object(steps_review.agent_vendors, "home_vendor", return_value="claude"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _prepare_review(self, run_dir: Path, checks_file: Path, *, for_develop: bool = True,
                        results_file: Path | None = None, pair_role: str | None = None,
                        stand_file: Path | None = None,
                        vendor: str = "gemini") -> tuple[scheme.Run, dict[str, scheme.Step]]:
        options: dict[str, Any] = {
            "request_file": None, "notes_file": None, "checks_file": str(checks_file),
            "decisions_file": None, "pair_role": pair_role, "for_develop": for_develop,
            "base": "main",
        }
        if results_file is not None:
            options["checks_results_file"] = str(results_file)
        if stand_file is not None:
            options["stand_file"] = str(stand_file)
        folder = scheme.create("review-task", target=None, workspace=str(self.repo), size="small",
                               vendor=vendor, ceiling=None, headless=False, run_dir=str(run_dir),
                               project=None, options=options)
        run = scheme.open_run(folder)
        steps = {step.name: step for step in run.scheme.steps}
        steps_review.context(run, steps["context"])
        steps_review.checkout(run, steps["checkout"])
        return run, steps

    def test_two_sibling_reviews_of_one_commit_run_commands_once(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        (parent / scheme.RUN_FILE).write_text("skill: develop-task\n", encoding="utf-8")
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter, payload="FULL_LOG_LINE")]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        run1, steps1 = self._prepare_review(parent / "review", checks, results_file=results_file, vendor="gemini")
        run2, steps2 = self._prepare_review(parent / "review-2", checks, results_file=results_file, vendor="codex")

        out1 = steps_review.tests(run1, steps1["tests"])
        out2 = steps_review.tests(run2, steps2["tests"])

        self.assertEqual(count_runs(counter), 1)
        self.assertEqual((out1["ran_checks"], out1["reused_checks"]), (1, 0))
        self.assertEqual((out2["ran_checks"], out2["reused_checks"]), (0, 1))
        self.assertEqual(out2["reused_from"], "review/tests")

        head = git(self.repo, "rev-parse", "HEAD").strip()[:10]
        tests1 = (parent / "review" / "tests.md").read_text(encoding="utf-8")
        tests2 = (parent / "review-2" / "tests.md").read_text(encoding="utf-8")
        self.assertNotIn("Reused passed results", tests1)
        self.assertIn("Reused passed results", tests2)
        self.assertIn("review/tests", tests2)
        self.assertIn(head, tests2)
        self.assertIn(f"(reused from review/tests on {head})", tests2)

        log2 = parent / "review-2" / steps_review.TESTS_OUTPUT_DIR / "1-unit.log"
        self.assertTrue(log2.is_file())
        self.assertIn("FULL_LOG_LINE", log2.read_text(encoding="utf-8"))
        self.assertIn(str(log2), tests2)
        self.assertNotIn(str(parent / verified_checks.VERIFY_OUTPUT_DIR), tests2)

    def test_different_commit_runs_commands_again(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        run1, steps1 = self._prepare_review(parent / "review", checks, results_file=results_file)
        steps_review.tests(run1, steps1["tests"])
        self.assertEqual(count_runs(counter), 1)

        (self.repo / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
        git(self.repo, "commit", "-qam", "change-2")

        run2, steps2 = self._prepare_review(parent / "review-2", checks, results_file=results_file)
        out2 = steps_review.tests(run2, steps2["tests"])
        self.assertEqual(count_runs(counter), 2)
        self.assertEqual((out2["ran_checks"], out2["reused_checks"]), (1, 0))
        self.assertNotIn("Reused passed results", (parent / "review-2" / "tests.md").read_text(encoding="utf-8"))

    def test_different_command_list_or_changed_command_under_same_name_runs_again(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        checks1 = parent / "checks1.yaml"
        checks1.write_text(yaml.safe_dump([counter_check("unit", counter, payload="v1")]), encoding="utf-8")
        run1, steps1 = self._prepare_review(parent / "review-1", checks1, results_file=results_file)
        steps_review.tests(run1, steps1["tests"])
        self.assertEqual(count_runs(counter), 1)

        # Same check name, different argv
        checks2 = parent / "checks2.yaml"
        checks2.write_text(yaml.safe_dump([counter_check("unit", counter, payload="v2")]), encoding="utf-8")
        run2, steps2 = self._prepare_review(parent / "review-2", checks2, results_file=results_file)
        out2 = steps_review.tests(run2, steps2["tests"])
        self.assertEqual(count_runs(counter), 2)
        self.assertEqual(out2["reused_checks"], 0)

        # Same check name, different cwd
        checks3 = parent / "checks3.yaml"
        checks3.write_text(yaml.safe_dump([counter_check("unit", counter, payload="v1", cwd="sub")]), encoding="utf-8")
        run3, steps3 = self._prepare_review(parent / "review-3", checks3, results_file=results_file)
        out3 = steps_review.tests(run3, steps3["tests"])
        self.assertEqual(count_runs(counter), 3)
        self.assertEqual(out3["reused_checks"], 0)

        # Added second command to list: whole list runs again
        checks4 = parent / "checks4.yaml"
        checks4.write_text(yaml.safe_dump([
            counter_check("unit", counter, payload="v1"),
            counter_check("lint", counter, payload="lint"),
        ]), encoding="utf-8")
        run4, steps4 = self._prepare_review(parent / "review-4", checks4, results_file=results_file)
        out4 = steps_review.tests(run4, steps4["tests"])
        self.assertEqual(count_runs(counter), 5)
        self.assertEqual((out4["ran_checks"], out4["reused_checks"]), (2, 0))

    def test_different_environment_runs_commands_again(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE
        head = git(self.repo, "rev-parse", "HEAD").strip()

        run1, steps1 = self._prepare_review(parent / "review-1", checks, results_file=results_file)
        steps_review.tests(run1, steps1["tests"])
        self.assertEqual(count_runs(counter), 1)

        # Ready stand differs from no stand
        stand1 = parent / "stand-1.yaml"
        stand1.write_text(yaml.safe_dump({
            "status": "ready", "kind": "local", "url": "http://localhost:4200", "head": head, "why": "flag on",
        }), encoding="utf-8")
        run2, steps2 = self._prepare_review(parent / "review-2", checks, results_file=results_file, stand_file=stand1)
        out2 = steps_review.tests(run2, steps2["tests"])
        self.assertEqual(count_runs(counter), 2)
        self.assertEqual(out2["reused_checks"], 0)

        # Sibling with the same stand reuses
        run3, steps3 = self._prepare_review(parent / "review-3", checks, results_file=results_file, stand_file=stand1)
        out3 = steps_review.tests(run3, steps3["tests"])
        self.assertEqual(count_runs(counter), 2)
        self.assertEqual(out3["reused_checks"], 1)

        with mock.patch.dict(os.environ, {"PATH": f"{parent / 'other-bin'}{os.pathsep}{os.environ.get('PATH', '')}"}):
            run4, steps4 = self._prepare_review(parent / "review-4", checks, results_file=results_file)
            out4 = steps_review.tests(run4, steps4["tests"])
        self.assertEqual(count_runs(counter), 3)
        self.assertEqual(out4["reused_checks"], 0)

        with mock.patch.dict(os.environ, {"CHROME_BIN": "/opt/other-chrome"}):
            run5, steps5 = self._prepare_review(parent / "review-5", checks, results_file=results_file)
            out5 = steps_review.tests(run5, steps5["tests"])
        self.assertEqual(count_runs(counter), 4)
        self.assertEqual(out5["reused_checks"], 0)

        bad_stand = parent / "bad-stand.yaml"
        bad_stand.write_text("status: ready\nkind: local\nurl: http://localhost:4200\nalso: not-a-list\n", encoding="utf-8")
        run6, steps6 = self._prepare_review(parent / "review-6", checks, results_file=results_file, stand_file=bad_stand)
        out6 = steps_review.tests(run6, steps6["tests"])
        self.assertEqual(count_runs(counter), 5)
        self.assertEqual(out6["reused_checks"], 0)

    def test_environment_key_hashes_full_env_excludes_volatile_vars_and_drops_setup(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        with mock.patch.dict(os.environ, {"CUSTOM_CHECK_SECRET": "SUPER_SECRET_VALUE_999", "SHLVL": "1", "TMPDIR": "/tmp/a"}):
            run1, steps1 = self._prepare_review(parent / "review-1", checks, results_file=results_file)
            steps_review.tests(run1, steps1["tests"])
        self.assertEqual(count_runs(counter), 1)
        stored_text = results_file.read_text(encoding="utf-8")
        self.assertNotIn("SUPER_SECRET_VALUE_999", stored_text)
        self.assertNotIn("setup:", stored_text)

        with mock.patch.dict(os.environ, {
            "CUSTOM_CHECK_SECRET": "SUPER_SECRET_VALUE_999",
            "PWD": "/other/pwd",
            "OLDPWD": "/other/oldpwd",
            "SHLVL": "9",
            "_": "/usr/bin/other",
            "TMPDIR": "/tmp/b",
            "TERM_SESSION_ID": "term-xyz",
            "CLAUDE_CODE_SESSION_ID": "claude-xyz",
            "ANTIGRAVITY_CONVERSATION_ID": "agy-xyz",
        }):
            run2, steps2 = self._prepare_review(parent / "review-2", checks, results_file=results_file)
            out2 = steps_review.tests(run2, steps2["tests"])
        self.assertEqual(count_runs(counter), 1)
        self.assertEqual((out2["ran_checks"], out2["reused_checks"]), (0, 1))

        with mock.patch.dict(os.environ, {"CUSTOM_CHECK_SECRET": "DIFFERENT_SECRET_000"}):
            run3, steps3 = self._prepare_review(parent / "review-3", checks, results_file=results_file)
            out3 = steps_review.tests(run3, steps3["tests"])
        self.assertEqual(count_runs(counter), 2)
        self.assertEqual((out3["ran_checks"], out3["reused_checks"]), (1, 0))
        self.assertNotIn("DIFFERENT_SECRET_000", results_file.read_text(encoding="utf-8"))

        env_key = verified_checks.environment_key()
        assert env_key is not None
        self.assertNotIn("setup", env_key)
        self.assertIn("env_hash", env_key)

    def test_result_older_than_commit_is_not_reused(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE
        head = git(self.repo, "rev-parse", "HEAD").strip()
        tree = git(self.repo, "rev-parse", "HEAD^{tree}").strip()
        log_file = parent / "old.log"
        log_file.write_text("stale\n", encoding="utf-8")
        cmds = verified_checks.commands_key(yaml.safe_load(checks.read_text(encoding="utf-8")))
        assert cmds is not None
        wctx.save_yaml_atomic(results_file, {
            "version": 1,
            "entries": [{
                "status": "passed",
                "origin": "checkout",
                "head_sha": head,
                "tree_sha": tree,
                "commands": cmds,
                "environment": verified_checks.environment_key(),
                "source": "review/tests",
                "finished": "2000-01-01T00:00:00Z",
                "results": [{"name": "unit", **cmds[0], "code": "0", "log": str(log_file)}],
            }],
        })
        run, steps = self._prepare_review(parent / "review-fresh", checks, results_file=results_file)
        out = steps_review.tests(run, steps["tests"])
        self.assertEqual(count_runs(counter), 1)
        self.assertEqual((out["ran_checks"], out["reused_checks"]), (1, 0))

    def test_red_partial_and_interrupted_results_are_never_reused(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([
            counter_check("first", counter, exit_code=0),
            counter_check("second", counter, exit_code=1),
        ]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        # Red run (first passes, second fails): nothing recorded; sibling reruns both
        run1, steps1 = self._prepare_review(parent / "review-red-1", checks, results_file=results_file)
        steps_review.tests(run1, steps1["tests"])
        self.assertEqual(count_runs(counter), 2)

        run2, steps2 = self._prepare_review(parent / "review-red-2", checks, results_file=results_file)
        out2 = steps_review.tests(run2, steps2["tests"])
        self.assertEqual(count_runs(counter), 4)
        self.assertEqual(out2["reused_checks"], 0)

        # Interrupted mid-list: raises _Stopped and records nothing
        ok_checks = parent / "ok-checks.yaml"
        ok_checks.write_text(yaml.safe_dump([
            counter_check("a", counter),
            counter_check("b", counter),
        ]), encoding="utf-8")
        run3, steps3 = self._prepare_review(parent / "review-int", ok_checks, results_file=results_file)
        real_run_check = steps_review._run_check
        calls = 0

        def stop_after_first(folder: Path, check: dict[str, Any]) -> dict[str, str]:
            nonlocal calls
            calls += 1
            res = real_run_check(folder, check)
            if calls == 1:
                scheme.run_dispatch._STOPPING.set()
            return res

        with mock.patch.object(steps_review, "_run_check", side_effect=stop_after_first):
            with self.assertRaises(scheme._Stopped):
                steps_review.tests(run3, steps3["tests"])
        scheme._reset_stop_for_tests()
        self.assertEqual(count_runs(counter), 5)

        # Next review must NOT reuse the interrupted partial run
        run4, steps4 = self._prepare_review(parent / "review-after-int", ok_checks, results_file=results_file)
        out4 = steps_review.tests(run4, steps4["tests"])
        self.assertEqual(count_runs(counter), 7)
        self.assertEqual((out4["ran_checks"], out4["reused_checks"]), (2, 0))

        # Manually crafted non-passed / partial / missing-log entries are rejected
        head = git(self.repo, "rev-parse", "HEAD").strip()
        tree = git(self.repo, "rev-parse", "HEAD^{tree}").strip()
        bad_log = parent / "gone.log"
        env = verified_checks.environment_key()
        cmds = verified_checks.commands_key(yaml.safe_load(ok_checks.read_text(encoding="utf-8")))
        wctx.save_yaml_atomic(results_file, {
            "version": 1,
            "entries": [
                {"status": "failed", "origin": "checkout", "head_sha": head, "tree_sha": tree, "commands": cmds, "environment": env,
                 "source": "bad", "finished": "2026-01-01T00:00:00Z", "results": []},
                {"status": "partial", "origin": "checkout", "head_sha": head, "tree_sha": tree, "commands": cmds, "environment": env,
                 "source": "bad", "finished": "2026-01-01T00:00:00Z", "results": []},
                {"status": "interrupted", "origin": "checkout", "head_sha": head, "tree_sha": tree, "commands": cmds, "environment": env,
                 "source": "bad", "finished": "2026-01-01T00:00:00Z", "results": []},
                {"status": "passed", "origin": "checkout", "head_sha": head, "tree_sha": tree, "commands": cmds, "environment": env,
                 "source": "bad", "finished": "2026-01-01T00:00:00Z",
                 "results": [{"name": "a", **cmds[0], "code": "0", "log": str(bad_log)},
                             {"name": "b", **cmds[1], "code": "0", "log": str(bad_log)}]},
            ],
        })
        run5, steps5 = self._prepare_review(parent / "review-after-bad", ok_checks, results_file=results_file)
        out5 = steps_review.tests(run5, steps5["tests"])
        self.assertEqual(count_runs(counter), 9)
        self.assertEqual(out5["reused_checks"], 0)

    def test_standalone_review_and_cross_pair_keep_running_checks(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        seed, seed_steps = self._prepare_review(parent / "seed", checks, for_develop=True, results_file=results_file)
        steps_review.tests(seed, seed_steps["tests"])
        self.assertEqual(count_runs(counter), 1)
        self.assertTrue(results_file.is_file())

        s1, st1 = self._prepare_review(self.temp / "solo-1", checks, for_develop=False, results_file=results_file)
        s2, st2 = self._prepare_review(self.temp / "solo-2", checks, for_develop=False, results_file=results_file)
        out_s1 = steps_review.tests(s1, st1["tests"])
        out_s2 = steps_review.tests(s2, st2["tests"])
        self.assertEqual(count_runs(counter), 3)
        self.assertEqual((out_s1["reused_checks"], out_s2["reused_checks"]), (0, 0))

        def run_until_tests(run: scheme.Run) -> int:
            steps = {step.name: step for step in run.scheme.steps}
            steps_review.context(run, steps["context"])
            steps_review.checkout(run, steps["checkout"])
            steps_review.tests(run, steps["tests"])
            run.data.update(status="completed", report_path=str(run.dir / scheme.REPORT_FILE))
            (run.dir / scheme.REPORT_FILE).write_text("ok\n", encoding="utf-8")
            run.save()
            return scheme.EXIT_DONE

        args = argparse.Namespace(
            target=None, workspace=str(self.repo), size="small", vendor="claude", tier_ceiling=None,
            run_dir=str(self.temp / "pair"), project=None, request_file=None, notes_file=None,
            checks_file=str(checks), decisions_file=None, scope_file=None, ticket_file=None,
            pair_role=None, cross=True, no_analysis=True, for_develop=False, base="main", pr=None,
        )
        with mock.patch.object(steps_review.scheme, "drive", side_effect=run_until_tests):
            code, _ = steps_review.run_pair(args)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(count_runs(counter), 5)
        for sub, _ in steps_review.PAIR_DIRS:
            self.assertNotIn("Reused passed results", (self.temp / "pair" / sub / "tests.md").read_text(encoding="utf-8"))

    def test_old_run_folder_without_new_options_works(self) -> None:
        parent = self.temp / "old-dev"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        head = git(self.repo, "rev-parse", "HEAD").strip()
        base = git(self.repo, "merge-base", "main", "HEAD").strip()

        # Hand-craft a run folder matching pre-change-3 d5585fc on disk (no checks_results_file, no checks_env)
        old_dir = parent / "review"
        (old_dir / scheme.STEPS_DIR).mkdir(parents=True)
        checkout_dir = old_dir / steps_review.CHECKOUT_DIR
        git(self.repo, "worktree", "add", "--detach", str(checkout_dir), head)
        self.addCleanup(lambda: subprocess.run(
            ["git", "-C", str(self.repo), "worktree", "remove", "--force", str(checkout_dir)],
            capture_output=True, check=False,
        ))
        wctx.save_yaml_atomic(old_dir / scheme.RUN_FILE, {
            "kind": scheme.RUN_KIND,
            "skill": "review-task",
            "size": "small",
            "target": None,
            "workspace": str(self.repo.resolve()),
            "vendor": "gemini",
            "mode": "headless",
            "ceiling": None,
            "project": None,
            "status": "running",
            "created": "2026-12-20T00:00:00Z",
            "options": {
                "base": base,
                "checks_file": str(checks),
                "request_file": None,
                "notes_file": None,
                "decisions_file": None,
                "pair_role": None,
                "for_develop": True,
                "ticket": None,
                "main_vendor": "claude",
                "scope_file": None,
                "ticket_file": None,
                "before_merge": None,
            },
            "marks": [],
            "warnings": [],
            "seated": True,
            "lower_models": False,
            "review": {"repo": str(self.repo.resolve()), "base": base, "head": head, "pr": None},
        })
        wctx.save_yaml_atomic(old_dir / scheme.STEPS_DIR / "01-context.yaml", {"status": "done"})
        wctx.save_yaml_atomic(old_dir / scheme.STEPS_DIR / "02-checkout.yaml", {"status": "done"})

        run = scheme.open_run(old_dir)
        steps = {step.name: step for step in run.scheme.steps}
        out = steps_review.tests(run, steps["tests"])
        self.assertEqual(count_runs(counter), 1)
        self.assertEqual((out["ran_checks"], out["reused_checks"]), (1, 0))
        self.assertIn("- unit: passed, exit 0", (old_dir / "tests.md").read_text(encoding="utf-8"))

    def test_concurrent_reviews_run_once_and_never_read_half_written_result(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        large_payload = "CHUNK-" + ("X" * 20000) + "-END"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([
            counter_check("unit", counter, payload=large_payload, sleep_seconds=0.25),
        ]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        run1, steps1 = self._prepare_review(parent / "review", checks, results_file=results_file, vendor="gemini")
        run2, steps2 = self._prepare_review(parent / "review-2", checks, results_file=results_file, vendor="codex")

        barrier = threading.Barrier(2)
        outcomes: list[dict[str, Any]] = []
        errors: list[BaseException] = []

        def worker(run: scheme.Run, steps: dict[str, scheme.Step]) -> None:
            try:
                barrier.wait(timeout=5)
                outcomes.append(steps_review.tests(run, steps["tests"]))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=(run1, steps1))
        t2 = threading.Thread(target=worker, args=(run2, steps2))
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(count_runs(counter), 1)
        self.assertEqual(sorted((o["ran_checks"], o["reused_checks"]) for o in outcomes), [(0, 1), (1, 0)])
        for sub in ("review", "review-2"):
            log = parent / sub / steps_review.TESTS_OUTPUT_DIR / "1-unit.log"
            content = log.read_text(encoding="utf-8")
            self.assertIn(large_payload, content)
        reused_texts = [
            "Reused passed results" in (parent / sub / "tests.md").read_text(encoding="utf-8")
            for sub in ("review", "review-2")
        ]
        self.assertEqual(reused_texts.count(True), 1)

    def test_stop_while_sibling_waits_on_lock_does_not_start_checks(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        run_wait, steps_wait = self._prepare_review(parent / "review-2", checks, results_file=results_file)
        waiting_started = threading.Event()
        caught: list[BaseException] = []

        def waiter() -> None:
            try:
                waiting_started.set()
                steps_review.tests(run_wait, steps_wait["tests"])
            except BaseException as exc:  # noqa: BLE001
                caught.append(exc)

        with verified_checks._acquire_lock(results_file) as lock_error:
            self.assertIsNone(lock_error)
            t = threading.Thread(target=waiter)
            t.start()
            waiting_started.wait(timeout=5)
            time.sleep(0.1)
            scheme.run_dispatch._STOPPING.set()
            t.join(timeout=5)
            self.assertFalse(t.is_alive())

        self.assertEqual(len(caught), 1)
        self.assertIsInstance(caught[0], scheme._Stopped)
        self.assertEqual(count_runs(counter), 0)

    def test_uncommitted_file_disables_recording_and_reuse(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        # Check passes ONLY when untracked helper.txt exists
        script = (
            "import fcntl, pathlib, sys; "
            f"p = pathlib.Path({str(counter)!r}); "
            "fh = p.open('a+', encoding='utf-8'); fcntl.flock(fh.fileno(), fcntl.LOCK_EX); "
            "fh.write('1\\n'); fh.close(); "
            "sys.exit(0 if pathlib.Path('helper.txt').is_file() else 1)"
        )
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([{"name": "needs-helper", "cwd": ".", "argv": [sys.executable, "-c", script]}]),
                          encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        # Tree with untracked helper.txt is NOT clean
        (self.repo / "helper.txt").write_text("secret\n", encoding="utf-8")
        self.assertFalse(verified_checks.is_clean_tree(self.repo))

        # Even if a review checkout somehow had an untracked file, it must neither record nor reuse
        run1, steps1 = self._prepare_review(parent / "review", checks, results_file=results_file)
        (parent / "review" / steps_review.CHECKOUT_DIR / "helper.txt").write_text("secret\n", encoding="utf-8")
        out1 = steps_review.tests(run1, steps1["tests"])
        self.assertEqual(count_runs(counter), 1)
        self.assertEqual(out1["ran_checks"], 1)
        self.assertFalse(results_file.exists())

        # Clean sibling checkout has no helper.txt -> runs fresh and catches the failure!
        run2, steps2 = self._prepare_review(parent / "review-2", checks, results_file=results_file)
        out2 = steps_review.tests(run2, steps2["tests"])
        self.assertEqual(count_runs(counter), 2)
        self.assertEqual(out2["reused_checks"], 0)
        self.assertIn("failed, exit 1", (parent / "review-2" / "tests.md").read_text(encoding="utf-8"))

        # __pycache__ alone does not make a tree dirty
        (self.repo / "helper.txt").unlink()
        cache = self.repo / "__pycache__"
        cache.mkdir()
        (cache / "app.cpython-312.pyc").write_bytes(b"pyc")
        self.assertTrue(verified_checks.is_clean_tree(self.repo))

    def test_red_lock_holder_lets_waiting_siblings_run_in_parallel_without_reusing_red(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter, exit_code=1)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        runs = [
            self._prepare_review(parent / name, checks, results_file=results_file, vendor=vendor)
            for name, vendor in (("review", "gemini"), ("review-2", "codex"), ("review-3", "claude"))
        ]
        real_run_check = steps_review._run_check
        start_barrier = threading.Barrier(3)
        parallel_barrier = threading.Barrier(2)
        call_lock = threading.Lock()
        call_index = 0

        def instrumented_check(folder: Path, check: dict[str, Any]) -> dict[str, str]:
            nonlocal call_index
            with call_lock:
                call_index += 1
                idx = call_index
            if idx == 1:
                time.sleep(0.15)
            else:
                # Siblings 2 and 3 must overlap in time; sequential execution times out here.
                parallel_barrier.wait(timeout=2.0)
            return real_run_check(folder, check)

        outcomes: list[dict[str, Any]] = []
        errors: list[BaseException] = []

        def worker(run: scheme.Run, steps: dict[str, scheme.Step]) -> None:
            try:
                start_barrier.wait(timeout=5)
                outcomes.append(steps_review.tests(run, steps["tests"]))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(steps_review, "_run_check", side_effect=instrumented_check):
            threads = [threading.Thread(target=worker, args=pair) for pair in runs]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertEqual(len(outcomes), 3)
        self.assertEqual(count_runs(counter), 3)
        self.assertTrue(all(o["ran_checks"] == 1 and o["reused_checks"] == 0 for o in outcomes))
        for name in ("review", "review-2", "review-3"):
            text = (parent / name / "tests.md").read_text(encoding="utf-8")
            self.assertIn("failed, exit 1", text)
            self.assertNotIn("Reused passed results", text)

    def test_flaky_red_key_stays_marked_never_reused_and_later_reviews_run_in_parallel(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        run_a, steps_a = self._prepare_review(parent / "a", checks, results_file=results_file, vendor="gemini")
        run_b, steps_b = self._prepare_review(parent / "b", checks, results_file=results_file, vendor="codex")
        run_c, steps_c = self._prepare_review(parent / "c", checks, results_file=results_file, vendor="claude")
        run_d, steps_d = self._prepare_review(parent / "d", checks, results_file=results_file, vendor="gemini")
        run_e, steps_e = self._prepare_review(parent / "e", checks, results_file=results_file, vendor="codex")

        real_run_check = steps_review._run_check
        bc_barrier = threading.Barrier(2)
        de_barrier = threading.Barrier(2)
        fail_dirs = {"a", "c"}

        def flaky_check(folder: Path, check: dict[str, Any]) -> dict[str, str]:
            name = folder.parent.name
            if name in ("b", "c"):
                bc_barrier.wait(timeout=2.0)
            elif name in ("d", "e"):
                de_barrier.wait(timeout=2.0)
            res = real_run_check(folder, check)
            if name in fail_dirs:
                res["code"] = "1"
            return res

        def run_pair_parallel(
            first: tuple[scheme.Run, dict[str, scheme.Step]],
            second: tuple[scheme.Run, dict[str, scheme.Step]],
        ) -> list[dict[str, Any]]:
            start = threading.Barrier(2)
            outs: list[dict[str, Any]] = []
            errs: list[BaseException] = []

            def worker(run: scheme.Run, steps: dict[str, scheme.Step]) -> None:
                try:
                    start.wait(timeout=5)
                    outs.append(steps_review.tests(run, steps["tests"]))
                except BaseException as exc:  # noqa: BLE001
                    errs.append(exc)

            t1 = threading.Thread(target=worker, args=first)
            t2 = threading.Thread(target=worker, args=second)
            t1.start()
            t2.start()
            t1.join(timeout=15)
            t2.join(timeout=15)
            self.assertEqual(errs, [])
            return outs

        with mock.patch.object(steps_review, "_run_check", side_effect=flaky_check):
            out_a = steps_review.tests(run_a, steps_a["tests"])
            outs_bc = run_pair_parallel((run_b, steps_b), (run_c, steps_c))
            outs_de = run_pair_parallel((run_d, steps_d), (run_e, steps_e))

        self.assertEqual((out_a["ran_checks"], out_a["reused_checks"]), (1, 0))
        self.assertTrue(all(o["ran_checks"] == 1 and o["reused_checks"] == 0 for o in outs_bc))
        self.assertTrue(all(o["ran_checks"] == 1 and o["reused_checks"] == 0 for o in outs_de))
        self.assertEqual(count_runs(counter), 5)
        for name in ("a", "b", "c", "d", "e"):
            self.assertNotIn("Reused passed results", (parent / name / "tests.md").read_text(encoding="utf-8"))

        verified_checks.record_worktree_verify(
            results_file,
            self.repo,
            identity=verified_checks.commit_identity(self.repo),
            commands=yaml.safe_load(checks.read_text(encoding="utf-8")),
            source="verify",
            results=[{"name": "unit", "code": "0", "output": "ok"}],
        )
        self.assertIsNone(
            verified_checks.reuse_for_worktree(
                results_file, self.repo, yaml.safe_load(checks.read_text(encoding="utf-8"))
            )
        )

    def test_red_then_parallel_green_still_never_reuses_for_that_key(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        run_a, steps_a = self._prepare_review(parent / "a", checks, results_file=results_file, vendor="gemini")
        run_b, steps_b = self._prepare_review(parent / "b", checks, results_file=results_file, vendor="codex")
        run_c, steps_c = self._prepare_review(parent / "c", checks, results_file=results_file, vendor="claude")
        run_d, steps_d = self._prepare_review(parent / "d", checks, results_file=results_file, vendor="gemini")

        real_run_check = steps_review._run_check
        bc_barrier = threading.Barrier(2)

        def flaky_check(folder: Path, check: dict[str, Any]) -> dict[str, str]:
            name = folder.parent.name
            if name in ("b", "c"):
                bc_barrier.wait(timeout=2.0)
            res = real_run_check(folder, check)
            if name == "a":
                res["code"] = "1"
            return res

        with mock.patch.object(steps_review, "_run_check", side_effect=flaky_check):
            steps_review.tests(run_a, steps_a["tests"])
            start = threading.Barrier(2)
            errs: list[BaseException] = []

            def worker(run: scheme.Run, steps: dict[str, scheme.Step]) -> None:
                try:
                    start.wait(timeout=5)
                    steps_review.tests(run, steps["tests"])
                except BaseException as exc:  # noqa: BLE001
                    errs.append(exc)

            t1 = threading.Thread(target=worker, args=(run_b, steps_b))
            t2 = threading.Thread(target=worker, args=(run_c, steps_c))
            t1.start()
            t2.start()
            t1.join(timeout=15)
            t2.join(timeout=15)
            self.assertEqual(errs, [])
            out_d = steps_review.tests(run_d, steps_d["tests"])

        self.assertEqual((out_d["ran_checks"], out_d["reused_checks"]), (1, 0))
        self.assertEqual(count_runs(counter), 4)
        self.assertNotIn("Reused passed results", (parent / "d" / "tests.md").read_text(encoding="utf-8"))

    def test_no_wait_mark_is_scoped_to_commit_so_new_commit_shares(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        script = (
            "import fcntl, pathlib, sys; "
            f"p = pathlib.Path({str(counter)!r}); "
            "fh = p.open('a+', encoding='utf-8'); fcntl.flock(fh.fileno(), fcntl.LOCK_EX); "
            "fh.write('1\\n'); fh.close(); "
            "sys.exit(0 if 'VALUE = 3' in pathlib.Path('app.py').read_text(encoding='utf-8') else 1)"
        )
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([{"name": "unit", "cwd": ".", "argv": [sys.executable, "-c", script]}]),
                          encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        run1, steps1 = self._prepare_review(parent / "red-c1", checks, results_file=results_file)
        out1 = steps_review.tests(run1, steps1["tests"])
        self.assertEqual((out1["ran_checks"], out1["reused_checks"]), (1, 0))
        self.assertEqual(count_runs(counter), 1)

        (self.repo / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
        git(self.repo, "commit", "-qam", "fix-value")

        run2, steps2 = self._prepare_review(parent / "green-c2-a", checks, results_file=results_file, vendor="gemini")
        run3, steps3 = self._prepare_review(parent / "green-c2-b", checks, results_file=results_file, vendor="codex")
        out2 = steps_review.tests(run2, steps2["tests"])
        out3 = steps_review.tests(run3, steps3["tests"])
        self.assertEqual(count_runs(counter), 2)
        self.assertEqual((out2["ran_checks"], out2["reused_checks"]), (1, 0))
        self.assertEqual((out3["ran_checks"], out3["reused_checks"]), (0, 1))
        self.assertEqual(out3["reused_from"], "green-c2-a/tests")

    def test_commit_moving_during_run_outside_lock_records_nothing(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        run1, steps1 = self._prepare_review(parent / "red-first", checks, results_file=results_file)
        real_run_check = steps_review._run_check

        def fail_once(folder: Path, check: dict[str, Any]) -> dict[str, str]:
            res = real_run_check(folder, check)
            res["code"] = "1"
            return res

        with mock.patch.object(steps_review, "_run_check", side_effect=fail_once):
            steps_review.tests(run1, steps1["tests"])

        run2, steps2 = self._prepare_review(parent / "moved-unlocked", checks, results_file=results_file)

        def move_head_during_unlocked_check(folder: Path, check: dict[str, Any]) -> dict[str, str]:
            res = real_run_check(folder, check)
            (folder / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
            git(folder, "commit", "-qam", "moved outside lock")
            return res

        with mock.patch.object(steps_review, "_run_check", side_effect=move_head_during_unlocked_check):
            out2 = steps_review.tests(run2, steps2["tests"])

        self.assertEqual((out2["ran_checks"], out2["reused_checks"]), (1, 0))
        state = yaml.safe_load(results_file.read_text(encoding="utf-8"))
        self.assertEqual(state.get("entries"), [])
        self.assertEqual(len(state.get("no_wait") or []), 1)

    def test_damaged_results_and_stand_files_count_as_empty(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE
        head = git(self.repo, "rev-parse", "HEAD").strip()
        tree = git(self.repo, "rev-parse", "HEAD^{tree}").strip()
        cmds = verified_checks.commands_key(yaml.safe_load(checks.read_text(encoding="utf-8")))
        assert cmds is not None
        env = verified_checks.environment_key()
        assert env is not None

        damaged_payloads: list[tuple[str, bytes | str]] = [
            ("bad-date", "entries: 2026-13-45\n"),
            ("bad-utf8", b"\xff\xfe\x00not-utf8"),
            ("truncated-yaml", "entries: [\n"),
            ("deep-nesting", "entries: " + "[" * 500 + "]" * 500 + "\n"),
            ("list-root", "- a\n- b\n"),
            ("bad-no-wait", "version: 1\nentries: []\nno_wait: 123\n"),
            ("unhashable-origin", yaml.safe_dump({
                "version": 1,
                "entries": [{"status": "passed", "origin": ["checkout"], "head_sha": head, "tree_sha": tree}],
            })),
            ("nul-log-path", yaml.safe_dump({
                "version": 1,
                "entries": [{
                    "status": "passed", "origin": "checkout", "head_sha": head, "tree_sha": tree,
                    "commands": cmds, "environment": env, "source": "a/tests", "finished": "2099-01-01T00:00:00Z",
                    "results": [{"name": "unit", **cmds[0], "code": "0", "log": "bad\x00path"}],
                }],
            })),
        ]
        for idx, (label, payload) in enumerate(damaged_payloads, 1):
            if isinstance(payload, bytes):
                results_file.write_bytes(payload)
            else:
                results_file.write_text(payload, encoding="utf-8")
            run, steps = self._prepare_review(parent / f"review-{label}", checks, results_file=results_file)
            out = steps_review.tests(run, steps["tests"])
            self.assertEqual((out["ran_checks"], out["reused_checks"]), (1, 0), label)
            self.assertEqual(count_runs(counter), idx, label)

        bad_stand = parent / "bad-date-stand.yaml"
        bad_stand.write_text("status: ready\nhead: 2026-13-45\n", encoding="utf-8")
        run_s, steps_s = self._prepare_review(parent / "review-bad-stand", checks,
                                              results_file=results_file, stand_file=bad_stand)
        out_s = steps_review.tests(run_s, steps_s["tests"])
        self.assertEqual((out_s["ran_checks"], out_s["reused_checks"]), (1, 0))
        self.assertEqual(count_runs(counter), len(damaged_payloads) + 1)

    def test_save_failure_warns_without_failing_step_and_unreadable_results_counts_as_empty(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        results_file.write_bytes(b"\xff\xfe\x00not-utf8")
        run1, steps1 = self._prepare_review(parent / "review-corrupt", checks, results_file=results_file)
        out1 = steps_review.tests(run1, steps1["tests"])
        self.assertEqual((out1["ran_checks"], out1["reused_checks"]), (1, 0))
        self.assertEqual(count_runs(counter), 1)

        results_file.unlink(missing_ok=True)
        run2, steps2 = self._prepare_review(parent / "review-enospc", checks, results_file=results_file)
        real_save_yaml = verified_checks.wctx.save_yaml_atomic

        def fail_results_save(path: Path, data: Any) -> None:
            if Path(path) == results_file:
                raise OSError(errno.ENOSPC, "No space left on device")
            real_save_yaml(path, data)

        with mock.patch.object(verified_checks.wctx, "save_yaml_atomic", side_effect=fail_results_save):
            out2 = steps_review.tests(run2, steps2["tests"])
        self.assertEqual((out2["ran_checks"], out2["reused_checks"]), (1, 0))
        self.assertEqual(count_runs(counter), 2)
        self.assertIn("- unit: passed, exit 0", (parent / "review-enospc" / "tests.md").read_text(encoding="utf-8"))
        self.assertTrue(any("not shared" in w for w in run2.data.get("warnings") or []))

    def test_guard_open_merge_is_not_clean(self) -> None:
        # Empty commit merged with --no-commit --no-ff leaves git status empty while MERGE_HEAD exists.
        git(self.repo, "checkout", "-qb", "side", "main")
        git(self.repo, "commit", "--allow-empty", "-qm", "empty-side")
        git(self.repo, "checkout", "-q", "feature")
        git(self.repo, "merge", "--no-commit", "--no-ff", "side")
        self.assertEqual(git(self.repo, "status", "--porcelain", "-uall").strip(), "")
        self.assertFalse(verified_checks.is_clean_tree(self.repo))

        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE
        run1, steps1 = self._prepare_review(parent / "review-merge", checks, results_file=results_file)
        checkout_dir = parent / "review-merge" / steps_review.CHECKOUT_DIR
        git(checkout_dir, "merge", "--no-commit", "--no-ff", "side")
        self.assertEqual(git(checkout_dir, "status", "--porcelain", "-uall").strip(), "")
        out1 = steps_review.tests(run1, steps1["tests"])
        self.assertEqual((out1["ran_checks"], out1["reused_checks"]), (1, 0))
        self.assertFalse(results_file.exists())

    def test_guard_tracked_edits_are_not_clean(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        seed, seed_steps = self._prepare_review(parent / "seed", checks, results_file=results_file)
        steps_review.tests(seed, seed_steps["tests"])
        self.assertEqual(count_runs(counter), 1)

        run_unstaged, steps_u = self._prepare_review(parent / "review-unstaged", checks, results_file=results_file)
        (parent / "review-unstaged" / steps_review.CHECKOUT_DIR / "app.py").write_text("VALUE = 99\n", encoding="utf-8")
        self.assertFalse(verified_checks.is_clean_tree(parent / "review-unstaged" / steps_review.CHECKOUT_DIR))
        out_u = steps_review.tests(run_unstaged, steps_u["tests"])
        self.assertEqual((out_u["ran_checks"], out_u["reused_checks"]), (1, 0))
        self.assertEqual(count_runs(counter), 2)

        run_staged, steps_s = self._prepare_review(parent / "review-staged", checks, results_file=results_file)
        checkout_s = parent / "review-staged" / steps_review.CHECKOUT_DIR
        (checkout_s / "app.py").write_text("VALUE = 100\n", encoding="utf-8")
        git(checkout_s, "add", "app.py")
        self.assertFalse(verified_checks.is_clean_tree(checkout_s))
        out_s = steps_review.tests(run_staged, steps_s["tests"])
        self.assertEqual((out_s["ran_checks"], out_s["reused_checks"]), (1, 0))
        self.assertEqual(count_runs(counter), 3)

    def test_guard_command_order_matters(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        cmd_a = counter_check("a", counter, payload="A")
        cmd_b = counter_check("b", counter, payload="B")
        checks_ab = parent / "checks-ab.yaml"
        checks_ba = parent / "checks-ba.yaml"
        checks_ab.write_text(yaml.safe_dump([cmd_a, cmd_b]), encoding="utf-8")
        checks_ba.write_text(yaml.safe_dump([cmd_b, cmd_a]), encoding="utf-8")

        run1, steps1 = self._prepare_review(parent / "review-ab", checks_ab, results_file=results_file)
        steps_review.tests(run1, steps1["tests"])
        self.assertEqual(count_runs(counter), 2)

        run2, steps2 = self._prepare_review(parent / "review-ba", checks_ba, results_file=results_file)
        out2 = steps_review.tests(run2, steps2["tests"])
        self.assertEqual(count_runs(counter), 4)
        self.assertEqual((out2["ran_checks"], out2["reused_checks"]), (2, 0))

    def test_guard_pair_role_never_shares(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        p1, st_p1 = self._prepare_review(parent / "pair-1", checks, for_develop=True, pair_role="primary",
                                         results_file=results_file)
        out_p1 = steps_review.tests(p1, st_p1["tests"])
        self.assertEqual((out_p1["ran_checks"], out_p1["reused_checks"]), (1, 0))
        self.assertFalse(results_file.exists())

        seed, st_seed = self._prepare_review(parent / "seed", checks, for_develop=True, pair_role=None,
                                             results_file=results_file)
        steps_review.tests(seed, st_seed["tests"])
        self.assertEqual(count_runs(counter), 2)

        p2, st_p2 = self._prepare_review(parent / "pair-2", checks, for_develop=True, pair_role="secondary",
                                         results_file=results_file)
        out_p2 = steps_review.tests(p2, st_p2["tests"])
        self.assertEqual(count_runs(counter), 3)
        self.assertEqual((out_p2["ran_checks"], out_p2["reused_checks"]), (1, 0))

    def test_guard_for_develop_required_to_share(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        solo1, st1 = self._prepare_review(parent / "solo-1", checks, for_develop=False, pair_role=None,
                                          results_file=results_file)
        out1 = steps_review.tests(solo1, st1["tests"])
        self.assertEqual((out1["ran_checks"], out1["reused_checks"]), (1, 0))
        self.assertFalse(results_file.exists())

        seed, st_seed = self._prepare_review(parent / "seed", checks, for_develop=True, pair_role=None,
                                             results_file=results_file)
        steps_review.tests(seed, st_seed["tests"])
        self.assertEqual(count_runs(counter), 2)

        solo2, st2 = self._prepare_review(parent / "solo-2", checks, for_develop=False, pair_role=None,
                                          results_file=results_file)
        out2 = steps_review.tests(solo2, st2["tests"])
        self.assertEqual(count_runs(counter), 3)
        self.assertEqual((out2["ran_checks"], out2["reused_checks"]), (1, 0))

    def test_guard_commit_rechecked_after_run(self) -> None:
        parent = self.temp / "dev-run"
        parent.mkdir()
        counter = self.temp / "count.txt"
        checks = parent / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        results_file = parent / verified_checks.VERIFY_RESULTS_FILE

        run1, steps1 = self._prepare_review(parent / "review-moved", checks, results_file=results_file)
        real_run_check = steps_review._run_check

        def move_head_during_check(folder: Path, check: dict[str, Any]) -> dict[str, str]:
            res = real_run_check(folder, check)
            (folder / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
            git(folder, "commit", "-qam", "moved mid-check")
            return res

        with mock.patch.object(steps_review, "_run_check", side_effect=move_head_during_check):
            out1 = steps_review.tests(run1, steps1["tests"])
        self.assertEqual((out1["ran_checks"], out1["reused_checks"]), (1, 0))
        self.assertFalse(results_file.exists())

        old_identity = verified_checks.commit_identity(self.repo)
        (self.repo / "app.py").write_text("VALUE = 1000\n", encoding="utf-8")
        git(self.repo, "commit", "-qam", "worktree moved")
        recorded = verified_checks.record_worktree_verify(
            results_file,
            self.repo,
            identity=old_identity,
            commands=[counter_check("unit", counter)],
            source="verify",
            results=[{"name": "unit", "code": "0", "output": "ok"}],
        )
        self.assertFalse(recorded)
        self.assertFalse(results_file.exists())


class DevelopVerifiedChecksIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = temp_folder.make(self, "dev-verified-")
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
        self.pr: dict[str, Any] | None = None
        scheme._reset_stop_for_tests()
        self.addCleanup(scheme._reset_stop_for_tests)
        for patcher in (
            mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(SKILLS)}),
            mock.patch.object(common.projects, "home", return_value=self.temp / "no-home"),
            mock.patch.object(common, "dispatch", side_effect=self.dispatch),
            mock.patch.object(common, "dispatch_worker", side_effect=self.worker),
            mock.patch.object(common, "below_reserve", return_value=None),
            mock.patch.object(common, "release_stands"),
            mock.patch.object(stand_place, "silent", return_value=None),
            mock.patch.object(steps_review.run_dispatch, "populate_worktree_dependencies"),
            mock.patch.object(steps_review.agent_vendors, "home_vendor", return_value="claude"),
            mock.patch.object(develop_work, "manifest_of", return_value=self.temp / "manifest.yaml"),
            mock.patch.object(develop_work, "gh", side_effect=self.gh),
            mock.patch.object(steps_develop, "gh", side_effect=self.gh),
            mock.patch.object(vendor_routing, "is_vendor_installed", return_value=True),
            mock.patch.object(steps_develop, "sleep"),
            mock.patch.object(develop_final, "_place", side_effect=self.no_place),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def no_place(self, _run: scheme.Run, _current: dict[str, Any], folder: Path) -> list[dict[str, Any]]:
        (folder / stand_place.STAND_FILE).write_text("status: not_needed\nreason: a test\n", encoding="utf-8")
        return []

    def dispatch(self, jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
        if job.role == "reviewer":
            return {"code": 0, "job": name, "role": job.role, "execution_status": "completed",
                    "output": {"claims": [], "visible_change": False}}
        if job.role == "reader":
            return {"code": 0, "job": name, "role": job.role, "execution_status": "completed",
                    "output": {"approach": "same"} if name == "approach" else {"claims": []}}
        output: dict[str, Any] = {}
        if job.role == "finding-verifier":
            # A red check holds only on the code a test calls 'new'.
            holds = "'new'" in (Path(kwargs["workspace"]) / "app.py").read_text(encoding="utf-8")
            verdict = {"verdict": "confirmed" if holds else "did_not_hold_up", "evidence": "ran it", "on_base": False,
                       "check": "x"}
            output = {key: verdict for key in kwargs["output_schema"]["required"]}
        return {"code": 0, "job": name, "role": job.role, "execution_status": "completed", "output": output}

    def worker(self, jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
        work = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
        if name == "implement":
            (work / "app.py").write_text("VALUE = 'new'\n", encoding="utf-8")
        return {"code": 0, "job": f"job-{name}", "role": job.role, "execution_status": "completed"}

    def gh(self, work: Path, *args: str) -> subprocess.CompletedProcess[str]:
        answer = ""
        if args[:2] == ("pr", "view"):
            if self.pr is None:
                return subprocess.CompletedProcess(args, 1, "", "no pull requests found")
            answer = json.dumps(self.pr)
        elif args[:2] == ("pr", "create"):
            self.pr = {"number": 7, "url": "https://example.test/pull/7", "isDraft": False, "state": "OPEN"}
        elif args[:2] == ("pr", "checks"):
            answer = json.dumps([{"name": "ci", "bucket": "pass"}])
        return subprocess.CompletedProcess(args, 0, answer, "")

    def test_develop_task_runs_verify_once_and_one_clean_checkout_shared_by_siblings(self) -> None:
        counter = self.temp / "dev-count.txt"
        # The clean run ends only once both reviewers have started, so neither of them waits for it.
        started = {name: self.temp / f"started-{name}" for name in ("review", "review-2")}
        script = "\n".join([
            "import pathlib, sys, time",
            f"open({str(counter)!r}, 'a').write('1\\n')",
            f"marks, end = [pathlib.Path(m) for m in {[str(mark) for mark in started.values()]!r}], time.time() + 20",
            "while pathlib.Path.cwd().name == 'checkout' and not all(m.is_file() for m in marks):",
            "    if time.time() > end: sys.exit('the reviewers waited for the tests')",
            "    time.sleep(0.05)",
            "print('DEV_OUTPUT')",
        ])
        seen: dict[str, tuple[dict[str, Any], str]] = {}

        def reviewer_starts(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            if job.role == "reviewer":
                review = jobs_dir.parent.name
                seen[review] = (kwargs, prompt)
                started[review].write_text("", encoding="utf-8")
            return self.dispatch(jobs_dir, job, name, prompt, **kwargs)

        folder = scheme.create("develop-task", target=None, workspace=str(self.repo), size="small",
                               vendor="claude", ceiling=None, headless=False, run_dir=str(self.temp / "dev"),
                               project=None, options={"request_file": None, "notes_file": None})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(scheme.drive(scheme.open_run(folder)), scheme.EXIT_DONE)
        (folder / steps_develop.SCOPE_FILE).write_text("Scope-source: test\n\n## Goal\nChange value.\n\n## Requirements\n- Update app.py\n",
                                                        encoding="utf-8")
        # Write scope as if local/brainstorm completed
        run = scheme.open_run(folder)
        run.data["develop"]["scope_exists"] = True
        run.save()
        develop_work.record_scope_hash(run)
        body = folder / "pr.md"
        body.write_text("PR body\n", encoding="utf-8")
        (folder / steps_develop.CONTRACT_FILE).write_text(yaml.safe_dump({
            "owned_paths": ["app.py"],
            "verify": [{"name": "unit", "cwd": ".", "argv": [sys.executable, "-c", script]}],
            "commit_message": "feat: update value",
            "branch": "feat/value",
            "base": "origin/main",
            "pr": {"title": "Update value", "body_file": str(body), "draft": False},
            "visible_change": False,
        }), encoding="utf-8")

        with mock.patch.object(common, "dispatch", side_effect=reviewer_starts), contextlib.redirect_stdout(io.StringIO()):
            code = scheme.drive(scheme.open_run(folder))
        self.assertEqual(code, scheme.EXIT_DONE)

        # 1 run in 06-verify (pre-commit dirty worktree, bridge postponed) + 1 run in clean checkout shared by 2 siblings = 2 total (NOT 3!)
        self.assertEqual(count_runs(counter), 2)
        reused = [
            "Reused passed results" in (folder / name / "tests.md").read_text(encoding="utf-8")
            for name in ("review", "review-2")
        ]
        self.assertEqual(reused.count(True), 1)
        for name in ("review", "review-2"):
            log = folder / name / steps_review.TESTS_OUTPUT_DIR / "1-unit.log"
            self.assertIn("DEV_OUTPUT", log.read_text(encoding="utf-8"))
            kwargs, prompt = seen[name]
            reviewed = scheme.open_run(folder / name).data["review"]
            # The copy comes from the repository, not from the folder the tests run in. The repository is open to it:
            # the packages the copy links to may link back into it.
            self.assertEqual((kwargs["workspace"], kwargs["ref"], kwargs["open_dirs"]),
                             (reviewed["repo"], reviewed["head"], [reviewed["repo"]]))
            self.assertIn("beside your review", prompt)
            self.assertIn(shlex.join([sys.executable, "-c", script]), prompt)
            self.assertNotIn("; the test output is", prompt)

        # Check closed_folders keeps parent verify-output closed while review-2 tests-output is inside review-2
        closed = closed_folders.around(folder / "review-2")
        self.assertEqual(closed, [str(folder.resolve())])

    def test_develop_task_check_passing_only_with_untracked_file_fails_in_clean_review_checkout(self) -> None:
        counter = self.temp / "untracked-count.txt"
        script = (
            "import fcntl, pathlib, sys; "
            f"p = pathlib.Path({str(counter)!r}); "
            "fh = p.open('a+', encoding='utf-8'); fcntl.flock(fh.fileno(), fcntl.LOCK_EX); "
            "fh.write('1\\n'); fh.close(); "
            "ok = pathlib.Path('untracked_helper.txt').is_file() or 'fixed' in pathlib.Path('app.py').read_text(); "
            "ok or print('ERROR: ' + 'x' * 100000); sys.exit(0 if ok else 1)"
        )
        folder = scheme.create("develop-task", target=None, workspace=str(self.repo), size="small",
                               vendor="claude", ceiling=None, headless=False, run_dir=str(self.temp / "dev-untracked"),
                               project=None, options={"request_file": None, "notes_file": None})
        with contextlib.redirect_stdout(io.StringIO()):
            scheme.drive(scheme.open_run(folder))
        run = scheme.open_run(folder)
        run.data["develop"]["scope_exists"] = True
        run.save()
        (folder / steps_develop.SCOPE_FILE).write_text("Goal\nRequirements\n", encoding="utf-8")
        develop_work.record_scope_hash(run)
        body = folder / "pr.md"
        body.write_text("PR body\n", encoding="utf-8")
        (folder / steps_develop.CONTRACT_FILE).write_text(yaml.safe_dump({
            "owned_paths": ["app.py"],
            "verify": [{"name": "needs-untracked", "cwd": ".", "argv": [sys.executable, "-c", script]}],
            "commit_message": "feat: update value",
            "branch": "feat/untracked",
            "base": "origin/main",
            "pr": {"title": "Update value", "body_file": str(body), "draft": False},
            "visible_change": False,
        }), encoding="utf-8")

        def worker_with_untracked(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            work = Path(wctx.load_yaml_mapping(Path(kwargs["read_dirs"][0]) / scheme.RUN_FILE)["develop"]["work"])
            if name == "implement":
                (work / "app.py").write_text("VALUE = 'new'\n", encoding="utf-8")
                (work / "untracked_helper.txt").write_text("only in worktree\n", encoding="utf-8")
            turns[name] = prompt
            if name == "fix":
                (work / "app.py").write_text("VALUE = 'fixed'\n", encoding="utf-8")
            return {"code": 0, "job": f"job-{name}", "role": job.role, "execution_status": "completed"}

        turns: dict[str, str] = {}
        with mock.patch.object(common, "dispatch_worker", side_effect=worker_with_untracked):
            with contextlib.redirect_stdout(io.StringIO()):
                code = scheme.drive(scheme.open_run(folder))
        self.assertEqual(code, scheme.EXIT_DONE)
        # The reviewers raised nothing and saw no test output, yet the red check reaches the worker before the push,
        # with the command that the check of the fix runs again.
        self.assertIn("First failure: needs-untracked", turns["fix"])
        self.assertIn("On a clean copy of the commit run: `", turns["fix"])
        # Named whatever a verifier says of the claim.
        self.assertIn("a check did not pass on the clean copy of the change (First failure: needs-untracked)",
                      (folder / "review-warnings.md").read_text(encoding="utf-8"))
        # The long output is cut in the claim, and one verifier takes the claims of both reviews.
        self.assertLess(len(turns["fix"]), 50_000)
        self.assertNotIn("word for word", "\n".join(scheme.open_run(folder).data.get("marks") or []))
        self.assertEqual(git(scheme.open_run(folder).data["develop"]["work"], "show", "origin/feat/untracked:app.py").strip(),
                         "VALUE = 'fixed'")
        for name in ("review", "review-2"):
            text = (folder / name / "tests.md").read_text(encoding="utf-8")
            self.assertIn("failed, exit 1", text)
            self.assertNotIn("Reused passed results", text)

    def test_clean_sync_verify_is_reused_by_settle_while_reviews_run_clean_checkout(self) -> None:
        counter = self.temp / "sync-count.txt"
        folder = scheme.create("develop-task", target=None, workspace=str(self.repo), size="small",
                               vendor="claude", ceiling=None, headless=False, run_dir=str(self.temp / "dev-sync"),
                               project=None, options={"request_file": None, "notes_file": None})
        with contextlib.redirect_stdout(io.StringIO()):
            scheme.drive(scheme.open_run(folder))
        run = scheme.open_run(folder)
        run.data["develop"]["scope_exists"] = True
        run.save()
        (folder / steps_develop.SCOPE_FILE).write_text("Goal\nRequirements\n", encoding="utf-8")
        develop_work.record_scope_hash(run)
        body = folder / "pr.md"
        body.write_text("PR body\n", encoding="utf-8")
        (folder / steps_develop.CONTRACT_FILE).write_text(yaml.safe_dump({
            "owned_paths": ["app.py"],
            "verify": [counter_check("unit", counter, payload="SYNC_OUT")],
            "commit_message": "feat: update value",
            "branch": "feat/sync",
            "base": "origin/main",
            "pr": {"title": "Update value", "body_file": str(body), "draft": False},
            "visible_change": False,
        }), encoding="utf-8")

        work = develop_work.worktree(run)
        before = develop_work.head_of(work)
        (work / "app.py").write_text("VALUE = 'synced'\n", encoding="utf-8")
        git(work, "commit", "-qam", "synced commit")

        failed = develop_work.run_verify(run, "sync-verify")
        self.assertEqual(failed, [])
        self.assertEqual(count_runs(counter), 1)

        develop_fix.settle(run, "sync-fix-1", before, "Merged cleanly.", ["sync-conflicts"])
        self.assertEqual(count_runs(counter), 2)
        settle_md = (folder / "sync-fix-1-round-1-verify.md").read_text(encoding="utf-8")
        self.assertIn("Reused passed results", settle_md)
        self.assertIn("sync-verify", settle_md)
        tests_mds = [
            (folder / f"sync-fix-1-round-1-review-{idx}" / "tests.md").read_text(encoding="utf-8")
            for idx in (1, 2)
        ]
        self.assertEqual(sum("Reused passed results" in text for text in tests_mds), 1)
        for text in tests_mds:
            self.assertNotIn("sync-verify", text)
        for idx in (1, 2):
            rdir = folder / f"sync-fix-1-round-1-review-{idx}"
            self.assertIn("SYNC_OUT", (rdir / steps_review.TESTS_OUTPUT_DIR / "1-unit.log").read_text(encoding="utf-8"))

    def test_ignored_file_making_worktree_green_never_hides_red_in_reviews(self) -> None:
        (self.repo / ".gitignore").write_text("build/\n", encoding="utf-8")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "commit", "-qm", "ignore build")
        git(self.repo, "push", "-q", "origin", "main")

        counter = self.temp / "ignored-count.txt"
        script = (
            "import fcntl, pathlib, sys; "
            f"p = pathlib.Path({str(counter)!r}); "
            "fh = p.open('a+', encoding='utf-8'); fcntl.flock(fh.fileno(), fcntl.LOCK_EX); "
            "fh.write('1\\n'); fh.close(); "
            "sys.exit(0 if pathlib.Path('build/generated.txt').is_file() else 1)"
        )
        folder = scheme.create("develop-task", target=None, workspace=str(self.repo), size="small",
                               vendor="claude", ceiling=None, headless=False, run_dir=str(self.temp / "dev-ignored"),
                               project=None, options={"request_file": None, "notes_file": None})
        with contextlib.redirect_stdout(io.StringIO()):
            scheme.drive(scheme.open_run(folder))
        run = scheme.open_run(folder)
        run.data["develop"]["scope_exists"] = True
        run.save()
        (folder / steps_develop.SCOPE_FILE).write_text("Goal\nRequirements\n", encoding="utf-8")
        develop_work.record_scope_hash(run)
        body = folder / "pr.md"
        body.write_text("PR body\n", encoding="utf-8")
        (folder / steps_develop.CONTRACT_FILE).write_text(yaml.safe_dump({
            "owned_paths": ["app.py"],
            "verify": [{"name": "needs-generated", "cwd": ".", "argv": [sys.executable, "-c", script]}],
            "commit_message": "feat: update value",
            "branch": "feat/ignored",
            "base": "origin/main",
            "pr": {"title": "Update value", "body_file": str(body), "draft": False},
            "visible_change": False,
        }), encoding="utf-8")

        work = develop_work.worktree(run)
        before = develop_work.head_of(work)
        (work / "app.py").write_text("VALUE = 'uses-generated'\n", encoding="utf-8")
        git(work, "commit", "-qam", "commit needing ignored file")
        (work / "build").mkdir()
        (work / "build" / "generated.txt").write_text("only in worktree\n", encoding="utf-8")
        self.assertTrue(verified_checks.is_clean_tree(work))

        self.assertEqual(develop_work.run_verify(run, "sync-verify"), [])
        self.assertEqual(count_runs(counter), 1)

        develop_fix.settle(run, "sync-fix-1", before, "Merged.", ["sync-conflicts"])
        self.assertEqual(count_runs(counter), 3)
        self.assertIn("Reused passed results", (folder / "sync-fix-1-round-1-verify.md").read_text(encoding="utf-8"))
        for idx in (1, 2):
            text = (folder / f"sync-fix-1-round-1-review-{idx}" / "tests.md").read_text(encoding="utf-8")
            self.assertIn("failed, exit 1", text)
            self.assertNotIn("Reused passed results", text)

        self.assertEqual(develop_work.run_verify(run, "verify"), [])
        self.assertEqual(count_runs(counter), 4)
        checks_file = folder / "verify-checks.yaml"
        checks_file.write_text(
            yaml.safe_dump([c.as_check() for c in develop_work.contract_of(run).verify]),
            encoding="utf-8",
        )
        results_file = folder / verified_checks.VERIFY_RESULTS_FILE
        review_folder = scheme.create(
            "review-task", target=None, workspace=str(work), size="small", vendor="gemini",
            ceiling=None, headless=True, run_dir=str(folder / "review-after-clean-verify"), project=None,
            options={"base": before, "checks_file": str(checks_file), "checks_results_file": str(results_file),
                     "for_develop": True, "pair_role": None, "request_file": None, "notes_file": None,
                     "decisions_file": None},
        )
        r_run = scheme.open_run(review_folder)
        r_steps = {step.name: step for step in r_run.scheme.steps}
        steps_review.context(r_run, r_steps["context"])
        steps_review.checkout(r_run, r_steps["checkout"])
        r_out = steps_review.tests(r_run, r_steps["tests"])
        self.assertEqual((r_out["ran_checks"], r_out["reused_checks"]), (1, 0))
        self.assertEqual(count_runs(counter), 5)
        r_text = (review_folder / "tests.md").read_text(encoding="utf-8")
        self.assertIn("failed, exit 1", r_text)
        self.assertNotIn("Reused passed results", r_text)

    def test_worktree_made_dirty_during_verify_is_not_recorded(self) -> None:
        folder = scheme.create("develop-task", target=None, workspace=str(self.repo), size="small",
                               vendor="claude", ceiling=None, headless=False, run_dir=str(self.temp / "dev-dirty-after"),
                               project=None, options={"request_file": None, "notes_file": None})
        with contextlib.redirect_stdout(io.StringIO()):
            scheme.drive(scheme.open_run(folder))
        run = scheme.open_run(folder)
        run.data["develop"]["scope_exists"] = True
        run.save()
        (folder / steps_develop.SCOPE_FILE).write_text("Goal\nRequirements\n", encoding="utf-8")
        develop_work.record_scope_hash(run)
        body = folder / "pr.md"
        body.write_text("PR body\n", encoding="utf-8")
        dirty_script = "import pathlib; pathlib.Path('leftover.txt').write_text('dirty\\n')"
        (folder / steps_develop.CONTRACT_FILE).write_text(yaml.safe_dump({
            "owned_paths": ["app.py"],
            "verify": [{"name": "leaves-file", "cwd": ".", "argv": [sys.executable, "-c", dirty_script]}],
            "commit_message": "feat: update value",
            "branch": "feat/dirty-after",
            "base": "origin/main",
            "pr": {"title": "Update value", "body_file": str(body), "draft": False},
            "visible_change": False,
        }), encoding="utf-8")

        work = develop_work.worktree(run)
        self.assertTrue(verified_checks.is_clean_tree(work))
        self.assertEqual(develop_work.run_verify(run, "sync-verify"), [])
        self.assertFalse(verified_checks.is_clean_tree(work))
        self.assertFalse((folder / verified_checks.VERIFY_RESULTS_FILE).exists())

    def test_worktree_verify_save_failure_warns_without_failing(self) -> None:
        folder = scheme.create("develop-task", target=None, workspace=str(self.repo), size="small",
                               vendor="claude", ceiling=None, headless=False, run_dir=str(self.temp / "dev-enospc"),
                               project=None, options={"request_file": None, "notes_file": None})
        with contextlib.redirect_stdout(io.StringIO()):
            scheme.drive(scheme.open_run(folder))
        run = scheme.open_run(folder)
        run.data["develop"]["scope_exists"] = True
        run.save()
        (folder / steps_develop.SCOPE_FILE).write_text("Goal\nRequirements\n", encoding="utf-8")
        develop_work.record_scope_hash(run)
        body = folder / "pr.md"
        body.write_text("PR body\n", encoding="utf-8")
        (folder / steps_develop.CONTRACT_FILE).write_text(yaml.safe_dump({
            "owned_paths": ["app.py"],
            "verify": [{"name": "ok", "cwd": ".", "argv": [sys.executable, "-c", "print('ok')"]}],
            "commit_message": "feat: update value",
            "branch": "feat/enospc",
            "base": "origin/main",
            "pr": {"title": "Update value", "body_file": str(body), "draft": False},
            "visible_change": False,
        }), encoding="utf-8")

        results_file = folder / verified_checks.VERIFY_RESULTS_FILE
        real_save_yaml = verified_checks.wctx.save_yaml_atomic

        def fail_results_save(path: Path, data: Any) -> None:
            if Path(path) == results_file:
                raise OSError(errno.ENOSPC, "No space left on device")
            real_save_yaml(path, data)

        with mock.patch.object(verified_checks.wctx, "save_yaml_atomic", side_effect=fail_results_save):
            failed = develop_work.run_verify(run, "sync-verify")
        self.assertEqual(failed, [])
        self.assertTrue((folder / "sync-verify.md").is_file())
        self.assertTrue(any("not shared" in w for w in run.data.get("warnings") or []))

    def test_guard_settle_needs_clean_tree(self) -> None:
        counter = self.temp / "settle-dirty-count.txt"
        folder = scheme.create("develop-task", target=None, workspace=str(self.repo), size="small",
                               vendor="claude", ceiling=None, headless=False, run_dir=str(self.temp / "dev-settle-dirty"),
                               project=None, options={"request_file": None, "notes_file": None})
        with contextlib.redirect_stdout(io.StringIO()):
            scheme.drive(scheme.open_run(folder))
        run = scheme.open_run(folder)
        run.data["develop"]["scope_exists"] = True
        run.save()
        (folder / steps_develop.SCOPE_FILE).write_text("Goal\nRequirements\n", encoding="utf-8")
        develop_work.record_scope_hash(run)
        body = folder / "pr.md"
        body.write_text("PR body\n", encoding="utf-8")
        (folder / steps_develop.CONTRACT_FILE).write_text(yaml.safe_dump({
            "owned_paths": ["app.py"],
            "verify": [counter_check("unit", counter)],
            "commit_message": "feat: update value",
            "branch": "feat/settle-dirty",
            "base": "origin/main",
            "pr": {"title": "Update value", "body_file": str(body), "draft": False},
            "visible_change": False,
        }), encoding="utf-8")

        work = develop_work.worktree(run)
        before = develop_work.head_of(work)
        (work / "app.py").write_text("VALUE = 'committed'\n", encoding="utf-8")
        git(work, "commit", "-qam", "committed")

        self.assertEqual(develop_work.run_verify(run, "sync-verify"), [])
        self.assertEqual(count_runs(counter), 1)

        (work / "dirty.txt").write_text("untracked\n", encoding="utf-8")
        self.assertIsNone(verified_checks.reuse_for_worktree(
            folder / verified_checks.VERIFY_RESULTS_FILE,
            work,
            [command.as_check() for command in develop_work.contract_of(run).verify],
        ))
        develop_fix.settle(run, "sync-fix-1", before, "Merged.", ["sync-conflicts"])
        self.assertNotIn("Reused passed results", (folder / "sync-fix-1-round-1-verify.md").read_text(encoding="utf-8"))
        self.assertEqual(count_runs(counter), 3)


if __name__ == "__main__":
    unittest.main()
