from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_projects
import verify_diff


class VerifyDiffTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "dev")
        (self.repo / "src.py").write_text("x = 1\n", encoding="utf-8")
        self.git("add", "src.py")
        self.git("commit", "-q", "-m", "chore: initial commit")
        self.base_sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("checkout", "-q", "-b", "feat/test")

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(self.repo), "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
            check=True,
            capture_output=True,
            text=True,
        )

    def test_splits_prod_vs_test_lines_and_computes_reduction_threshold(self) -> None:
        (self.repo / "src.py").write_text("x = 2\n" + "y = 3\n" * 10, encoding="utf-8")
        (self.repo / "test_src.py").write_text("def test_ok():\n    assert True\n" * 60, encoding="utf-8")
        code, report = verify_diff.verify_diff(cwd=str(self.repo), base="dev")
        self.assertEqual(code, 0)
        self.assertEqual(report["status"], "pass")
        self.assertTrue(report["dirty"])
        self.assertFalse(report["base_behind"])
        self.assertEqual(report["diff"]["prod_files_count"], 1)
        self.assertEqual(report["diff"]["test_files_count"], 1)
        self.assertLess(report["diff"]["prod_changed"], 80)
        self.assertGreater(report["diff"]["test_changed"], 80)
        self.assertFalse(report["diff"]["reduction_pass_recommended"])
        self.assertEqual([c["name"] for c in report["checks"]], ["python:py_compile"])

        # Crossing 80 prod lines flips reduction_pass_recommended to True
        (self.repo / "src.py").write_text("".join(f"v{i} = {i}\n" for i in range(95)), encoding="utf-8")
        code2, report2 = verify_diff.verify_diff(cwd=str(self.repo), base="dev")
        self.assertEqual(code2, 0)
        self.assertTrue(report2["diff"]["reduction_pass_recommended"])

    def test_detects_python_syntax_error_and_base_behind(self) -> None:
        self.git("checkout", "-q", "dev")
        (self.repo / "other.py").write_text("z = 1\n", encoding="utf-8")
        self.git("add", "other.py")
        self.git("commit", "-q", "-m", "chore: advance dev")
        self.git("checkout", "-q", "feat/test")

        (self.repo / "src.py").write_text("def broken(:\n", encoding="utf-8")
        code, report = verify_diff.verify_diff(cwd=str(self.repo), base="dev")
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "fail")
        self.assertTrue(report["base_behind"])
        self.assertEqual(report["checks_failed"], 1)
        self.assertIn("SyntaxError", report["checks"][0]["error_tail"])

    def test_path_guards_catch_legacy_theme_and_bad_e2e_filename(self) -> None:
        legacy = self.repo / "front/projects/styles/themes/legacy/old.scss"
        legacy.parent.mkdir(parents=True)
        legacy.write_text(".a {}\n", encoding="utf-8")
        bad_e2e = self.repo / "front/projects/e2e/tests/my bad test!.spec.ts"
        bad_e2e.parent.mkdir(parents=True)
        bad_e2e.write_text("test('x', () => {});\n", encoding="utf-8")

        code, report = verify_diff.verify_diff(cwd=str(self.repo), base="dev", skip_lint=True, skip_typecheck=True)
        self.assertEqual(code, 1)
        names = {c["name"] for c in report["checks"] if c["status"] == "fail"}
        self.assertEqual(names, {"legacy-theme-guard", "e2e-filename-guard"})

    def test_uibakery_frontend_checks_chunk_by_project_with_6gb_heap_and_run_chat_and_storybook_tsc(self) -> None:
        (self.repo / "commitlint.config.js").write_text("module.exports = {};\n", encoding="utf-8")
        front = self.repo / "front"
        (front / "node_modules").mkdir(parents=True)
        (front / "package.json").write_text('{"name":"front"}\n', encoding="utf-8")
        chat = front / "projects/chat"
        (chat / "node_modules").mkdir(parents=True)
        (chat / "tsconfig.json").write_text("{}\n", encoding="utf-8")
        sb_cfg = front / "projects/bakery/.storybook/tsconfig.json"
        sb_cfg.parent.mkdir(parents=True)
        sb_cfg.write_text("{}\n", encoding="utf-8")

        (front / "projects/bakery/src/a.component.ts").parent.mkdir(parents=True)
        (front / "projects/bakery/src/a.component.ts").write_text("export class A {}\n", encoding="utf-8")
        (front / "projects/bakery/src/a.stories.ts").write_text("export default {};\n", encoding="utf-8")
        (chat / "app/run.ts").parent.mkdir(parents=True)
        (chat / "app/run.ts").write_text("export const ok = true;\n", encoding="utf-8")

        seen: list[tuple[str, list[str], str | None]] = []

        def fake_run(name, cmd, cwd, *, env, stdin_text=None, timeout=300):
            seen.append((name, cmd, env.get("NODE_OPTIONS")))
            return {"name": name, "status": "pass", "command": " ".join(cmd), "duration_s": 0.01}

        with patch.object(verify_diff, "_run_check", side_effect=fake_run):
            code, report = verify_diff.verify_diff(
                cwd=str(self.repo), base="dev", title="feat(bakery): add a component"
            )
        self.assertEqual(code, 0)
        by_name = {name: (cmd, heap) for name, cmd, heap in seen}
        self.assertIn("commitlint:title", by_name)
        self.assertIn("front:lint:ts:projects/bakery", by_name)
        self.assertEqual(by_name["front:lint:ts:projects/bakery"][1], "--max-old-space-size=6144")
        self.assertIn("front:lint:ts:projects/chat", by_name)
        self.assertIn("front:lint:styles", by_name)
        self.assertIn("chat:tsc", by_name)
        self.assertIn("storybook:tsc:bakery", by_name)
        self.assertIn("--rootDir", by_name["storybook:tsc:bakery"][0])
        self.assertEqual(report["checks_passed"], len(seen))

    def test_cli_verify_diff_and_clean_head_receipt_recording(self) -> None:
        (self.repo / "src.py").write_text("x = 42\n", encoding="utf-8")
        self.git("add", "src.py")
        self.git("commit", "-q", "-m", "fix: update x")
        projects_home = self.root / "agent-projects"
        projects_home.mkdir()
        buf = io.StringIO()
        with patch.dict(os.environ, {"AGENT_PROJECTS_HOME": str(projects_home)}), redirect_stdout(buf):
            rc = agent_projects.main([
                "verify-diff", "--cwd", str(self.repo), "--base", "dev", "--record-ticket", "UIB-9999",
            ])
        self.assertEqual(rc, 0)
        parsed = yaml.safe_load(buf.getvalue())
        self.assertEqual(parsed["status"], "pass")
        self.assertTrue(parsed["validation_receipt"])
        with patch.dict(os.environ, {"AGENT_PROJECTS_HOME": str(projects_home)}):
            shown = agent_projects.validation_show(None, str(self.repo))
        self.assertTrue(shown["found"])
        self.assertIn("verify-diff", shown["checks"][-1]["command"])

    def test_missing_front_node_modules_returns_incomplete_not_pass_and_flags_fast_profile(self) -> None:
        (self.repo / "front" / "node_modules").mkdir(parents=True)
        (self.repo / "front" / "package.json").write_text('{"name":"front"}\n', encoding="utf-8")
        self.git("add", "front/package.json")
        self.git("commit", "-q", "-m", "chore: add front")
        wt = self.root / "wt-front"
        self.git("worktree", "add", "-q", "-b", "feat/ui-wt", str(wt))

        sb_cfg = wt / "front/projects/bakery/.storybook/tsconfig.json"
        sb_cfg.parent.mkdir(parents=True)
        sb_cfg.write_text("{}\n", encoding="utf-8")
        (wt / "front/projects/bakery/src/btn.component.html").parent.mkdir(parents=True)
        (wt / "front/projects/bakery/src/btn.component.html").write_text("<button></button>\n", encoding="utf-8")
        (wt / "front/projects/bakery/src/btn.component.scss").write_text(".x {}\n", encoding="utf-8")
        (wt / "front/projects/bakery/src/btn.stories.ts").write_text("export default {};\n", encoding="utf-8")

        code, report = verify_diff.verify_diff(cwd=str(wt), base="feat/test")
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "incomplete")
        skipped_names = {c["name"] for c in report["checks"] if c["status"] == "skipped"}
        self.assertEqual(skipped_names, {"front:lint:ts", "front:lint:styles", "storybook:tsc:bakery"})
        # Suggests symlinking from main checkout's front/node_modules
        self.assertIn(str(self.repo / "front" / "node_modules"), report["checks"][0]["reason"])
        self.assertTrue(report["diff"]["ui_or_story_changed"])
        self.assertTrue(report["diff"]["fast_profile_disallowed"])
        self.assertIn("UI templates/styles", report["diff"]["fast_profile_reason"])
        self.assertIn("Storybook stories", report["diff"]["fast_profile_reason"])

    def test_resolve_base_prefers_origin_over_stale_local_and_keeps_unpushed_local_ahead(self) -> None:
        # Simulate origin/dev ahead of stale local dev
        self.git("checkout", "-q", "dev")
        (self.repo / "src.py").write_text("x = 2\n", encoding="utf-8")
        self.git("add", "src.py")
        self.git("commit", "-q", "-m", "feat: upstream commit on dev")
        upstream_sha = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("update-ref", "refs/remotes/origin/dev", upstream_sha)
        # Rewind local dev back to stale base_sha
        self.git("reset", "--hard", "-q", self.base_sha)
        self.git("checkout", "-q", "feat/test")

        resolved = verify_diff._resolve_base(self.repo, "dev")
        self.assertEqual(resolved, "origin/dev")

        # When local branch is strictly ahead of origin/<branch>, keep local branch
        self.git("checkout", "-q", "dev")
        self.git("reset", "--hard", "-q", upstream_sha)
        (self.repo / "local_only.py").write_text("k = 9\n", encoding="utf-8")
        self.git("add", "local_only.py")
        self.git("commit", "-q", "-m", "feat: unpushed local stack")
        self.git("checkout", "-q", "feat/test")
        self.assertEqual(verify_diff._resolve_base(self.repo, "dev"), "dev")

    def test_bloat_warning_triggers_on_total_lines_file_count_and_test_ratio(self) -> None:
        # Heavy test bloat (>=150 lines and >2x prod) triggers bloat_warning + reduction_pass_recommended
        (self.repo / "src.py").write_text("x = 2\ny = 3\n", encoding="utf-8")
        (self.repo / "test_src.py").write_text("def test_case():\n    assert True\n" * 90, encoding="utf-8")
        code, report = verify_diff.verify_diff(cwd=str(self.repo), base="dev")
        self.assertEqual(code, 0)
        self.assertTrue(report["diff"]["bloat_warning"])
        self.assertTrue(report["diff"]["reduction_pass_recommended"])
        self.assertTrue(any(">2x prod diff" in r for r in report["diff"]["bloat_reasons"]))

        # >12 files triggers bloat_warning too
        (self.repo / "test_src.py").unlink()
        for idx in range(13):
            (self.repo / f"m{idx}.py").write_text(f"a = {idx}\n", encoding="utf-8")
        code2, report2 = verify_diff.verify_diff(cwd=str(self.repo), base="dev")
        self.assertEqual(code2, 0)
        self.assertTrue(report2["diff"]["bloat_warning"])
        self.assertTrue(any(">12" in r for r in report2["diff"]["bloat_reasons"]))


if __name__ == "__main__":
    unittest.main()
