from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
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
                        checks_env: dict[str, Any] | None = None, stand_file: Path | None = None,
                        vendor: str = "gemini") -> tuple[scheme.Run, dict[str, scheme.Step]]:
        options: dict[str, Any] = {
            "request_file": None, "notes_file": None, "checks_file": str(checks_file),
            "decisions_file": None, "pair_role": pair_role, "for_develop": for_develop,
            "base": "main",
        }
        if results_file is not None:
            options["checks_results_file"] = str(results_file)
        if checks_env is not None:
            options["checks_env"] = checks_env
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

        # Different setup environment runs again
        run4, steps4 = self._prepare_review(parent / "review-4", checks, results_file=results_file,
                                            checks_env={"setup": ["npm", "ci"]})
        out4 = steps_review.tests(run4, steps4["tests"])
        self.assertEqual(count_runs(counter), 3)
        self.assertEqual(out4["reused_checks"], 0)

        # Different CHROME_BIN runs again
        with mock.patch.dict(os.environ, {"CHROME_BIN": "/opt/other-chrome"}):
            run5, steps5 = self._prepare_review(parent / "review-5", checks, results_file=results_file)
            out5 = steps_review.tests(run5, steps5["tests"])
        self.assertEqual(count_runs(counter), 4)
        self.assertEqual(out5["reused_checks"], 0)

        # Unclear/malformed stand.yaml runs again instead of reusing
        bad_stand = parent / "bad-stand.yaml"
        bad_stand.write_text("status: ready\nkind: local\nurl: http://localhost:4200\nalso: not-a-list\n", encoding="utf-8")
        run6, steps6 = self._prepare_review(parent / "review-6", checks, results_file=results_file, stand_file=bad_stand)
        out6 = steps_review.tests(run6, steps6["tests"])
        self.assertEqual(count_runs(counter), 5)
        self.assertEqual(out6["reused_checks"], 0)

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
                {"status": "failed", "head_sha": head, "tree_sha": tree, "commands": cmds, "environment": env,
                 "source": "bad", "finished": "2026-01-01T00:00:00Z", "results": []},
                {"status": "partial", "head_sha": head, "tree_sha": tree, "commands": cmds, "environment": env,
                 "source": "bad", "finished": "2026-01-01T00:00:00Z", "results": []},
                {"status": "interrupted", "head_sha": head, "tree_sha": tree, "commands": cmds, "environment": env,
                 "source": "bad", "finished": "2026-01-01T00:00:00Z", "results": []},
                {"status": "passed", "head_sha": head, "tree_sha": tree, "commands": cmds, "environment": env,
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
        counter = self.temp / "count.txt"
        checks = self.temp / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")

        # Standalone reviews always run fresh
        s1, st1 = self._prepare_review(self.temp / "solo-1", checks, for_develop=False)
        s2, st2 = self._prepare_review(self.temp / "solo-2", checks, for_develop=False)
        steps_review.tests(s1, st1["tests"])
        steps_review.tests(s2, st2["tests"])
        self.assertEqual(count_runs(counter), 2)

        # --cross pair: both first and second run checks independently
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
        self.assertEqual(count_runs(counter), 4)
        for sub, _ in steps_review.PAIR_DIRS:
            self.assertNotIn("Reused passed results", (self.temp / "pair" / sub / "tests.md").read_text(encoding="utf-8"))

    def test_old_run_folder_without_new_options_works(self) -> None:
        counter = self.temp / "count.txt"
        checks = self.temp / "checks.yaml"
        checks.write_text(yaml.safe_dump([counter_check("unit", counter)]), encoding="utf-8")
        # Nested review written before this change: for_develop=True, no checks_results_file, no checks_env
        run, steps = self._prepare_review(self.temp / "old-nested", checks, for_develop=True, results_file=None)
        out = steps_review.tests(run, steps["tests"])
        self.assertEqual(count_runs(counter), 1)
        self.assertEqual((out["ran_checks"], out["reused_checks"]), (1, 0))
        self.assertIn("- unit: passed, exit 0", (self.temp / "old-nested" / "tests.md").read_text(encoding="utf-8"))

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

        with verified_checks.lock(results_file):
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
        return {"code": 0, "job": name, "role": job.role, "execution_status": "completed", "output": {}}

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
            "verify": [counter_check("unit", counter, payload="DEV_OUTPUT")],
            "commit_message": "feat: update value",
            "branch": "feat/value",
            "base": "origin/main",
            "pr": {"title": "Update value", "body_file": str(body), "draft": False},
            "visible_change": False,
        }), encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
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
            "sys.exit(0 if pathlib.Path('untracked_helper.txt').is_file() else 1)"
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
            return {"code": 0, "job": f"job-{name}", "role": job.role, "execution_status": "completed"}

        with mock.patch.object(common, "dispatch_worker", side_effect=worker_with_untracked):
            with contextlib.redirect_stdout(io.StringIO()):
                code = scheme.drive(scheme.open_run(folder))
        self.assertEqual(code, scheme.EXIT_DONE)
        # 1 in 06-verify (passed in dirty worktree) + 2 in review & review-2 (both failed in clean checkouts -> neither recorded)
        self.assertEqual(count_runs(counter), 3)
        for name in ("review", "review-2"):
            text = (folder / name / "tests.md").read_text(encoding="utf-8")
            self.assertIn("failed, exit 1", text)
            self.assertNotIn("Reused passed results", text)

    def test_clean_sync_verify_is_reused_by_settle_and_sibling_fix_reviews(self) -> None:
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

        # Clean worktree: sync-verify runs once and records
        failed = develop_work.run_verify(run, "sync-verify")
        self.assertEqual(failed, [])
        self.assertEqual(count_runs(counter), 1)

        # settle on the same clean commit reuses sync-verify AND both sibling review_fix runs reuse it too!
        develop_fix.settle(run, "sync-fix-1", before, "Merged cleanly.", ["sync-conflicts"])
        self.assertEqual(count_runs(counter), 1)
        self.assertIn("Reused passed results", (folder / "sync-fix-1-round-1-verify.md").read_text(encoding="utf-8"))
        for idx in (1, 2):
            rdir = folder / f"sync-fix-1-round-1-review-{idx}"
            self.assertIn("Reused passed results", (rdir / "tests.md").read_text(encoding="utf-8"))
            self.assertIn("sync-verify", (rdir / "tests.md").read_text(encoding="utf-8"))
            self.assertIn("SYNC_OUT", (rdir / steps_review.TESTS_OUTPUT_DIR / "1-unit.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
