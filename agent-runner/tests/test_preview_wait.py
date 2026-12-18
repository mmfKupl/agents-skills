from __future__ import annotations

import contextlib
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

import preview_wait
import scheme

SKILLS = Path(__file__).resolve().parents[2] / "skills"
URL_RE = r"https://(?!storybook-)[a-zA-Z0-9._-]+\.pr\.uibakery\.dev(?:/[^\s)]*)?"


def _gh_ok(payload: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["gh"], 0, json.dumps(payload), "")


class PreviewWaitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.head = "a" * 40
        self.pr_title = "feat: new widget"
        self.comments_posted: list[str] = []
        self.sleeps: list[float] = []
        for patcher in (
            mock.patch.object(preview_wait, "sleep", side_effect=self.sleeps.append),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _pr_doc(self, body: str = "", comments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return {
            "number": 7763,
            "title": self.pr_title,
            "body": body,
            "headRefOid": self.head,
            "state": "OPEN",
            "url": "https://github.com/acme/app/pull/7763",
            "comments": comments or [],
            "commits": [{"committedDate": "2026-12-17T10:00:00Z"}],
        }

    def test_returns_immediately_when_preview_is_already_live(self) -> None:
        body = f"Commit: `{self.head[:7]}`\nStatus: Ready\nPreview: https://ip-1-2-3-4.pr.uibakery.dev\n"
        runs = {"workflow_runs": [{"id": 10, "event": "pull_request", "head_sha": self.head,
                                   "status": "completed", "conclusion": "success",
                                   "html_url": "https://github.com/acme/app/actions/runs/10"}]}

        def fake_gh(cwd: Any, *args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if args[:2] == ("pr", "view"):
                return _gh_ok(self._pr_doc(body=body))
            if "deployments" in args[-1]:
                return _gh_ok([])
            if "workflows/preview-hetzner.yml/runs" in args[-1]:
                return _gh_ok(runs)
            if args[:2] == ("pr", "comment"):
                self.comments_posted.append(args[-1])
                return subprocess.CompletedProcess(["gh"], 0, "", "")
            raise AssertionError(f"unexpected gh args: {args}")

        with mock.patch.object(preview_wait, "_gh", side_effect=fake_gh):
            result = preview_wait.wait_for_preview(
                ".", 7763, workflow="preview-hetzner.yml", trigger_comment="/hetzner-preview",
                url_pattern=URL_RE, timeout_minutes=5, poll_seconds=1,
            )
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["url"], "https://ip-1-2-3-4.pr.uibakery.dev")
        self.assertFalse(result["triggered"])
        self.assertEqual(self.comments_posted, [])
        self.assertEqual(self.sleeps, [])

    def test_waits_for_in_progress_build_without_posting_duplicate_comment(self) -> None:
        polls = [0]

        def fake_gh(cwd: Any, *args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if args[:2] == ("pr", "view"):
                polls[0] += 1
                body = (f"Commit: `{self.head[:7]}`\nStatus: Ready\nURL: https://ip-9-9-9-9.pr.uibakery.dev\n"
                        if polls[0] >= 2 else "Status: Deploying")
                return _gh_ok(self._pr_doc(body=body))
            if "deployments" in args[-1]:
                return _gh_ok([])
            if "workflows/preview-hetzner.yml/runs" in args[-1]:
                run = ({"id": 11, "event": "pull_request", "head_sha": self.head,
                        "status": "in_progress", "conclusion": None, "html_url": "https://ci/11"}
                       if polls[0] == 1 else
                       {"id": 11, "event": "pull_request", "head_sha": self.head,
                        "status": "completed", "conclusion": "success", "html_url": "https://ci/11"})
                return _gh_ok({"workflow_runs": [run]})
            if args[:2] == ("pr", "comment"):
                self.comments_posted.append(args[-1])
                return subprocess.CompletedProcess(["gh"], 0, "", "")
            raise AssertionError(args)

        with mock.patch.object(preview_wait, "_gh", side_effect=fake_gh):
            result = preview_wait.wait_for_preview(
                ".", 7763, workflow="preview-hetzner.yml", trigger_comment="/hetzner-preview",
                url_pattern=URL_RE, timeout_minutes=5, poll_seconds=1,
            )
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["url"], "https://ip-9-9-9-9.pr.uibakery.dev")
        self.assertEqual(self.comments_posted, [])
        self.assertEqual(len(self.sleeps), 1)

    def test_triggers_once_when_missing_or_deleted_then_waits_until_ready(self) -> None:
        polls = [0]

        def fake_gh(cwd: Any, *args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if args[:2] == ("pr", "view"):
                polls[0] += 1
                if polls[0] == 1:
                    return _gh_ok(self._pr_doc(body="Status: Deleted\nOld: https://ip-old.pr.uibakery.dev\n"))
                if polls[0] == 2:
                    return _gh_ok(self._pr_doc(body=""))
                return _gh_ok(self._pr_doc(body=f"Commit: `{self.head[:7]}`\nPreview: https://ip-new.pr.uibakery.dev\n"))
            if "deployments" in args[-1]:
                return _gh_ok([])
            if "workflows/preview-hetzner.yml/runs" in args[-1]:
                if polls[0] == 1:
                    return _gh_ok({"workflow_runs": []})
                if polls[0] == 2:
                    return _gh_ok({"workflow_runs": [
                        {"id": 22, "event": "issue_comment", "display_title": self.pr_title,
                         "created_at": "2026-12-17T10:05:00Z", "status": "queued", "conclusion": None,
                         "html_url": "https://ci/22"},
                    ]})
                return _gh_ok({"workflow_runs": [
                    {"id": 22, "event": "issue_comment", "display_title": self.pr_title,
                     "created_at": "2026-12-17T10:05:00Z", "status": "completed", "conclusion": "success",
                     "html_url": "https://ci/22"},
                ]})
            if args[:2] == ("pr", "comment"):
                self.comments_posted.append(args[-1])
                return subprocess.CompletedProcess(["gh"], 0, "", "")
            raise AssertionError(args)

        with mock.patch.object(preview_wait, "_gh", side_effect=fake_gh):
            result = preview_wait.wait_for_preview(
                ".", 7763, workflow="preview-hetzner.yml", trigger_comment="/hetzner-preview",
                url_pattern=URL_RE, timeout_minutes=5, poll_seconds=1,
            )
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["url"], "https://ip-new.pr.uibakery.dev")
        self.assertTrue(result["triggered"])
        self.assertEqual(self.comments_posted, ["/hetzner-preview"])

    def test_failed_preview_build_returns_stand_fallback_without_retriggering(self) -> None:
        runs = {"workflow_runs": [{"id": 33, "event": "pull_request", "head_sha": self.head,
                                   "status": "completed", "conclusion": "failure",
                                   "html_url": "https://ci/33"}]}

        def fake_gh(cwd: Any, *args: str, **kwargs: Any) -> subprocess.CompletedProcess[str]:
            if args[:2] == ("pr", "view"):
                return _gh_ok(self._pr_doc())
            if "deployments" in args[-1]:
                return _gh_ok([])
            if "workflows/preview-hetzner.yml/runs" in args[-1]:
                return _gh_ok(runs)
            if args[:2] == ("pr", "comment"):
                self.comments_posted.append(args[-1])
                return subprocess.CompletedProcess(["gh"], 0, "", "")
            raise AssertionError(args)

        with mock.patch.object(preview_wait, "_gh", side_effect=fake_gh):
            result = preview_wait.wait_for_preview(
                ".", 7763, workflow="preview-hetzner.yml", trigger_comment="/hetzner-preview",
                url_pattern=URL_RE, timeout_minutes=5, poll_seconds=1,
            )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["fallback"], "stand")
        self.assertEqual(self.comments_posted, [])

    def test_agent_review_wait_preview_cli_reads_run_dir_and_handles_local_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            (run_dir / scheme.RUN_FILE).write_text(yaml.safe_dump({
                "kind": scheme.RUN_KIND, "skill": "review-task", "size": "standard", "target": "UIB-7763",
                "workspace": tmp, "vendor": "claude", "mode": "interactive", "status": "waiting",
                "options": {}, "marks": [], "warnings": [],
                "review": {"repo": tmp, "head": self.head, "pr": 7763,
                           "pr_info": {"url": "https://github.com/acme/app/pull/7763"}},
            }), encoding="utf-8")
            with mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(SKILLS)}), \
                    mock.patch.object(preview_wait, "wait_for_preview",
                                      return_value={"status": "ready", "url": "https://ip-1.pr.uibakery.dev"}) as waited:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = scheme.main("review-task", ["wait-preview", str(run_dir), "--workflow", "preview-hetzner.yml"])
            self.assertEqual(code, scheme.EXIT_DONE)
            self.assertEqual(yaml.safe_load(out.getvalue())["url"], "https://ip-1.pr.uibakery.dev")
            self.assertEqual(waited.call_args.args[1], 7763)
            self.assertEqual(waited.call_args.kwargs["repo"], "acme/app")

            # Local diff review without PR returns exit 1 with stand fallback.
            (run_dir / scheme.RUN_FILE).write_text(yaml.safe_dump({
                "kind": scheme.RUN_KIND, "skill": "review-task", "size": "standard", "target": None,
                "workspace": tmp, "vendor": "claude", "mode": "interactive", "status": "waiting",
                "options": {}, "marks": [], "warnings": [],
                "review": {"repo": tmp, "head": self.head, "pr": None, "pr_info": {}},
            }), encoding="utf-8")
            with mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(SKILLS)}):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = scheme.main("review-task", ["wait-preview", str(run_dir)])
            self.assertEqual(code, scheme.EXIT_FAILED)
            self.assertEqual(yaml.safe_load(out.getvalue())["status"], "no_pr")


if __name__ == "__main__":
    unittest.main()
