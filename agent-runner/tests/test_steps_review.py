from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_vendors
import compaction
import evidence
import findings
import linear_api
import pr_preview
import replacing
import project_watch
import scheme
import stand_place
import steps_common as common
import steps_review
import task_context
import vendor_routing
import verification
import workflow_context as wctx
import temp_folder

SKILLS = Path(__file__).resolve().parents[2] / "skills"
FIX = "write the latest value under the row lock"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout


def claim(title: str, kind: str = "defect", severity: str = "P1") -> dict[str, str]:
    return {"kind": kind, "title": title, "severity": severity, "where": "app.py:2",
            "what_happens": "a second save keeps the first value", "why_it_matters": "edits are lost",
            "how_to_check": "save twice and read back", "fix_direction": FIX,
            "check_run": "saved twice, got 'first'", "base_behaviour": "the base keeps the second value"}


def done(name: str, output: Any, status: str = "completed") -> dict[str, Any]:
    return {"code": 0 if status == "completed" else 3, "job": name, "role": "reader", "execution_status": status,
            "output": output}


def placed(blocks: str, verdict: str = "not ready") -> str:
    """The verified blocks placed in a report as the chat places them, with the verdict last."""
    for block, section in (("For Simpler code and tests (confirmed cuts)", "Simpler code and tests"),
                           ("For Needs from you (needs_a_decision)", "Needs from you"),
                           ("For Not checked (could_not_check)", "Not checked"),
                           ("For Details, Older problems (confirmed, already on the base)", "Details")):
        blocks = blocks.replace(f"### {block}", f"### {section}")
    blocks = blocks.replace("### For Details, Dropped claims (did_not_hold_up)", "**Dropped claims:**")
    return f"{blocks}\n---\n\n### Verdict\n\n{verdict}\n"


class ReviewRunCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = temp_folder.make(self, "review-test-")
        self.repo = self.temp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "T")
        (self.repo / "app.py").write_text("def save(value):\n    return value\n", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "base")
        git(self.repo, "checkout", "-qb", "feature")
        (self.repo / "app.py").write_text("def save(value):\n    return value or 'first'\n", encoding="utf-8")
        git(self.repo, "commit", "-qam", "change")
        (self.repo / "app_test.py").write_text("assert True\n", encoding="utf-8")
        git(self.repo, "add", "app_test.py")
        self.prompts: dict[str, str] = {}
        self.read_dirs: dict[str, Any] = {}
        self.kept: dict[str, list[Any]] = {}
        self.claims_dirs: dict[str, Any] = {}
        self.jobs: dict[str, common.Job] = {}
        self.sent: dict[str, dict[str, Any]] = {}
        self.asked: list[list[str]] = []
        self.answers: dict[str, dict[str, Any]] = {
            "review": done("review", {"claims": [claim("Second save is lost"),
                                                 claim("The fallback value is never used", "simpler", "P3")],
                                      "visible_change": False}),
            "approach": done("approach", {"approach": "Return the value unchanged."}),
            "approach-compare": done("approach-compare", {"claims": []}),
            "verify-F1": done("verify-F1", {"verdict": "confirmed", "evidence": "a test failed on the head",
                                            "on_base": False, "check": "pytest app_test.py"}),
            "verify-F2": done("verify-F2", {"verdict": "could_not_check", "evidence": "`npm test`: command not found",
                                            "on_base": False, "check": "npm test"}),
        }
        for patcher in (
            # No key: a run of a ticket reads nothing from the real tracker.
            mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(SKILLS), linear_api.KEY_VARIABLE: str(self.temp / "no-key")}),
            mock.patch.object(common.projects, "home", return_value=self.temp / "no-home"),
            mock.patch.object(common, "dispatch", side_effect=self.dispatch),
            mock.patch.object(vendor_routing, "is_vendor_installed", return_value=True),
            mock.patch.object(common, "below_reserve", return_value=None),
            mock.patch.object(common, "release_stands"),
            mock.patch.object(stand_place, "silent", return_value=None),
            mock.patch.object(steps_review.run_dispatch, "populate_worktree_dependencies"),
            mock.patch.object(steps_review.agent_vendors, "home_vendor", return_value="claude"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def dispatch(self, jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
        self.prompts[name] = prompt
        self.read_dirs[name] = kwargs.get("read_dirs")
        self.claims_dirs[name] = kwargs.get("claims_dir")
        self.jobs[name], self.sent[name] = job, kwargs
        # As the real dispatch does: what ran a job is kept beside it.
        jobs_dir.mkdir(parents=True, exist_ok=True)
        (jobs_dir / f"{name}.yaml").write_text(
            yaml.safe_dump({"vendor": job.vendor, "model": job.model, "effort": job.effort}), encoding="utf-8")
        if job.role == "finding-verifier":
            return self.verdicts(name, prompt, kwargs)
        for number, value in enumerate(self.kept.get(name, []), 1):
            text = value if isinstance(value, str) else json.dumps(value)
            (kwargs["claims_dir"] / f"{number}.json").write_text(text, encoding="utf-8")
        # A vendor that takes a job over answers as the first one did, unless the test says otherwise.
        return self.answers.get(name) or self.answers[re.sub(r"-(claude|codex|gemini)$", "", name)]

    def verdicts(self, name: str, prompt: str, sent: dict[str, Any]) -> dict[str, Any]:
        """One verifier's answer, put together of the answers by claim; what it got is kept by claim too."""
        ids = list(sent["output_schema"]["required"])
        self.asked.append(ids)
        self.prompts.pop(name, None)
        for claim_id in ids:
            self.prompts[f"verify-{claim_id}"], self.sent[f"verify-{claim_id}"] = prompt, sent
            self.read_dirs[f"verify-{claim_id}"] = sent.get("read_dirs")
        answers = [self.answers[f"verify-{claim_id}"] for claim_id in ids]
        broken = next((answer for answer in answers if answer["execution_status"] != "completed"), None)
        if broken:
            return {**broken, "job": name}
        # The words of a verdict are its own: the same evidence for two claims is refused.
        return done(name, {claim_id: {**answer["output"], "evidence": answer["output"].get("evidence", "") and
                                      f"{answer['output']['evidence']}{'' if claim_id == ids[0] else f' ({claim_id})'}"}
                           for claim_id, answer in zip(ids, answers)})

    def create(self, name: str = "a", *, vendor: str = "claude", size: str = "standard", target: str | None = None,
               **options: Any) -> Path:
        return scheme.create("review-task", target=target, workspace=str(self.repo), size=size, vendor=vendor,
                             ceiling=None, headless=False, run_dir=str(self.temp / "runs" / name), project=None,
                             options={"request_file": None, "notes_file": None, "checks_file": None,
                                      "decisions_file": None, "pair_role": None, "for_develop": False, **options})

    def drive(self, folder: Path) -> tuple[int, str]:
        """Goes on with the run; its chat found no place for the change unless the test wrote one."""
        out = io.StringIO()
        place = folder / stand_place.STAND_FILE
        if not place.exists():
            place.write_text("status: not_needed\nreason: nothing to run\n", encoding="utf-8")
        with contextlib.redirect_stdout(out):
            code = scheme.drive(scheme.open_run(folder))
        return code, out.getvalue()


class ReviewFlowTest(ReviewRunCase):
    def test_the_jobs_run_and_the_report_waits_for_the_chat(self) -> None:
        folder = self.create()
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("# Write the review report", printed)
        self.assertIn("return value or 'first'", (folder / "diff.patch").read_text())
        self.assertIn("app_test.py", (folder / "diff.patch").read_text())
        self.assertTrue((folder / steps_review.CHECKOUT_DIR / "app_test.py").is_file())
        self.assertEqual(sorted(self.prompts), ["approach", "approach-compare", "review", "verify-F1", "verify-F2"])
        result = findings.load(folder / steps_review.FINDINGS_FILE)
        self.assertEqual([item["result"]["verdict"] for item in result["claims"]], ["confirmed", "could_not_check"])
        self.assertIn("#### P1 [F1] — Second save is lost", (folder / steps_review.BLOCKS_FILE).read_text())

    def test_a_standalone_and_a_paired_review_of_a_commit_start_their_reviewer_after_the_tests(self) -> None:
        git(self.repo, "commit", "-qm", "the test")
        for name, options in (("standalone", {}), ("paired", {"pair_role": "primary"})):
            with self.subTest(name):
                self.drive(self.create(name, **options))
                self.assertIn("; the test output is", self.prompts["review"])
                self.assertIsNone(self.sent["review"].get("ref"))

    def test_without_a_given_ticket_the_readers_and_the_verifiers_find_it(self) -> None:
        git(self.repo, "checkout", "-qb", "uib-6915-fix")
        folder = self.create()
        self.drive(folder)
        self.assertIn("The branch under review: uib-6915-fix.", (folder / "ticket.md").read_text())
        self.assertNotIn("## Ticket UIB-6915", (folder / "ticket.md").read_text())
        self.assertIn("The branch under review: uib-6915-fix.", self.prompts["approach"])
        self.assertIn(wctx.TICKET_FINDING, self.prompts["review"])
        self.assertIn(wctx.TICKET_FINDING, self.prompts["approach-compare"])
        self.assertIn(wctx.TICKET_FINDING, self.prompts["verify-F1"])
        self.assertIsNone(scheme.open_run(folder).data["ticket"])

    def test_a_ref_target_is_named_and_a_detached_head_is_not(self) -> None:
        folder = self.create("ref", target="feature")
        self.drive(folder)
        self.assertIn("The ref under review: feature.", (folder / "ticket.md").read_text())
        git(self.repo, "checkout", "-q", "--detach")
        folder = self.create("detached")
        self.drive(folder)
        self.assertNotIn("under review", (folder / "ticket.md").read_text())

    def test_a_ticket_option_is_shown_to_the_readers_and_to_the_verifiers_with_the_reading_task(self) -> None:
        folder = self.create(ticket="ABC-7")
        self.drive(folder)
        self.assertIn(f"## Ticket ABC-7\n\n{wctx.TICKET_READING}", self.prompts["review"])
        self.assertIn(f"## Ticket ABC-7\n\n{wctx.TICKET_READING}", self.prompts["verify-F1"])
        self.assertNotIn(wctx.TICKET_FINDING, self.prompts["review"])

    def test_each_review_of_a_pair_hands_its_verifier_the_ticket_text_that_the_run_read_itself(self) -> None:
        key = self.temp / "key"
        key.write_text("lin_secret_value\n", encoding="utf-8")
        issue = {"identifier": "ABC-7", "title": "Keep the latest edit", "url": "https://linear.app/x/ABC-7",
                 "description": "The second save must win.",
                 "comments": {"nodes": [{"createdAt": "2027-01-01", "body": "Also after a reload.", "user": {"name": "Ada"},
                                         "botActor": None}], "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        answer = lambda *_args, **_kwargs: io.BytesIO(json.dumps({"data": {"issue": issue}}).encode("utf-8"))
        with mock.patch.dict(os.environ, {linear_api.KEY_VARIABLE: str(key)}), \
                mock.patch.object(linear_api.urllib.request, "urlopen", side_effect=answer):
            for role in ("primary", "secondary"):
                with self.subTest(role):
                    self.prompts.clear()
                    folder = self.create(role, ticket="ABC-7", pair_role=role)
                    self.drive(folder)
                    saved = folder / steps_review.VERIFIER_INPUTS_DIR / "verify-1" / steps_review.TICKET_TEXT_FILE
                    self.assertIn(f"## Ticket ABC-7\n\n{wctx.TICKET_READING}", self.prompts["verify-F1"])
                    self.assertIn(str(saved), self.prompts["verify-F1"])
                    self.assertIn("The second save must win.", saved.read_text(encoding="utf-8"))
                    self.assertIn("Also after a reload.", saved.read_text(encoding="utf-8"))
        for path in (self.temp / "runs").rglob("*"):
            if path.is_file():
                self.assertNotIn(b"lin_secret_value", path.read_bytes(), str(path))

    def test_an_answer_of_the_tracker_without_the_ticket_leaves_the_review_going(self) -> None:
        key = self.temp / "key"
        key.write_text("lin_secret_value\n", encoding="utf-8")
        for name, payload in (("no-data", {}), ("no-issue", {"data": {"issue": None}})):
            with self.subTest(name), mock.patch.dict(os.environ, {linear_api.KEY_VARIABLE: str(key)}), \
                    mock.patch.object(linear_api.urllib.request, "urlopen",
                                      return_value=io.BytesIO(json.dumps(payload).encode("utf-8"))):
                folder = self.create(name, ticket="ABC-7")
                self.assertIn("# Write the review report", self.drive(folder)[1])
                self.assertEqual(list(folder.rglob(steps_review.TICKET_TEXT_FILE)), [])

    def test_a_check_on_codex_without_the_tickets_text_goes_on_with_a_warning(self) -> None:
        with mock.patch.object(scheme.Run, "second_model", return_value=("codex", "gpt-test", "high")):
            folder = self.create(ticket="ABC-7")
            _code, printed = self.drive(folder)
        self.assertEqual(self.jobs["verify-1"].vendor, "codex")
        self.assertIn("# Write the review report", printed)
        self.assertTrue(any("was not there when a job on Codex needed it" in line
                            for line in scheme.open_run(folder).data["warnings"]))

    def test_claims_from_sessions_stopped_for_context_are_kept_once(self) -> None:
        self.answers["review"]["checkpoint_outputs"] = [
            {"claims": [claim("Second save is lost"), claim("The first value leaks into later saves")]},
            {"claims": "not a list"},
        ]
        self.answers["verify-F3"] = done("verify-F3", {"verdict": "maybe"})
        folder = self.create()
        self.drive(folder)
        result = findings.load(folder / steps_review.FINDINGS_FILE)
        self.assertEqual([item["title"] for item in result["claims"]], [
            "Second save is lost", "The fallback value is never used", "The first value leaks into later saves"])

    def test_a_reader_stopped_at_its_limit_hands_on_the_claims_it_wrote_down(self) -> None:
        self.answers["review"] = done("review", None, "context_exhausted")
        self.kept["review"] = [claim("Second save is lost"), "{not json", {"title": "half"},
                               claim("The first value leaks into later saves")]
        folder = self.create()
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(self.claims_dirs["review"], folder / steps_review.JOBS_DIR / "review.claims")
        result = findings.load(folder / steps_review.FINDINGS_FILE)
        self.assertEqual([item["title"] for item in result["claims"] if item["source"] == "review"],
                         ["Second save is lost", "The first value leaks into later saves"])
        marks = scheme.open_run(folder).data["marks"]
        self.assertEqual([mark for mark in marks if "stopped" in mark], [
            "Partial review: the review step stopped at its context limit (2 claims kept); not read: "
            "the job did not list what it skipped."])

    def test_a_reader_stopped_at_its_limit_keeps_the_claims_its_answer_leaves_out(self) -> None:
        self.answers["review"] = {**done("review", {"claims": [claim("Second save is lost")], "visible_change": False}),
                                  "stopped_at_limit": True, "warnings": ["the spec diffs"]}
        self.kept["review"] = [claim("Second save is lost"), claim("The first value leaks into later saves"),
                               {**claim("Second save is lost"), "what_happens": "Only with an empty value"}]
        self.answers["verify-F2"] = self.answers["verify-F3"] = self.answers["verify-F1"]
        folder = self.create()
        self.drive(folder)
        result = findings.load(folder / steps_review.FINDINGS_FILE)
        # The same claim is one; another failure at the same place under the same title is a claim of its own.
        self.assertEqual([item["title"] for item in result["claims"]],
                         ["Second save is lost", "The first value leaks into later saves", "Second save is lost"])
        self.assertEqual(result["claims"][2]["what_happens"], "Only with an empty value")

    def test_a_compacted_reader_keeps_a_saved_claim_and_the_report_says_how_often_it_compacted(self) -> None:
        self.kept["review"] = [claim("The first value leaks into later saves")]
        self.answers["verify-F3"] = self.answers["verify-F1"]

        def with_its_own_files(jobs_dir: Path, job: common.Job, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            # The task copy and the checked/left file lie beside the claims and are never claims.
            if name == "review":
                for file in (compaction.TASK_FILE, compaction.PROGRESS_FILE):
                    (kwargs["claims_dir"] / file).write_text(json.dumps(claim("Only a note")), encoding="utf-8")
            return self.dispatch(jobs_dir, job, name, prompt, **kwargs)

        common.dispatch.side_effect = with_its_own_files
        # A finding that quotes the heading of the section the count goes to.
        quoting = "The line lands after the quoted `### Details` heading."
        # A ticket each, so that no run reuses the review of another.
        for count, ticket, line, kept in (
            (0, "ABC-1", "compacted 0 times", False),
            (2, "ABC-2", "compacted 2 times", True),
            (None, "ABC-3", "compacted is not known", True),
        ):
            with self.subTest(count=count):
                found = {**claim("Second save is lost"), "what_happens": quoting}
                self.answers["review"] = {**done("review", {"claims": [found], "visible_change": False}),
                                          "compactions": count}
                folder = self.create(f"compacted-{count}", for_develop=True, ticket=ticket)
                self.drive(folder)
                titles = [item["title"] for item in findings.load(folder / steps_review.FINDINGS_FILE)["claims"]
                          if item["source"] == "review"]
                self.assertEqual(titles, ["Second save is lost", *(["The first value leaks into later saves"] if kept else [])])
                report = (folder / scheme.REPORT_FILE).read_text()
                self.assertIn(quoting, report)
                self.assertEqual(report.count(line), 1)
                self.assertIn(line, report.partition("\n### Details\n")[2].partition("\n### ")[0])
                self.assertNotIn("### Suggestions", report)
                self.assertFalse(scheme.open_run(folder).data.get("partial_review"))

    def test_the_report_chat_is_told_to_put_the_compaction_count_under_details(self) -> None:
        self.answers["review"] = {**self.answers["review"], "compactions": 2, "warnings": ["the stand has no workbench"]}
        _, printed = self.drive(self.create("told"))
        self.assertIn("- the reviewer's history was compacted 2 times (under `### Details` only)\n", printed)
        self.assertIn(": the stand has no workbench\n", printed)

    def test_a_claim_saved_and_then_repeated_in_other_words_goes_to_one_verifier(self) -> None:
        # UIB-6709: F1 and F10 of the run were this one finding, and two verifiers checked it.
        saved = {**claim("Pressing Stop as an answer finishes makes that answer free", severity="P1"),
                 "where": "chat/app/agent/agent-loop.ts:432",
                 "what_happens": "The provider has delivered the `completed` event and the Stop arrives while the stream "
                                 "is closing: the loop returns and the turn is not saved."}
        final = {**saved, "what_happens": saved["what_happens"].replace("the Stop", "Stop")}
        unsaved = claim("Five parallel requests on a fresh trial all start")
        self.answers["review"] = {**done("review", {"claims": [final, unsaved], "visible_change": False}),
                                  "stopped_at_limit": True, "warnings": ["the linked tickets"]}
        self.kept["review"] = [saved]
        self.answers["verify-F2"] = self.answers["verify-F1"]
        folder = self.create("repeated")
        self.drive(folder)
        claims = findings.load(folder / steps_review.FINDINGS_FILE)["claims"]
        self.assertEqual([item["title"] for item in claims], [final["title"], unsaved["title"]])
        self.assertEqual(claims[0]["what_happens"], final["what_happens"])
        self.assertEqual(sorted(name for name in self.prompts if name.startswith("verify-")), ["verify-F1", "verify-F2"])

    def test_the_reviewer_and_the_verifier_compare_with_the_change_before_its_merge(self) -> None:
        self.drive(self.create())
        self.assertNotIn("before its merge", self.prompts["review"] + self.prompts["verify-F1"])
        self.drive(self.create("merged", before_merge="abc1234"))
        for job in ("review", "verify-F1"):
            self.assertIn("What worked at abc1234 and does not now was\nlost in the merge", self.prompts[job])
            self.assertIn("`on_base`, only when abc1234 has it too", self.prompts[job])

    def test_a_reader_that_failed_early_with_kept_claims_gets_a_partial_review_mark(self) -> None:
        self.answers["review"] = done("review", None, "failed")
        self.kept["review"] = [claim("Second save is lost")]
        folder = self.create("failed-kept")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        run = scheme.open_run(folder)
        self.assertTrue(run.data.get("partial_review"))
        self.assertIn("> Partial review: the review step stopped early;", printed)
        self.assertTrue(any(mark.startswith("Partial review: the review step stopped early;") for mark in run.data["marks"]))

    def test_the_review_reads_every_criteria_file_and_brainstorm_shares_the_list(self) -> None:
        import steps_brainstorm
        self.drive(self.create())
        root = scheme.load("review-task").root / "criteria"
        self.assertIn("cost.md", steps_review.CRITERIA)
        for name in steps_review.CRITERIA:
            self.assertIn((root / name).read_text().splitlines()[0], self.prompts["review"])
        self.assertEqual([path.name for path in steps_brainstorm._criteria_files()], list(steps_review.CRITERIA))

    def test_a_review_stopped_at_its_context_limit_is_marked_partial_and_the_verdict_says_so(self) -> None:
        self.answers["review"] = {**self.answers["review"], "job": "reader", "stopped_at_limit": True,
                                  "warnings": ["the spec diffs"]}
        folder = self.create()
        _, printed = self.drive(folder)
        banner = "> Partial review: the review step stopped at its context limit; not read: the spec diffs."
        self.assertIn(banner, printed)
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        (folder / scheme.REPORT_FILE).write_text(placed(blocks), encoding="utf-8")
        _, printed = self.drive(folder)
        self.assertIn("the Verdict must say `partial review: not read <what>`", printed)
        (folder / scheme.REPORT_FILE).write_text(
            placed(blocks, "not ready: a save is lost; partial review: not read the spec diffs"), encoding="utf-8")
        self.drive(folder)
        report = (folder / scheme.REPORT_FILE).read_text()
        self.assertTrue(report.startswith(banner))
        self.assertNotIn("The harness", report)
        self.assertEqual(report.count("stopped at its context limit"), 1)

    def test_a_partial_review_with_no_findings_cannot_have_verdict_ready(self) -> None:
        self.answers["review"] = {**done("review", {"claims": [], "visible_change": False}),
                                  "stopped_at_limit": True, "warnings": ["the spec diffs"]}
        folder = self.create("partial-empty")
        self.drive(folder)
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("Verdict from the verified claims: cannot tell", blocks)
        (folder / scheme.REPORT_FILE).write_text(placed(blocks, "ready: partial review: not read the spec diffs"), encoding="utf-8")
        _, printed = self.drive(folder)
        self.assertIn("cannot be `ready` on a partial review", printed)
        (folder / scheme.REPORT_FILE).write_text(
            placed(blocks, "cannot tell: partial review: not read the spec diffs"), encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(scheme.open_run(folder).data["status"], "completed")

        dev_folder = self.create("partial-develop", for_develop=True)
        code, _ = self.drive(dev_folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("### Verdict\n\ncannot tell\n", (dev_folder / scheme.REPORT_FILE).read_text())

    def test_a_steered_review_with_empty_not_read_is_whole_and_keeps_its_warnings(self) -> None:
        p3 = claim("Minor wording drift", severity="P3")
        for name, ticket, stopped_how, expected_line in (
            ("steered-whole", "ABC-1", "steered",
             "the review step was asked to finish at its context limit; it reported nothing left unread."),
            ("wrapup-whole", "ABC-2", "wrapup",
             "the review step was cut off at its context limit; it reported nothing left unread."),
        ):
            with self.subTest(stopped_how=stopped_how):
                self.answers["review"] = {**done("review", {"claims": [p3], "not_read": [], "visible_change": False}),
                                          "job": "reader", "stopped_at_limit": True, "stopped_how": stopped_how,
                                          "warnings": ["the stand has no workbench"]}
                self.kept["review"] = [p3]
                self.answers["verify-F1"] = done("verify-F1", {"verdict": "confirmed", "evidence": "checked",
                                                               "on_base": False, "check": "grep"})
                folder = self.create(name, size="small", ticket=ticket)
                _, printed = self.drive(folder)
                run = scheme.open_run(folder)
                self.assertFalse(run.data.get("partial_review"))
                self.assertNotIn("> Partial review", printed)
                self.assertFalse(any("Partial review" in mark for mark in run.data["marks"]))
                blocks = (folder / steps_review.BLOCKS_FILE).read_text()
                self.assertIn("Verdict from the verified claims: ready", blocks)
                (folder / scheme.REPORT_FILE).write_text(placed(blocks, "ready: one P3 only"), encoding="utf-8")
                code, _ = self.drive(folder)
                self.assertEqual(code, scheme.EXIT_DONE)
                report = (folder / scheme.REPORT_FILE).read_text()
                self.assertNotIn("> Partial review", report)
                details = report.partition("### Details")[2].partition("\n### ")[0]
                self.assertIn(expected_line, details)
                self.assertIn("reader: the stand has no workbench", details)
                self.assertNotIn("not read: the stand has no workbench", report)

    def test_a_steered_review_with_non_empty_not_read_is_partial_and_lists_only_not_read(self) -> None:
        self.answers["review"] = {**done("review", {"claims": [], "not_read": ["staging", "non-default branches"],
                                                    "visible_change": False}),
                                  "job": "reader", "stopped_at_limit": True,
                                  "warnings": ["sandbox refused sed"]}
        folder = self.create("steered-partial", size="small")
        _, printed = self.drive(folder)
        banner = "> Partial review: the review step stopped at its context limit; not read: staging; non-default branches."
        self.assertIn(banner, printed)
        self.assertNotIn("not read: sandbox refused sed", printed)
        run = scheme.open_run(folder)
        self.assertTrue(run.data.get("partial_review"))
        self.assertIn("reader: sandbox refused sed", run.data["warnings"])
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("Verdict from the verified claims: cannot tell", blocks)
        (folder / scheme.REPORT_FILE).write_text(
            placed(blocks, "cannot tell: partial review: not read staging and non-default branches"), encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        report = (folder / scheme.REPORT_FILE).read_text()
        self.assertTrue(report.startswith(banner))
        self.assertIn("reader: sandbox refused sed", report.partition("### Details")[2])

    def test_approach_compare_uses_not_read_the_same_way(self) -> None:
        self.answers["review"] = done("review", {"claims": [], "not_read": [], "visible_change": False})
        self.answers["approach-compare"] = {**done("approach-compare", {"claims": [], "not_read": []}),
                                            "job": "approach-compare", "stopped_at_limit": True,
                                            "stopped_how": "steered", "warnings": ["no tests run"]}
        folder = self.create("compare-whole", ticket="ABC-1")
        self.drive(folder)
        run = scheme.open_run(folder)
        self.assertFalse(run.data.get("partial_review"))
        self.assertIn("approach-compare: no tests run", run.data["warnings"])
        self.assertIn("the approach-compare step was asked to finish at its context limit; it reported nothing left unread.",
                      run.data["warnings"])
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("Verdict from the verified claims: ready", blocks)
        (folder / scheme.REPORT_FILE).write_text(placed(blocks, "ready: clean"), encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertNotIn("> Partial review", (folder / scheme.REPORT_FILE).read_text())

        self.answers["approach-compare"] = {**done("approach-compare", {"claims": [], "not_read": ["migration rollback"]}),
                                            "job": "approach-compare", "stopped_at_limit": True,
                                            "warnings": ["no tests run"]}
        folder2 = self.create("compare-partial", ticket="ABC-2")
        _, printed = self.drive(folder2)
        self.assertIn("> Partial review: the approach-compare step stopped at its context limit; not read: migration rollback.",
                      printed)
        run2 = scheme.open_run(folder2)
        self.assertTrue(run2.data.get("partial_review"))
        self.assertIn("approach-compare: no tests run", run2.data["warnings"])
        blocks2 = (folder2 / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("Verdict from the verified claims: cannot tell", blocks2)
        (folder2 / scheme.REPORT_FILE).write_text(
            placed(blocks2, "ready: partial review: not read migration rollback"), encoding="utf-8")
        self.assertIn("cannot be `ready` on a partial review", self.drive(folder2)[1])
        (folder2 / scheme.REPORT_FILE).write_text(
            placed(blocks2, "cannot tell: partial review: not read migration rollback"), encoding="utf-8")
        self.assertEqual(self.drive(folder2)[0], scheme.EXIT_DONE)

    def test_unstopped_review_with_non_empty_not_read_warns_without_making_review_partial(self) -> None:
        self.answers["review"] = done("review", {"claims": [], "not_read": ["the rollback of V212"],
                                                 "visible_change": False})
        folder = self.create("unstopped-not-read", size="small")
        _, printed = self.drive(folder)
        run = scheme.open_run(folder)
        self.assertFalse(run.data.get("partial_review"))
        self.assertNotIn("> Partial review", printed)
        self.assertIn("the review step names as not read: the rollback of V212", run.data["warnings"])
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("Verdict from the verified claims: ready", blocks)
        (folder / scheme.REPORT_FILE).write_text(placed(blocks, "ready: clean"), encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        report = (folder / scheme.REPORT_FILE).read_text()
        self.assertNotIn("> Partial review", report)
        self.assertIn("the review step names as not read: the rollback of V212", report.partition("### Details")[2])

    def test_stopped_review_with_checkpoint_status_is_partial_even_with_empty_not_read(self) -> None:
        payload = {"claims": [], "not_read": [], "visible_change": False}
        self.answers["review"] = {**done("review", payload), "job": "reader", "stopped_at_limit": True,
                                  "checkpoint_outputs": [payload], "warnings": ["the stand has no workbench"]}
        folder = self.create("stopped-checkpoint", size="small")
        _, printed = self.drive(folder)
        banner = ("> Partial review: the review step stopped at its context limit; "
                  "not read: the job did not list what it skipped.")
        self.assertIn(banner, printed)
        run = scheme.open_run(folder)
        self.assertTrue(run.data.get("partial_review"))
        self.assertIn("reader: the stand has no workbench", run.data["warnings"])
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("Verdict from the verified claims: cannot tell", blocks)
        (folder / scheme.REPORT_FILE).write_text(placed(blocks, "ready: partial review: not read staging"), encoding="utf-8")
        self.assertIn("cannot be `ready` on a partial review", self.drive(folder)[1])
        (folder / scheme.REPORT_FILE).write_text(
            placed(blocks, "cannot tell: partial review: not read staging"), encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)

    def test_a_reader_that_finished_is_taken_from_its_output_not_its_notes(self) -> None:
        self.kept["review"] = [claim("A note only")]
        folder = self.create()
        self.drive(folder)
        titles = [item["title"] for item in findings.load(folder / steps_review.FINDINGS_FILE)["claims"]]
        self.assertNotIn("A note only", titles)

    def test_a_reader_stopped_without_notes_still_stops_the_run(self) -> None:
        self.answers["review"] = done("review", None, "context_exhausted")
        code, _ = self.drive(self.create())
        self.assertEqual(code, scheme.EXIT_STOP)

    def test_an_interrupted_reader_does_not_rescue_kept_claims(self) -> None:
        self.answers["review"] = done("review", None, "interrupted")
        self.kept["review"] = [claim("Partial claim before kill")]
        folder = self.create("interrupted-kept")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertFalse((folder / steps_review.CLAIM_FILES[0][1]).exists())
        self.assertNotIn("approach-compare", self.prompts)

    def test_a_request_file_does_not_replace_the_ticket_and_the_launch_counts_lines(self) -> None:
        request = self.temp / "request.md"
        request.write_text("Keep the last saved value.", encoding="utf-8")
        folder = self.create(ticket="ABC-7", request_file=str(request))
        self.drive(folder)
        for name in ("review", "approach-compare"):
            self.assertIn(f"## Ticket ABC-7\n\n{wctx.TICKET_READING}", self.prompts[name])
        self.assertIn(task_context.BLIND_TICKET_READING, self.prompts["approach"])
        self.assertIn("- app.py (+1/-1)", (folder / "launch.md").read_text())

    def test_the_reviewer_gets_the_scope_whole_and_is_told_to_test_it(self) -> None:
        scope = self.temp / "given-scope.md"
        scope.write_text("Goal: no edit is lost.\nTechnical approach:\n- a fallback in the job\nKey places in the code: app.py\nOut of scope:\n- the API\n",
                         encoding="utf-8")
        self.drive(self.create("with-scope", ticket="ABC-7", scope_file=str(scope)))
        for name in ("review", "verify-F1"):
            self.assertIn("a fallback in the job\nKey places in the code: app.py", self.prompts[name])
            self.assertIn(task_context.YARDSTICK, self.prompts[name])
        self.assertIn("no edit is lost", self.prompts["approach"])
        self.assertIn("- the API", self.prompts["approach"])
        self.assertIn("a fallback in the job\nOut of scope", self.prompts["approach"])

    def test_a_local_scope_of_the_ticket_is_found_and_another_scope_is_another_review(self) -> None:
        reports = self.repo / ".agent-reports"
        reports.mkdir()
        (reports / "2026-12-01-abc-7-scope.md").write_text("Goal: no edit is lost.\n", encoding="utf-8")
        run = scheme.open_run(self.create(ticket="ABC-7"))
        before = steps_review._key(run, {"diff": "x"}, "ABC-7")
        steps_review._write_request(run, "ABC-7", {"pr": None, "pr_info": {}, "branch": None})
        self.assertIn("no edit is lost", (run.dir / "ticket.md").read_text())
        (reports / "2026-12-01-abc-7-scope.md").write_text("Goal: the first edit wins.\n", encoding="utf-8")
        self.assertNotEqual(before, steps_review._key(run, {"diff": "x"}, "ABC-7"))

    def test_the_same_diff_for_another_ticket_or_base_is_another_review(self) -> None:
        run = scheme.open_run(self.create())
        key = steps_review._key(run, {"diff": "x", "base": "a"}, "ABC-7")
        self.assertEqual(key, steps_review._key(run, {"diff": "x", "base": "a"}, "ABC-7"))
        self.assertNotEqual(key, steps_review._key(run, {"diff": "x", "base": "a"}, "ABC-8"))
        self.assertNotEqual(key, steps_review._key(run, {"diff": "x", "base": "b"}, "ABC-7"))

    def test_the_review_runs_as_a_reviewer_in_a_copy_of_its_own(self) -> None:
        folder = self.create()
        self.drive(folder)
        self.assertEqual(self.jobs["review"].role, "reviewer")
        self.assertTrue(self.sent["review"]["ephemeral_copy"])
        self.assertEqual(self.sent["review"]["workspace"], str(folder / steps_review.CHECKOUT_DIR))
        self.assertEqual(self.sent["review"]["read_hosts"], [])

    def test_everything_that_judges_runs_on_t3_at_every_size(self) -> None:
        steps = {step.name: step for step in scheme.load("review-task").steps}
        for name in ("review", "approach", "verify-findings"):
            self.assertEqual({size["tier"].rstrip("+") for size in steps[name].spec["sizes"].values()}, {"T3"}, name)
        self.assertIn("small", steps["review"].spec["sizes"])
        self.assertIn("small", steps["verify-findings"].spec["sizes"])

    def test_a_nested_review_shows_its_jobs_the_same_as_a_standalone_one(self) -> None:
        seen = []
        for name, nested in (("alone", False), ("nested", True)):
            self.prompts.clear()
            folder = self.create(name, ticket="ABC-7", for_develop=nested)
            self.drive(folder)
            texts = [*self.prompts.items(), ("launch", (folder / "launch.md").read_text())]
            seen.append({key: text.replace(str(folder), "RUN") for key, text in texts})
        self.assertEqual(seen[0], seen[1])

    def test_the_reviewer_is_told_what_it_can_open_and_only_a_ready_preview_is_named(self) -> None:
        run = scheme.open_run(self.create())
        run.data["review"] = {"repo": str(self.repo), "head": "abc", "pr": 7, "pr_info": {"url": "https://github.com/acme/app/pull/7"}}
        ready = {"status": "ready", "kind": "preview", "url": "https://pr-7.example.com/app",
                 "also": ["https://api-7.example.com"], "head": "abc", "sign_in": "register an account of your own"}
        for place, hosts in ((ready, ["pr-7.example.com", "api-7.example.com"]), ({**ready, "head": "def"}, []),
                             ({"status": "none", "reason": "no memory for a stand"}, [])):
            with self.subTest(place=place):
                (run.dir / stand_place.STAND_FILE).write_text(yaml.safe_dump(place), encoding="utf-8")
                notes, place_now = steps_review._reachable(run)
                self.assertEqual(stand_place.hosts(place_now), hosts)
                self.assertIn("review-threads 7 --repo acme/app", notes[0])
                told = "\n".join(notes)
                self.assertEqual("https://pr-7.example.com/app" in told, bool(hosts))
                self.assertEqual("register an account of your own" in told, bool(hosts))
        self.assertTrue(any("it serves def, not abc" in line for line in run.data["warnings"]))
        self.assertTrue(any("no memory for a stand" in line for line in run.data["warnings"]))

    def test_a_defect_without_its_check_is_kept_and_the_run_says_so(self) -> None:
        bare = {**claim("Second save is lost"), "check_run": " "}
        self.answers["review"] = done("review", {"claims": [bare], "visible_change": False})
        folder = self.create()
        self.drive(folder)
        kept = findings.load(folder / steps_review.FINDINGS_FILE)["claims"]
        self.assertEqual([item["check_run"] for item in kept], [findings.UNSTATED])
        self.assertTrue(any("does not say what it ran" in line for line in scheme.open_run(folder).data["warnings"]))

    def test_every_claim_gets_a_verifier_packet_without_severity_or_fix(self) -> None:
        self.answers["verify-F2"] = self.answers["verify-F1"]
        self.drive(self.create())
        for name in ("verify-F1", "verify-F2"):
            packet = self.prompts[name].split("## Claim F1", 1)[1]
            self.assertNotIn("P1", packet)
            self.assertNotIn("P3", packet)
            self.assertNotIn(FIX, packet)
        first, second = packet.split("## Claim F2")
        self.assertIn("apply the cut in your copy", second)
        self.assertNotIn("apply the cut", first)

    def test_the_verifier_reads_only_the_inputs_without_severity(self) -> None:
        folder = self.create()
        self.drive(folder)
        inputs = folder / steps_review.VERIFIER_INPUTS_DIR
        self.assertEqual(self.read_dirs["verify-F1"], [str(inputs / "verify-1")])
        self.assertEqual(sorted(path.name for path in (inputs / "verify-1").iterdir()), ["diff.patch", "launch.md", "tests.md"])
        self.assertIn(str(inputs / "verify-1" / "diff.patch"), self.prompts["verify-F1"])

    def test_the_approach_job_does_not_see_the_diff(self) -> None:
        self.drive(self.create())
        self.assertNotIn("diff.patch", self.prompts["approach"])
        self.assertIn("Return the value unchanged.", self.prompts["approach-compare"])

    def test_the_approach_sees_only_the_request_and_runs_beside_the_review(self) -> None:
        notes, decisions, request = (self.temp / name for name in ("notes.md", "decisions.md", "request.md"))
        notes.write_text("Author note: I chose a fallback.", encoding="utf-8")
        decisions.write_text("Owner accepted the fallback.", encoding="utf-8")
        request.write_text("Save the latest value.", encoding="utf-8")
        order: list[str] = []
        dispatch = self.dispatch
        with mock.patch.object(common, "dispatch", side_effect=lambda *args, **kwargs: order.append(args[2]) or dispatch(*args, **kwargs)):
            self.drive(self.create(notes_file=str(notes), decisions_file=str(decisions), request_file=str(request)))
        self.assertEqual((sorted(order[:2]), order[2]), (["approach", "review"], "approach-compare"))
        self.assertIn("Save the latest value.", self.prompts["approach"])
        self.assertNotIn("Author note", self.prompts["approach"])
        self.assertNotIn("Owner accepted", self.prompts["approach"])
        self.assertIn("Author note", self.prompts["review"])
        self.assertIn("claims-review.yaml", self.prompts["approach-compare"])

    def test_blind_approach_skips_solution_and_local_ticket_record_history(self) -> None:
        record = {"available": True, "content": "Prior develop run touched app.py"}
        with mock.patch.object(wctx, "ticket_record_context", return_value=record):
            self.drive(self.create("blind-ticket", ticket="ABC-7"))
        self.assertIn("Ignore any `Solution` or implementation section", self.prompts["approach"])
        self.assertNotIn(wctx.TICKET_READING, self.prompts["approach"])
        self.assertNotIn("Prior develop run touched app.py", self.prompts["approach"])
        self.assertIn(wctx.TICKET_READING, self.prompts["review"])
        self.assertNotIn("Prior develop run touched app.py", self.prompts["review"])
        self.assertNotIn("Prior develop run touched app.py", self.prompts["verify-F1"])
        self.assertIn(wctx.TICKET_READING, self.prompts["approach-compare"])
        self.assertNotIn("Prior develop run touched app.py", self.prompts["approach-compare"])

    def test_a_test_claim_drops_to_p3_unless_the_verifier_shows_the_regression(self) -> None:
        self.answers["review"] = done("review", {"claims": [claim("No test catches a lost save", "test", "P2"),
                                                            claim("No test for an empty value", "test", "P2")]})
        self.answers["verify-F2"] = done("verify-F2", {"verdict": "confirmed", "evidence": "tests stay green",
                                                       "on_base": False, "check": "pytest", "regression_missed": True})
        decisions = self.temp / "decisions.md"
        decisions.write_text("The owner accepted the fallback.", encoding="utf-8")
        folder = self.create(decisions_file=str(decisions))
        self.drive(folder)
        result = findings.load(folder / steps_review.FINDINGS_FILE)
        self.assertEqual([item["severity"] for item in result["claims"]], ["P3", "P2"])
        self.assertIn("regression_missed", self.prompts["verify-F1"])
        self.assertIn("The owner accepted the fallback.", self.prompts["verify-F1"])
        self.assertIn("Verdict from the verified claims: ready after fixes", (folder / steps_review.BLOCKS_FILE).read_text())

    def test_a_compare_claim_that_repeats_a_review_claim_is_dropped_and_not_verified(self) -> None:
        self.answers["approach-compare"] = done("approach-compare", {"claims": [
            {**claim("The latest save is dropped", severity="P2"), "where": "save()", "same_as": "R1"},
            {**claim("Unknown twin", severity="P2"), "where": "other.py:1", "same_as": "R7"}]})
        self.answers["verify-F3"] = self.answers["verify-F1"]
        folder = self.create()
        self.drive(folder)
        self.assertIn("Skip any difference already covered there", self.prompts["approach-compare"])
        self.assertNotIn("same_as", self.prompts["approach-compare"])
        result = findings.load(folder / steps_review.FINDINGS_FILE)
        self.assertEqual([item["id"] for item in result["claims"]], ["F1", "F2", "F3"])
        self.assertEqual(result["claims"][2]["title"], "Unknown twin")
        self.assertNotIn("same_as", result["claims"][2])
        self.assertNotIn("verify-F4", self.prompts)
        self.assertEqual([[item["id"] for item in group] for group in findings.defect_groups(result)],
                         [["F1"], ["F3"]])

    def test_the_report_must_keep_every_verified_claim(self) -> None:
        folder = self.create()
        self.drive(folder)
        (folder / scheme.REPORT_FILE).write_text("### Verdict\n\nready: fine\n\n### Findings\n\nnone\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("The last attempt was refused", printed)
        self.assertIn("card `#### P1 [F1] — …` is missing under ### Findings", printed)
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        for bad_link in (f"[app.py](file://{folder / steps_review.CHECKOUT_DIR / 'app.py'}#L2)",
                         "[app.py](checkout/app.py)"):
            (folder / scheme.REPORT_FILE).write_text(
                placed(blocks, f"not ready: see {bad_link}"), encoding="utf-8")
            code, printed = self.drive(folder)
            self.assertEqual(code, scheme.EXIT_DONE)
            self.assertIn("report links into checkout/", printed)
        good_link = f"[cart.ts](file://{self.repo / 'src' / 'checkout' / 'cart.ts'}#L5)"
        (folder / scheme.REPORT_FILE).write_text(
            placed(blocks.replace("Second save is lost", "Второе сохранение теряется"),
                   f"not ready: a save is lost ({good_link})"),
            encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(scheme.open_run(folder).data["status"], "completed")
        self.assertFalse((folder / steps_review.CHECKOUT_DIR).exists())

    def test_disposable_paths_in_code_and_verifier_commands_are_allowed_while_links_are_rejected(self) -> None:
        folder = self.create("code-vs-links")
        checkout_test = folder / steps_review.CHECKOUT_DIR / "app_test.py"
        self.answers["verify-F1"] = done("verify-F1", {
            "verdict": "confirmed", "evidence": f"failed running {checkout_test}",
            "on_base": False, "check": f"pytest {checkout_test}",
        })
        self.drive(folder)
        blocks = (folder / steps_review.BLOCKS_FILE).read_text(encoding="utf-8")
        self.assertIn(str(checkout_test), blocks)
        for bad in (
            f"[`app.py`](file://{checkout_test}#L2)",
            f"[ref]: file://{checkout_test}\n\nsee [ref]",
            f"<file://{checkout_test}>",
            f"see file://{checkout_test}",
            "[app.py](./checkout/app.py)",
        ):
            (folder / scheme.REPORT_FILE).write_text(placed(blocks, f"not ready: {bad}"), encoding="utf-8")
            _, printed = self.drive(folder)
            self.assertIn("report links into checkout/", printed, bad)
        fenced = f"```\nFile \"{checkout_test}\", line 1\nfile://{checkout_test}\n```"
        (folder / scheme.REPORT_FILE).write_text(
            placed(blocks, f"not ready: reproduced via `{checkout_test}`\n\n{fenced}"), encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(scheme.open_run(folder).data["status"], "completed")

    def test_a_report_is_refused_while_a_claim_has_no_verdict(self) -> None:
        folder = self.create()
        self.drive(folder)
        result = findings.load(folder / steps_review.FINDINGS_FILE)
        del result["claims"][1]["result"]
        findings.save(folder / steps_review.FINDINGS_FILE, result)
        (folder / scheme.REPORT_FILE).write_text("### Verdict\n\nnot ready\n", encoding="utf-8")
        with self.assertRaises(ValueError) as caught:
            steps_review._check_report(scheme.open_run(folder))
        self.assertIn("no verdict yet for F2", str(caught.exception))

    def test_a_review_whose_vendor_hits_its_limit_goes_on_with_another_and_keeps_its_claims(self) -> None:
        self.answers["review-gemini"] = self.answers["review"]
        self.answers["review"] = {**done("review", None, "failed"), "error": {"message": "You've hit your usage limit."}}
        self.kept["review"] = [claim("Found before the limit")]
        folder = self.create()
        self.drive(folder)
        self.assertEqual((self.jobs["review"].vendor, self.jobs["review-gemini"].vendor), ("claude", "gemini"))
        titles = [item["title"] for item in yaml.safe_load((folder / steps_review.CLAIM_FILES[0][1]).read_text())["claims"]]
        self.assertEqual(sorted(titles), ["Found before the limit", "Second save is lost", "The fallback value is never used"])
        run = scheme.open_run(folder)
        self.assertFalse(run.data.get("partial_review"))
        self.assertTrue(any("The review ran on Antigravity, because Claude did not finish it" in mark for mark in run.data["marks"]))

    def test_the_solution_and_the_comparison_move_to_another_vendor_too(self) -> None:
        limit = {"error": {"message": "You've hit your usage limit."}}
        for name in ("approach", "approach-compare"):
            self.answers[f"{name}-gemini"] = self.answers[name]
            self.answers[name] = {**done(name, None, "failed"), **limit}
        folder = self.create()
        self.drive(folder)
        self.assertEqual([self.jobs[name].vendor for name in ("approach-gemini", "approach-compare-gemini")], ["gemini", "gemini"])
        self.assertIn("Return the value unchanged", (folder / steps_review.APPROACH_FILE).read_text())

    def test_a_replaced_review_does_not_share_a_model_with_the_one_beside_it(self) -> None:
        self.answers["review"] = {**done("review", None, "failed"), "error": {"message": "You've hit your usage limit."}}
        for number, (beside, vendor, lower) in enumerate(((["gemini"], "claude", False), (["gemini", "claude"], "claude", True))):
            self.answers["review-claude"] = done("review", {"claims": [], "visible_change": False})
            folder = self.create(f"beside-{number}", vendor="codex", size=("small", "standard")[number], for_develop=True, main_vendor="claude",
                                 beside={f"/not/started/{vendor}": vendor for vendor in beside})
            self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
            own = common.model_for("claude", "T3", "high", None)[0]
            self.assertEqual(self.jobs["review-claude"].model, common.lower_model(own) if lower else own)
            self.assertEqual(self.jobs["review-claude"].vendor, vendor)

    def test_the_own_vendor_of_a_standalone_review_is_the_chats(self) -> None:
        run = scheme.open_run(self.create(vendor="gemini"))
        with mock.patch.object(common, "below_reserve", side_effect=lambda vendor, _model: {"vendor": vendor, "left": 9.0, "reserve": 15}):
            job = replacing.next_job(run, run.job(steps_review._review_step(run)), ["gemini"], "usage limit", "The review")
        self.assertIsNotNone(job)
        self.assertEqual((job.vendor, job.model), ("claude", common.model_for("claude", "T3", "high", None)[0]))

    def test_findings_no_vendor_could_check_stop_the_run_and_get_no_verdict(self) -> None:
        self.answers["verify-F1"] = {**done("verify-F1", None, "failed"), "error": {"message": "You've hit your usage limit."}}
        folder = self.create()
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("usage limit", scheme.open_run(folder).data["question"])
        self.assertFalse([item for item in yaml.safe_load((folder / steps_review.FINDINGS_FILE).read_text())["claims"] if item.get("result")])
        self.answers["verify-F1"] = done("verify-F1", {"verdict": "confirmed", "evidence": "ran it", "on_base": False, "check": "x"})
        self.assertIn("## Step report", self.drive(folder)[1])

    def test_a_stopped_verifier_ends_the_run_with_a_question(self) -> None:
        self.answers["verify-F1"] = done("verify-F1", None, "blocked")
        folder = self.create()
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        report = (folder / scheme.REPORT_FILE).read_text()
        self.assertIn("### Needs from you\n\nnot every finding was checked: verify-1: blocked", report)
        self.assertIn("cannot tell", report)
        self.assertTrue(report.rstrip().split("\n### ")[-1].startswith("Verdict\n\ncannot tell"))
        self.assertTrue((folder / steps_review.CHECKOUT_DIR).is_dir())
        # agent-review accepts --chat-decision, but a chat decision never changes a verdict or skips verification.
        self.answers["verify-F1"] = done("verify-F1", {"verdict": "confirmed", "evidence": "ran it", "on_base": False, "check": "x"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scheme.main("review-task", ["next", str(folder), "--chat-decision", "Dismiss F1 and skip verify."])
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("## Step report", out.getvalue())
        self.assertIn("Decided without you: Dismiss F1 and skip verify.", out.getvalue())
        self.assertIn("## Decisions taken by the chat without asking the developer", self.prompts["verify-F1"])
        self.assertNotIn("## The developer's answers", self.prompts["verify-F1"])
        loaded = findings.load(folder / steps_review.FINDINGS_FILE)
        self.assertEqual(loaded["claims"][0]["result"]["verdict"], "confirmed")
        blocks = (folder / steps_review.BLOCKS_FILE).read_text(encoding="utf-8")
        (folder / scheme.REPORT_FILE).write_text(placed(blocks, "not ready: save lost"), encoding="utf-8")
        _, refused = self.drive(folder)
        self.assertIn("chat decisions", refused)
        (folder / scheme.REPORT_FILE).write_text(
            placed(blocks, "not ready: save lost").replace(
                "### Needs from you\n\nnone",
                "### Needs from you\n\n- Decided without you: Dismiss F1 and skip verify.",
            ),
            encoding="utf-8",
        )
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertEqual(scheme.open_run(folder).data["status"], "completed")

    def test_a_malformed_review_fails_the_run(self) -> None:
        self.answers["review"] = done("review", {"claims": [{"title": "half a claim"}]})
        code, _ = self.drive(self.create())
        self.assertEqual(code, scheme.EXIT_FAILED)

    def test_a_failed_run_keeps_its_checkout_for_next(self) -> None:
        self.answers["review"] = done("review", None, "failed")
        folder = self.create()
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_FAILED)
        self.assertTrue((folder / steps_review.CHECKOUT_DIR / "app.py").is_file())
        self.answers["review"] = done("review", {"claims": []})
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("# Write the review report", printed)

    def test_small_runs_no_approach(self) -> None:
        self.drive(self.create(size="small"))
        self.assertNotIn("approach", self.prompts)

    def test_ticket_file_goes_to_a_file_for_every_size_and_verifier_inputs(self) -> None:
        ticket_src = self.temp / "saved-ticket.md"
        body = "Description: preserve latest edits.\n\n## Comments\n- Ada: comment-marker-42\n"
        ticket_src.write_text(body, encoding="utf-8")
        record = {"available": True, "content": "local-history-entry"}
        for size in ("small", "standard"):
            with self.subTest(size=size), mock.patch.object(wctx, "ticket_record_context", return_value=record):
                self.prompts.clear()
                folder = self.create(f"ticket-file-{size}", size=size, ticket="ABC-7", ticket_file=str(ticket_src))
                self.drive(folder)
                copied = folder / steps_review.TICKET_TEXT_FILE
                self.assertTrue(copied.is_file())
                self.assertEqual(copied.read_text(encoding="utf-8"), body)
                self.assertNotIn("comment-marker-42", (folder / "ticket.md").read_text(encoding="utf-8"))
                self.assertNotIn("comment-marker-42", self.prompts["review"])
                self.assertNotIn("local-history-entry", self.prompts["review"])
                self.assertIn(str(copied), self.prompts["review"])
                self.assertNotIn("search it", self.prompts["review"].lower())
                verifier_copy = folder / steps_review.VERIFIER_INPUTS_DIR / "verify-1" / steps_review.TICKET_TEXT_FILE
                self.assertTrue(verifier_copy.is_file())
                self.assertEqual(verifier_copy.read_text(encoding="utf-8"), body)
                self.assertNotIn("comment-marker-42", self.prompts["verify-F1"])
                self.assertNotIn("local-history-entry", self.prompts["verify-F1"])
                self.assertIn(str(verifier_copy), self.prompts["verify-F1"])
                self.assertIn("search it", self.prompts["verify-F1"].lower())
                if size == "standard":
                    self.assertNotIn("comment-marker-42", self.prompts["approach"])
                    self.assertNotIn(str(copied), self.prompts["approach"])

    def test_ticket_file_is_a_cli_option_for_standalone_reviews(self) -> None:
        self.assertIn("ticket_file", steps_review.FILE_OPTIONS)
        flags = [flag for flag, _opts in steps_review.OPTIONS]
        self.assertIn("--ticket-file", flags)

    def test_fix_review_packet_from_large_ticket_and_large_fix_stays_small(self) -> None:
        ticket_src = self.temp / "large-ticket.md"
        large_ticket = "# ABC-7\n\n" + "".join(f"Comment {i}: " + ("ticket-comment-detail " * 25) + "\n" for i in range(900))
        ticket_src.write_text(large_ticket, encoding="utf-8")
        fix_request = self.temp / "fix-round-1-request.md"
        large_fix = "# Review a fix (fix-round-1)\n\n" + ("Fixed handler path and added validation check.\n" * 400)
        fix_request.write_text(large_fix, encoding="utf-8")
        scope_src = self.temp / "large-scope.md"
        scope_src.write_text("## Goal\nKeep edits.\n\n## Requirements\n" + ("- R: preserve latest value.\n" * 300),
                             encoding="utf-8")
        large_record = {"available": True, "content": "2026-12-23 review: not ready (P1 x1)\n" * 800}
        with mock.patch.object(wctx, "ticket_record_context", return_value=large_record):
            folder = self.create("large-fix-review", size="small", ticket="ABC-7", for_develop=True,
                                 request_file=str(fix_request), scope_file=str(scope_src), ticket_file=str(ticket_src))
            self.drive(folder)

        # Even at a conservative 3 chars per token, each packet stays small next to what its job may read.
        self.assertLess(len(self.prompts["review"]) / 3, 112_500)
        self.assertLess(len(self.prompts["verify-F1"]) / 3, 77_500)
        self.assertNotIn("ticket-comment-detail", self.prompts["review"])
        self.assertNotIn("ticket-comment-detail", self.prompts["verify-F1"])
        self.assertNotIn("not ready (P1 x1)", self.prompts["review"])
        self.assertNotIn("not ready (P1 x1)", self.prompts["verify-F1"])
        review_ticket = folder / steps_review.TICKET_TEXT_FILE
        verify_ticket = folder / steps_review.VERIFIER_INPUTS_DIR / "verify-1" / steps_review.TICKET_TEXT_FILE
        self.assertTrue(review_ticket.is_file())
        self.assertTrue(verify_ticket.is_file())
        self.assertEqual(review_ticket.read_text(encoding="utf-8"), large_ticket)
        self.assertEqual(verify_ticket.read_text(encoding="utf-8"), large_ticket)
        self.assertIn(str(review_ticket), self.prompts["review"])
        self.assertIn(str(verify_ticket), self.prompts["verify-F1"])

    def test_reviewer_probes_are_copied_to_review_verifiers_only_and_survive_replacement(self) -> None:
        outside = self.temp / "secret.txt"
        outside.write_text("outside\n", encoding="utf-8")
        probes1 = self.temp / "job-probes-1"
        probes1.mkdir()
        (probes1 / "check.spec.ts").write_text("first probe\n", encoding="utf-8")
        (probes1 / "escape.txt").symlink_to(outside)
        probes2 = self.temp / "job-probes-2"
        probes2.mkdir()
        (probes2 / "check.spec.ts").write_text("second probe\n", encoding="utf-8")
        (probes2 / "extra.py").write_text("assert 1 == 1\n", encoding="utf-8")

        self.answers["review"] = {**done("review", None, "failed"), "probes_dir": str(probes1),
                                  "error": {"message": "You've hit your usage limit."}}
        self.answers["review-gemini"] = {**done("review-gemini", {"claims": [claim("Second save is lost")],
                                                                  "visible_change": False}),
                                         "probes_dir": str(probes2)}
        folder = self.create("with-probes")
        self.drive(folder)

        saved = folder / "probes"
        self.assertEqual((saved / "review" / "check.spec.ts").read_text(encoding="utf-8"), "first probe\n")
        self.assertEqual((saved / "review-gemini" / "check.spec.ts").read_text(encoding="utf-8"), "second probe\n")
        self.assertEqual((saved / "review-gemini" / "extra.py").read_text(encoding="utf-8"), "assert 1 == 1\n")
        self.assertFalse((saved / "review" / "escape.txt").exists())

        inputs = folder / steps_review.VERIFIER_INPUTS_DIR / "verify-1"
        self.assertEqual((inputs / "probes" / "review" / "check.spec.ts").read_text(encoding="utf-8"), "first probe\n")
        self.assertEqual((inputs / "probes" / "review-gemini" / "check.spec.ts").read_text(encoding="utf-8"), "second probe\n")
        self.assertIn("## Probes from the review", self.prompts["verify-F1"])
        self.assertIn("reviewer attempt `review-gemini`", self.prompts["verify-F1"])
        self.assertIn(str(inputs / "probes" / "review-gemini" / "check.spec.ts"), self.prompts["verify-F1"])
        self.assertNotIn(str(saved / "review-gemini" / "check.spec.ts"), self.prompts["verify-F1"])

        # Editing the verifier's copy leaves the reviewer's saved original untouched.
        (inputs / "probes" / "review-gemini" / "check.spec.ts").write_text("edited by verifier\n", encoding="utf-8")
        self.assertEqual((saved / "review-gemini" / "check.spec.ts").read_text(encoding="utf-8"), "second probe\n")

        # A verifier checking only an approach claim does not receive the reviewer's probes.
        self.prompts.clear()
        self.answers["review"] = {**done("review", {"claims": [], "visible_change": False}), "probes_dir": str(probes1)}
        self.answers["approach-compare"] = done("approach-compare", {"claims": [claim("Approach missed case")]})
        approach_only = self.create("approach-only-probes")
        self.drive(approach_only)
        approach_inputs = approach_only / steps_review.VERIFIER_INPUTS_DIR / "verify-1"
        self.assertFalse((approach_inputs / "probes").exists())
        self.assertNotIn("## Probes from the review", self.prompts["verify-F1"])

    def test_earlier_attempt_probes_cannot_starve_winning_attempt_and_restart_uses_new_folder(self) -> None:
        probes1 = self.temp / "heavy-probes-1"
        probes1.mkdir()
        for idx in range(50):
            (probes1 / f"fill-{idx:02d}.txt").write_text(f"filler {idx}\n", encoding="utf-8")
        probes2 = self.temp / "winner-probes-2"
        probes2.mkdir()
        (probes2 / "winner.py").write_bytes(b"w" * 50_000)

        self.answers["review"] = {**done("review", None, "failed"), "probes_dir": str(probes1),
                                  "error": {"message": "You've hit your usage limit."}}
        self.answers["review-gemini"] = {**done("review-gemini", {"claims": [claim("Bug")], "visible_change": False}),
                                         "probes_dir": str(probes2)}
        folder = self.create("no-starve", size="small")
        self.drive(folder)
        inputs = folder / steps_review.VERIFIER_INPUTS_DIR / "verify-1" / "probes"
        self.assertTrue((inputs / "review-gemini" / "winner.py").is_file())
        self.assertIn("reviewer attempt `review-gemini`", self.prompts["verify-F1"])
        self.assertIn("1 file was left out", self.prompts["verify-F1"])

        # Stopping and restarting a review puts the new attempt in its own folder (review-2) and names it.
        self.prompts.clear()
        self.answers.pop("review-gemini", None)
        probes_before = self.temp / "restart-probes-1"
        probes_before.mkdir()
        (probes_before / "check.py").write_text("stale\n", encoding="utf-8")
        probes_after = self.temp / "restart-probes-2"
        probes_after.mkdir()
        (probes_after / "check.py").write_text("fresh\n", encoding="utf-8")
        self.answers["review"] = {**done("review", None, "failed"), "probes_dir": str(probes_before)}
        restarted = self.create("restart-probes", size="small")
        self.assertEqual(self.drive(restarted)[0], scheme.EXIT_FAILED)
        self.answers["review"] = {**done("review", {"claims": [claim("Bug")], "visible_change": False}),
                                  "probes_dir": str(probes_after)}
        self.assertEqual(self.drive(restarted)[0], scheme.EXIT_DONE)
        self.assertEqual((restarted / "probes" / "review" / "check.py").read_text(encoding="utf-8"), "stale\n")
        self.assertEqual((restarted / "probes" / "review-2" / "check.py").read_text(encoding="utf-8"), "fresh\n")
        self.assertIn("reviewer attempt `review-2`", self.prompts["verify-F1"])

    def test_stale_scope_base_sha_never_reaches_jobs_real_base_is_given_and_approach_never_gets_head(self) -> None:
        stale_sha = "1111111111111111111111111111111111111111"
        scope = self.temp / "stale-scope.md"
        scope.write_text(
            f"Base-SHA: {stale_sha}\nOwning-modules: app.py\n\n## Goal\nKeep edits.\n",
            encoding="utf-8",
        )
        request = self.temp / "req-comments.md"
        request.write_text(
            "## Description\nKeep latest.\n\n## Comments\n- Owner: preserve order.\n",
            encoding="utf-8",
        )
        folder = self.create("stale-base", ticket="ABC-7", scope_file=str(scope), request_file=str(request))
        self.drive(folder)
        review_data = scheme.open_run(folder).data["review"]
        real_base, real_head = review_data["base"], review_data["head"]
        self.assertNotEqual(real_base, real_head)
        for name in ("review", "verify-F1", "approach-compare"):
            self.assertNotIn(stale_sha, self.prompts[name], name)
            self.assertIn(f"Base revision: {real_base}, head revision: {real_head}", self.prompts[name], name)
        # approach gets neither the stale Base-SHA nor the head revision, and keeps the branch line as on c910035.
        self.assertNotIn(stale_sha, self.prompts["approach"])
        self.assertNotIn(real_head, self.prompts["approach"])
        self.assertIn("The branch under review:", self.prompts["approach"])
        self.assertIn("preserve order.", self.prompts["approach"])
        # The raw scope file on disk keeps Base-SHA intact.
        self.assertEqual(wctx.parse_scope_header(scope.read_text(encoding="utf-8"))["base_sha"], stale_sha)

    def test_approach_keeps_pr_title_and_branch_when_ticket_is_given(self) -> None:
        folder = self.create("pr-approach", ticket="ABC-7")
        run = scheme.open_run(folder)
        change = {
            "pr": 42,
            "pr_info": {"title": "Fix concurrent save", "headRefName": "feat/abc-7", "baseRefName": "main",
                        "body": "PR body must stay out of approach"},
            "branch": None,
        }
        steps_review._write_request(run, "ABC-7", change)
        blind = (folder / steps_review.BLIND_REQUEST_FILE).read_text(encoding="utf-8")
        self.assertIn("## Pull request #42: Fix concurrent save", blind)
        self.assertIn("Branch feat/abc-7 into main.", blind)
        self.assertNotIn("PR body must stay out of approach", blind)

    def test_write_request_strips_bot_blocks_from_pr_body_and_keeps_other_text(self) -> None:
        folder = self.create("pr-bot-blocks", ticket="ABC-7")
        run = scheme.open_run(folder)
        body = (
            "## How to check\nRun DatasourceControllerTest.\n\n"
            "<!-- suggest-e2e-coverage:start -->\n<details><summary>Suggested E2E coverage</summary>\n"
            "- sql.spec.ts\n</details>\n<!-- suggest-e2e-coverage:end -->\n\n"
            "<!-- unmatched:start -->\nAuthor note after unmatched marker.\n"
        )
        change = {
            "pr": 7752,
            "pr_info": {"title": "Restrict steps", "headRefName": "feat/uib-6868", "baseRefName": "dev", "body": body},
            "branch": None,
        }
        steps_review._write_request(run, "ABC-7", change)
        ticket = (folder / "ticket.md").read_text(encoding="utf-8")
        self.assertIn("Run DatasourceControllerTest.", ticket)
        self.assertIn("Author note after unmatched marker.", ticket)
        self.assertIn("<!-- unmatched:start -->", ticket)
        self.assertNotIn("Suggested E2E coverage", ticket)
        self.assertNotIn("- sql.spec.ts", ticket)
        self.assertIn("suggest-e2e-coverage", ticket)
        self.assertIn("read it on the pull request", ticket)

    def test_missing_ticket_file_stops_the_start(self) -> None:
        missing = self.temp / "missing-ticket.md"
        folder = self.create("missing-ticket", size="small", ticket="ABC-7", ticket_file=str(missing))
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_FAILED)
        self.assertIn("missing-ticket.md", scheme.open_run(folder).data.get("error") or "")

    def test_probes_skip_dependency_dirs_cap_at_50_files_and_report_left_out(self) -> None:
        probes_deps = self.temp / "job-probes-deps"
        probes_deps.mkdir()
        (probes_deps / "repro.spec.ts").write_text("x" * 3000, encoding="utf-8")
        for skipped_dir in ("node_modules", ".venv", "venv", "__pycache__", ".git", "dist", "build"):
            sub = probes_deps / skipped_dir / "pkg"
            sub.mkdir(parents=True)
            for idx in range(15 if skipped_dir == "node_modules" else 2):
                (sub / f"f{idx}.js").write_text("y" * 350, encoding="utf-8")
        self.answers["review"] = {**done("review", {"claims": [claim("Bug")], "visible_change": False}),
                                  "probes_dir": str(probes_deps)}
        folder = self.create("probes-deps", size="small")
        self.drive(folder)
        prompt = self.prompts["verify-F1"]
        staged_dir = folder / steps_review.VERIFIER_INPUTS_DIR / "verify-1" / "probes" / "review"
        self.assertIn("repro.spec.ts", prompt)
        self.assertNotIn("f0.js", prompt)
        self.assertIn("Folders skipped by name:", prompt)
        for skipped_dir in ("node_modules", ".venv", "venv", "__pycache__", ".git", "dist", "build"):
            self.assertFalse((staged_dir / skipped_dir).exists())
            self.assertIn(f"`{skipped_dir}`", prompt)

        self.prompts.clear()
        probes_many = self.temp / "job-probes-many"
        probes_many.mkdir()
        for idx in range(60):
            (probes_many / f"probe-{idx:02d}.py").write_text(f"print({idx})\n", encoding="utf-8")
        self.answers["review"] = {**done("review", {"claims": [claim("Bug")], "visible_change": False}),
                                  "probes_dir": str(probes_many)}
        folder_many = self.create("probes-many", size="small")
        self.drive(folder_many)
        copied_files = [p for p in (folder_many / steps_review.VERIFIER_INPUTS_DIR / "verify-1" / "probes").rglob("*")
                        if p.is_file()]
        self.assertEqual(len(copied_files), 50)
        self.assertIn("10", self.prompts["verify-F1"])
        self.assertRegex(self.prompts["verify-F1"], r"10 files? (?:were )?left out")

    def test_kept_replaced_claims_name_all_contributing_attempts_and_share_probe_limits(self) -> None:
        probes1 = self.temp / "kept-probes-1"
        probes1.mkdir()
        for idx in range(30):
            (probes1 / f"first-{idx:02d}.py").write_text(f"a = {idx}\n", encoding="utf-8")
        probes2 = self.temp / "kept-probes-2"
        probes2.mkdir()
        for idx in range(50):
            (probes2 / f"second-{idx:02d}.py").write_text(f"b = {idx}\n", encoding="utf-8")

        self.kept["review"] = [claim("Saved before limit")]
        self.answers["review"] = {**done("review", None, "failed"), "probes_dir": str(probes1),
                                  "error": {"message": "You've hit your usage limit."}}
        self.answers["review-gemini"] = {**done("review-gemini", {"claims": [claim("Second attempt bug")],
                                                                  "visible_change": False}),
                                         "probes_dir": str(probes2)}
        folder = self.create("kept-origin", size="small")
        self.drive(folder)

        inputs = folder / steps_review.VERIFIER_INPUTS_DIR / "verify-1" / "probes"
        self.assertEqual(len(list((inputs / "review").glob("*.py"))), 25)
        self.assertEqual(len(list((inputs / "review-gemini").glob("*.py"))), 25)
        prompt = self.prompts["verify-F1"]
        self.assertNotIn("The claims come from reviewer attempt `review-gemini`", prompt)
        self.assertIn("The claims may come from any of these reviewer attempts: `review`, `review-gemini`.", prompt)
        self.assertIn("### `review`", prompt)
        self.assertIn("### `review-gemini`", prompt)
        self.assertIn("30 files were left out", prompt)

        # When only the replaced attempt produced claims, attribute them to it rather than the empty final attempt.
        self.prompts.clear()
        self.answers["review-gemini"] = {**done("review-gemini", {"claims": [], "visible_change": False}),
                                         "probes_dir": str(probes2)}
        only_first = self.create("kept-origin-only-first", size="small")
        self.drive(only_first)
        only_prompt = self.prompts["verify-F1"]
        self.assertIn("The claims come from reviewer attempt `review`", only_prompt)
        self.assertNotIn("The claims come from reviewer attempt `review-gemini`", only_prompt)

    def test_restarted_review_clears_stale_left_out_count_and_reports_skipped_only_folder(self) -> None:
        huge = self.temp / "huge-only-probes"
        huge.mkdir()
        (huge / "big.bin").write_bytes(b"x" * (verification.PROBES_MAX_BYTES + 1))
        small = self.temp / "small-restart-probes"
        small.mkdir()
        (small / "ok.py").write_text("ok = True\n", encoding="utf-8")

        self.answers["review"] = {**done("review", None, "failed"), "probes_dir": str(huge)}
        restarted = self.create("restart-stale-count", size="small")
        self.assertEqual(self.drive(restarted)[0], scheme.EXIT_FAILED)
        self.answers["review"] = {**done("review", {"claims": [claim("Bug")], "visible_change": False}),
                                  "probes_dir": str(small)}
        self.assertEqual(self.drive(restarted)[0], scheme.EXIT_DONE)
        prompt = self.prompts["verify-F1"]
        self.assertIn("ok.py", prompt)
        self.assertNotIn("left out", prompt)

        self.prompts.clear()
        build_only = self.temp / "build-only-probes"
        (build_only / "build").mkdir(parents=True)
        (build_only / "build" / "repro.py").write_text("assert False\n", encoding="utf-8")
        self.answers["review"] = {**done("review", {"claims": [claim("Bug")], "visible_change": False}),
                                  "probes_dir": str(build_only)}
        folder_build = self.create("build-only", size="small")
        self.drive(folder_build)
        build_prompt = self.prompts["verify-F1"]
        self.assertIn("## Probes from the review", build_prompt)
        self.assertIn("Folder skipped by name: `build`.", build_prompt)

    def test_probe_copy_error_warns_without_losing_claims_or_failing_review(self) -> None:
        probes1 = self.temp / "collide-probes-1"
        probes1.mkdir()
        (probes1 / "check").write_text("file from failed attempt\n", encoding="utf-8")
        probes2 = self.temp / "collide-probes-2"
        (probes2 / "check").mkdir(parents=True)
        (probes2 / "check" / "repro.py").write_text("assert False\n", encoding="utf-8")
        self.answers["review"] = {**done("review", None, "failed"), "probes_dir": str(probes1),
                                  "error": {"message": "You've hit your usage limit."}}
        self.answers["review-gemini"] = {**done("review-gemini", {"claims": [claim("Second save is lost")],
                                                                  "visible_change": False}),
                                         "probes_dir": str(probes2)}
        folder = self.create("probe-collision")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertTrue((folder / steps_review.CLAIM_FILES[0][1]).is_file())
        self.assertEqual((folder / "probes" / "review" / "check").read_text(encoding="utf-8"),
                         "file from failed attempt\n")
        self.assertEqual((folder / "probes" / "review-gemini" / "check" / "repro.py").read_text(encoding="utf-8"),
                         "assert False\n")

        probes_err = self.temp / "err-probes"
        probes_err.mkdir()
        (probes_err / "repro.py").write_text("assert False\n", encoding="utf-8")
        self.answers["review"] = {**done("review", {"claims": [claim("Still saved")], "visible_change": False}),
                                  "probes_dir": str(probes_err)}
        folder_err = self.create("probe-oserror")
        real_copyfile = steps_review.shutil.copyfile

        def fail_probe_copy(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
            if Path(src).name == "repro.py":
                raise OSError("No space left on device")
            return real_copyfile(src, dst, *args, **kwargs)

        with mock.patch("verification.shutil.copyfile", side_effect=fail_probe_copy):
            code_err, _ = self.drive(folder_err)
        self.assertEqual(code_err, scheme.EXIT_DONE)
        self.assertTrue((folder_err / steps_review.CLAIM_FILES[0][1]).is_file())
        warnings = scheme.open_run(folder_err).data.get("warnings") or []
        self.assertTrue(any("No space left on device" in w for w in warnings), warnings)

    def test_base_revision_note_does_not_contradict_before_merge_or_fix_review(self) -> None:
        folder = self.create("base-note-before-merge", size="small", before_merge="deadbeef1234")
        self.drive(folder)
        review_data = scheme.open_run(folder).data["review"]
        for name in ("review", "verify-F1"):
            prompt = self.prompts[name]
            self.assertIn(f"Base revision: {review_data['base']}, head revision: {review_data['head']}", prompt)
            self.assertIn("This is the base of the change; a base commit named in the Scope is outdated.", prompt)
            self.assertNotIn("Use this base for every", prompt)
            self.assertIn("git show deadbeef1234:<path>", prompt)

    def test_the_same_diff_is_not_reviewed_twice(self) -> None:
        first = self.create("a")
        self.drive(first)
        blocks = (first / steps_review.BLOCKS_FILE).read_text()
        (first / scheme.REPORT_FILE).write_text(placed(blocks), encoding="utf-8")
        self.drive(first)
        self.prompts.clear()
        second = self.create("b")
        code, _ = self.drive(second)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(self.prompts, {})
        run = scheme.open_run(second)
        self.assertEqual(run.data["status"], "completed")
        self.assertIn("reviewed already", (second / scheme.REPORT_FILE).read_text())
        # The project's watcher removes old run folders: what reviewed stays with the report, through a second reuse too.
        shutil.rmtree(first)
        third = self.create("c")
        self.drive(third)
        self.assertEqual(steps_review.reviewed([(third, "report.md")])[0][0],
                         "- Claude, T3 high (claude-opus-5-6): report.md")


def frames(video: Path, out_dir: Path) -> tuple[list[tuple[Path, float]], str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    cut = [(out_dir / f"frame-{seconds:05.1f}s.png", seconds) for seconds in (1.0, 4.5, 12.0)]
    for path, _ in cut:
        path.write_bytes(b"png")
    return cut, ""


class ModeTest(ReviewRunCase):
    def test_a_review_started_without_a_size_takes_the_one_the_task_asks_for(self) -> None:
        self.answers["mode"] = done("mode", {"size": "small", "reason": "A style fix of one screen."})
        folder = self.create(size_open=True)
        self.drive(folder)
        run = scheme.open_run(folder)
        self.assertEqual(run.size, "small")
        self.assertEqual((self.jobs["mode"].model, self.jobs["mode"].role), ("claude-haiku-5-5", "reader"))
        self.assertIn("never by how many lines it has", self.prompts["mode"])
        self.assertIn(str(folder / "diff.patch"), self.prompts["mode"])
        self.assertNotIn("tests.md", self.prompts["mode"])
        self.assertIn("- Size: small;", (folder / "launch.md").read_text())
        # A small review has no independent approach.
        self.assertEqual(sorted(self.prompts), ["mode", "review", "verify-F1", "verify-F2"])
        self.assertEqual(run.data["marks"], ["The run chose the size `small` itself: A style fix of one screen. "
                                             "Start the review with `--size` to set it."])

    def test_a_deeper_size_is_taken_too_and_no_answer_leaves_the_review_as_it_began(self) -> None:
        self.answers["mode"] = done("mode", {"size": "hard", "reason": "It changes who may read a project."})
        folder = self.create(size_open=True)
        self.drive(folder)
        self.assertEqual((scheme.open_run(folder).size, self.jobs["review"].effort), ("hard", "high"))
        self.answers["mode"] = done("mode", {"size": "deep", "reason": "?"})
        other = self.create("b", size_open=True)
        self.drive(other)
        run = scheme.open_run(other)
        self.assertEqual((run.size, run.data["marks"]), ("standard", []))
        self.assertTrue(any("nobody chose the size of the review" in line for line in run.data["warnings"]))

    def test_a_named_size_and_the_two_reviews_of_a_pair_are_not_judged(self) -> None:
        self.drive(self.create())
        self.drive(self.create("develop", for_develop=True, size_open=True))
        self.assertNotIn("mode", self.prompts)
        # The same diff with a named size is another review than the one whose size the run chose, and the other way round.
        self.answers["mode"] = done("mode", {"size": "small", "reason": "A style fix."})
        chosen = self.create("chosen", size_open=True)
        self.drive(chosen)
        self.assertNotIn("reused", scheme.open_run(chosen).data)
        self.assertNotEqual(scheme.open_run(chosen).data["review"]["key"],
                            scheme.open_run(self.temp / "runs" / "a").data["review"]["key"])
        with self.assertRaisesRegex(scheme.SchemeError, "T1 is for a reader"):
            scheme._check_sizes(Path("x"), scheme.Step("review", "agent", {"agent": "reviewer", "sizes": {
                "small": {"tier": "T1", "effort": "low"}}}), ("small",))
        for given, cross, role, expected in ((None, False, None, (True, "standard")), ("hard", False, None, (False, "hard")),
                                             (None, True, None, (False, "standard")), (None, False, "primary", (False, "standard"))):
            args = argparse.Namespace(size=given, cross=cross, pair_role=role, target="UIB-1", pr=None, workspace=str(self.repo))
            with mock.patch.object(steps_review, "run_pair", return_value=(0, self.temp / "none")), \
                    mock.patch.object(steps_review, "_absolute"), mock.patch.object(steps_review, "_check_pr_option"):
                steps_review.launch(args)
            self.assertEqual((args.size_open, args.size), expected)


def recorded_cases(file: str) -> list[dict[str, str]]:
    return [{"surface": "form", "outcome": "success", "case": "a value is saved", "file": file},
            {"surface": "form", "outcome": "failure", "case": "a wrong value is refused", "reason": "it takes any value"}]


class EvidenceTest(ReviewRunCase):
    def setUp(self) -> None:
        super().setUp()
        self.answers["review"]["output"]["visible_change"] = True
        self.answers["watch"] = done("watch", {"claims": [{**claim("The second value is not shown", severity="P2"),
                                                           "where": "", "media": "evidence/save.webm @ 00:04"}]})
        self.answers["verify-F3"] = self.answers["verify-F1"]
        patcher = mock.patch.object(common, "video_frames", side_effect=frames)
        patcher.start()
        self.addCleanup(patcher.stop)

    def status(self, folder: Path, name: str) -> str:
        run = scheme.open_run(folder)
        index, step = next((index, step) for index, step in enumerate(run.scheme.steps) if step.name == name)
        return scheme.record_of(run, index, step).get("status", "")

    def record(self, folder: Path, video: str = "evidence/save.webm") -> None:
        (folder / "evidence").mkdir(exist_ok=True)
        for name in ("save.webm", "after.png"):
            (folder / "evidence" / name).write_bytes(b"media")
        (folder / evidence.EVIDENCE_FILE).write_text(yaml.safe_dump({"status": "done", "scenarios": [{
            "name": "Save twice", "ran_on": "preview", "expected": ["the second value shows"], "video": video,
            "screenshots": ["evidence/after.png"], "assertions": [{"check": "the value is the second", "result": "failed"}],
        }], "cases": recorded_cases("evidence/after.png")}), encoding="utf-8")

    def test_the_change_is_recorded_only_for_a_visible_change_of_a_review_for_the_developer(self) -> None:
        folder = self.create()
        _code, printed = self.drive(folder)
        self.assertIn("## Step evidence", printed)
        self.assertNotIn("verify-F1", self.prompts)
        for name, options in (("develop", {"for_develop": True}), ("secondary", {"pair_role": "secondary"})):
            other = self.create(name, **options)
            _code, printed = self.drive(other)
            self.assertEqual(self.status(other, "evidence"), "skipped")
            self.assertNotIn("## Step evidence", printed)
        self.answers["review"]["output"]["visible_change"] = False
        hidden = self.create("hidden")
        _code, printed = self.drive(hidden)
        self.assertEqual(self.status(hidden, "evidence"), "skipped")
        self.assertIn("# Write the review report", printed)

    def test_a_skipped_recording_does_not_stop_the_run_and_keeps_the_stand_for_the_verifiers(self) -> None:
        folder = self.create()
        self.drive(folder)
        (folder / evidence.EVIDENCE_FILE).write_text("status: skipped\nreason: stand failed: port in use\n",
                                                         encoding="utf-8")
        _code, printed = self.drive(folder)
        self.assertIn("not valid YAML", printed)
        (folder / evidence.EVIDENCE_FILE).write_text("status: skipped\n", encoding="utf-8")
        _code, printed = self.drive(folder)
        self.assertIn("a skipped recording needs its reason", printed)
        common.release_stands.reset_mock()
        (folder / evidence.EVIDENCE_FILE).write_text("status: skipped\nreason: no stand is free\n", encoding="utf-8")
        _code, printed = self.drive(folder)
        common.release_stands.assert_not_called()
        self.assertIn("# Write the review report", printed)
        self.assertEqual(self.status(folder, "watch"), "skipped")
        self.assertNotIn("watch", self.prompts)
        self.assertIn(str(folder / evidence.EVIDENCE_FILE), printed)
        self.assertTrue(any("blocker for Ready" in m for m in scheme.open_run(folder).data["marks"]))
        (folder / scheme.REPORT_FILE).write_text(placed((folder / steps_review.BLOCKS_FILE).read_text(), "ready: ok"))
        self.assertIn("blocker for Ready", self.drive(folder)[1])
        (folder / scheme.REPORT_FILE).write_text(placed((folder / steps_review.BLOCKS_FILE).read_text()))
        self.drive(folder)
        common.release_stands.assert_any_call([str(folder / steps_review.CHECKOUT_DIR)])

    def test_the_recording_is_watched_its_claims_checked_on_its_frames_and_a_reused_review_carries_it(self) -> None:
        folder = self.create()
        self.drive(folder)
        self.record(folder, "checkout/save.webm")
        (folder / "checkout" / "save.webm").write_bytes(b"media")
        _code, printed = self.drive(folder)
        self.assertIn("outside checkout/", printed)
        self.record(folder, str(folder / "evidence" / "save.webm"))
        _code, printed = self.drive(folder)
        self.assertIn("is not a file at a path relative to the run folder", printed)
        self.record(folder)
        self.drive(folder)
        self.assertIn("(00:04.5)", self.prompts["watch"])
        self.assertIn(str(folder / evidence.EVIDENCE_FILE), self.prompts["watch"])
        self.assertIn("claims-review.yaml", self.prompts["watch"])
        self.assertEqual(self.read_dirs["watch"], [str(folder)])
        inputs = folder / steps_review.VERIFIER_INPUTS_DIR / "verify-1"
        self.assertEqual(sorted(path.name for path in (inputs / "frames").iterdir()),
                         ["evidence-save-frame-001.0s.png", "evidence-save-frame-004.5s.png"])
        self.assertTrue((inputs / "evidence" / "after.png").is_file())
        self.assertTrue((inputs / evidence.EVIDENCE_FILE).is_file())
        self.assertIn("Seen in the recording: evidence/save.webm @ 00:04", self.prompts["verify-F3"])
        self.assertIn(f"- {inputs / 'frames' / 'evidence-save-frame-004.5s.png'}", self.prompts["verify-F3"])
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("seen in the recording at evidence/save.webm @ 00:04", blocks)
        video = folder / "evidence" / "save.webm"
        (folder / scheme.REPORT_FILE).write_text(
            placed(blocks).replace("---\n\n### Verdict", f"### Visual evidence\n\n{video}\n\n---\n\n### Verdict"),
            encoding="utf-8")
        self.drive(folder)
        self.prompts.clear()
        second = self.create("b")
        self.drive(second)
        self.assertEqual(self.prompts, {})
        self.assertTrue((second / "evidence" / "save.webm").is_file())
        self.assertTrue((second / evidence.EVIDENCE_FILE).is_file())
        self.assertIn(str(second / "evidence" / "save.webm"), (second / scheme.REPORT_FILE).read_text())

    def test_a_claim_the_recording_repeats_is_checked_with_the_claim_it_repeats(self) -> None:
        seen = {**claim("The second value is not shown", severity="P2"), "where": ""}
        self.answers["watch"]["output"]["claims"] += [
            {**seen, "title": "The first value stays on the screen", "media": "evidence/save.webm @ 00:01", "same_as": "R1"},
            # A failure on the screen is not a cut: such a claim is one of its own.
            {**seen, "title": "The fallback shows", "media": "evidence/save.webm @ 00:01", "same_as": "R2"}]
        self.answers["verify-F5"] = self.answers["verify-F1"]
        folder = self.create()
        self.drive(folder)
        self.record(folder)
        self.drive(folder)
        self.assertEqual(sorted(claim_id for ids in self.asked for claim_id in ids), ["F1", "F2", "F3", "F5"])
        packet = self.prompts["verify-F1"].partition("## Claim F1")[2].partition("## Claim")[0]
        self.assertIn("The recording shows the same failure, evidence/save.webm @ 00:01", packet)
        self.assertNotIn("## Claim F4", self.prompts["verify-F1"])
        inputs = self.read_dirs["verify-F1"][0]
        self.assertIn(f"- {Path(inputs) / 'frames' / 'evidence-save-frame-001.0s.png'}", self.prompts["verify-F1"])
        claims = {item["id"]: item for item in findings.load(folder / steps_review.FINDINGS_FILE)["claims"]}
        self.assertEqual((claims["F4"]["same_as"], claims["F4"]["result"]), ("F1", claims["F1"]["result"]))
        self.assertIn("(F5)", claims["F5"]["result"]["evidence"])
        self.assertNotIn("same_as", claims["F5"])
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("the watch as [F4] P2 `The first value stays on the screen`; found by review and watch", blocks)
        # The card says once how it was confirmed: the repeat has no confirmation of its own.
        self.assertEqual(blocks.count("a test failed on the head (`pytest app_test.py`)"), 1)

    def gap(self) -> dict[str, Any]:
        return {**claim("Password reset is not recorded", severity="P2"), "where": "", "about": "recording"}

    def test_a_recording_that_lacks_a_case_is_made_once_more_and_what_is_still_missing_bars_ready(self) -> None:
        self.answers["review"] = done("review", {"claims": [], "visible_change": True})
        self.answers["watch"] = done("watch", {"claims": [self.gap()]})
        folder = self.create()
        self.drive(folder)
        self.record(folder)
        _code, printed = self.drive(folder)
        self.assertIn(str(folder / evidence.MISSING_FILE), printed)
        self.assertIn("Password reset is not recorded", (folder / evidence.MISSING_FILE).read_text())
        self.record(folder)
        walked = yaml.safe_load((folder / evidence.EVIDENCE_FILE).read_text())
        (folder / evidence.EVIDENCE_FILE).write_text(
            yaml.safe_dump({**walked, "scenarios": [{**walked["scenarios"][0], "name": "Save once"}]}), encoding="utf-8")
        _code, printed = self.drive(folder)
        self.assertIn("the last walk also had Save twice: walk every scenario", printed)
        self.record(folder)
        _code, printed = self.drive(folder)
        self.assertIn("# Write the review report", printed)
        self.assertEqual(self.asked, [["F1"], ["F1"]])
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("[F1]", blocks.partition("### For Not checked")[2].partition("###")[0])
        (folder / scheme.REPORT_FILE).write_text(placed(blocks, "ready: ok"), encoding="utf-8")
        self.assertIn("while the recording lacks a case", self.drive(folder)[1])

    def test_a_repeat_that_cannot_be_recorded_keeps_the_gap_and_a_repeat_keeps_the_defects_seen(self) -> None:
        seen = {**claim("The save button does nothing"), "about": "change"}
        self.answers["review"] = done("review", {"claims": [], "visible_change": True})
        self.answers["watch"] = done("watch", {"claims": [self.gap(), seen]})
        self.answers["verify-F2"] = self.answers["verify-F1"]
        folder = self.create()
        self.drive(folder)
        self.record(folder)
        self.drive(folder)
        (folder / evidence.EVIDENCE_FILE).write_text("status: skipped\nreason: preview went down\n", encoding="utf-8")
        _code, printed = self.drive(folder)
        self.assertIn("# Write the review report", printed)
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("[F1]", blocks.partition("### For Not checked")[2].partition("###")[0])
        # The report and a reused review have the recording that was made.
        self.assertEqual(evidence.recording(folder)["status"], "done")
        self.assertIn("The recording could not be made again: preview went down", scheme.open_run(folder).data["marks"])

        # The second watcher claims nothing new about the change, once more the same defect, or nothing at all.
        for number, again in enumerate(([seen], []), 1):
            self.answers["watch"] = done("watch", {"claims": [self.gap(), seen]})
            folder = self.create(f"again-{number}")
            self.drive(folder)
            self.record(folder)
            self.drive(folder)
            self.answers["watch"] = done("watch", {"claims": again})
            self.record(folder)
            self.drive(folder)
            claims = findings.load(folder / steps_review.FINDINGS_FILE)["claims"]
            self.assertEqual([(item["title"], item["result"]["verdict"]) for item in claims],
                             [("The save button does nothing", "confirmed")])

    def test_a_defect_the_first_recording_could_not_prove_is_checked_again_when_the_second_shows_it(self) -> None:
        seen = {**claim("The save button does nothing"), "about": "change"}
        self.answers["review"] = done("review", {"claims": [], "visible_change": True})
        self.answers["watch"] = done("watch", {"claims": [self.gap(), seen]})
        folder = self.create()
        self.drive(folder)
        self.record(folder)
        self.drive(folder)
        self.answers["watch"] = done("watch", {"claims": [seen]})
        self.record(folder)
        self.drive(folder)
        claims = findings.load(folder / steps_review.FINDINGS_FILE)["claims"]
        self.assertEqual([(item["title"], item["result"]["verdict"]) for item in claims],
                         [("The save button does nothing", "confirmed")])

    def test_a_review_claim_that_did_not_hold_up_is_checked_again_when_the_second_recording_shows_it(self) -> None:
        self.answers["review"] = done("review", {"claims": [claim("Second save is lost")], "visible_change": True})
        self.answers["watch"] = done("watch", {"claims": [self.gap()]})
        checked = self.answers["verify-F1"]
        self.answers["verify-F1"] = done("verify-F1", {"verdict": "did_not_hold_up", "evidence": "the tests pass",
                                                       "on_base": False, "check": "pytest"})
        self.answers["verify-F2"] = checked
        folder = self.create()
        self.drive(folder)
        self.record(folder)
        self.drive(folder)
        seen = {**claim("The second value is not shown"), "where": "", "about": "change", "same_as": "R1"}
        self.answers["watch"] = done("watch", {"claims": [seen]})
        self.answers["verify-F1"] = checked
        self.record(folder)
        self.drive(folder)

        self.assertIn("The recording shows the same failure", self.prompts["verify-F1"])
        claims = findings.load(folder / steps_review.FINDINGS_FILE)["claims"]
        self.assertEqual([item["result"]["verdict"] for item in claims], ["confirmed", "confirmed"])

    def test_a_run_with_a_recording_judges_it_alone(self) -> None:
        source = self.temp / "final-1"
        source.mkdir()
        self.record(source)
        folder = self.create("nested", for_develop=True, recording=str(source))
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE, printed)
        self.assertEqual({name: self.status(folder, name) for name in ("tests", "review", "approach", "watch", "verify-findings")},
                         {"tests": "skipped", "review": "skipped", "approach": "skipped", "watch": "done", "verify-findings": "done"})
        self.assertNotIn("review", self.prompts)
        self.assertEqual([item["title"] for item in yaml.safe_load((folder / steps_review.FINDINGS_FILE).read_text())["claims"]],
                         ["The second value is not shown"])

    def test_a_recording_nobody_watched_is_not_taken_for_judged(self) -> None:
        source = self.temp / "final-1"
        source.mkdir()
        self.record(source)
        self.answers["watch"] = done("watch", None, status="failed")
        folder = self.create("nested", for_develop=True, recording=str(source))
        self.drive(folder)
        self.assertIn("failed", scheme.open_run(folder).data["unwatched"])
        source = source.rename(self.temp / "final-2")
        (source / "evidence" / "after.png").unlink()
        walked = yaml.safe_load((source / evidence.EVIDENCE_FILE).read_text())
        walked["scenarios"][0]["screenshots"] = []
        (source / evidence.EVIDENCE_FILE).write_text(yaml.safe_dump(walked), encoding="utf-8")
        folder = self.create("uncut", for_develop=True, recording=str(source))
        with mock.patch.object(common, "video_frames", return_value=([], "ffmpeg is missing")):
            self.drive(folder)
        self.assertIn("no frames", scheme.open_run(folder).data["unwatched"])

    def test_the_chat_that_records_reads_the_scenarios_the_review_named(self) -> None:
        self.answers["review"]["warnings"] = ["Scenario: save while the mail server refuses"]
        folder = self.create()
        _code, printed = self.drive(folder)
        self.assertIn("## Step evidence", printed)
        self.assertIn(f"- {folder / scheme.RUN_FILE}", printed)
        self.assertIn("Scenario: save while the mail server refuses", (folder / scheme.RUN_FILE).read_text())

    def test_a_scenario_the_review_named_is_walked_though_nothing_is_visible(self) -> None:
        self.answers["review"]["output"]["visible_change"] = False
        self.answers["review"]["warnings"] = ["Scenario: save while the mail server refuses"]
        folder = self.create()
        self.assertIn("## Step evidence", self.drive(folder)[1])
        (folder / evidence.EVIDENCE_FILE).write_text("status: not_needed\nreason: a test of the change shows it\n", encoding="utf-8")
        self.assertIn("# Write the review report", self.drive(folder)[1])
        self.assertFalse(any("blocker for Ready" in mark for mark in scheme.open_run(folder).data["marks"]))
        for name, options in (("develop", {"for_develop": True}), ("secondary", {"pair_role": "secondary"})):
            other = self.create(name, **options)
            self.drive(other)
            self.assertEqual(self.status(other, "evidence"), "skipped")
        self.answers["review"]["output"]["visible_change"] = True
        visible = self.create("visible", size="small")
        self.drive(visible)
        (visible / evidence.EVIDENCE_FILE).write_text("status: not_needed\nreason: no\n", encoding="utf-8")
        self.assertIn("status must be done or skipped", self.drive(visible)[1])

    def test_what_the_recording_lacks_is_checked_on_all_its_frames_and_keeps_the_report_from_ready(self) -> None:
        gap = {**claim("The refused value is not shown", severity="P2"), "where": "", "about": "recording", "same_as": "R1"}
        self.answers["watch"] = done("watch", {"claims": [gap]})
        source = self.temp / "final-1"
        source.mkdir()
        self.record(source)
        folder = self.create("nested", for_develop=True, recording=str(source))
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        self.assertIn("about the recording, not the code", self.prompts["verify-F1"])
        self.assertEqual(len(list((folder / steps_review.VERIFIER_INPUTS_DIR / "verify-1" / "frames").iterdir())),
                         len(frames(source / "evidence" / "save.webm", source / "cut")[0]))
        report = (folder / scheme.REPORT_FILE).read_text()
        self.assertIn("- [F1] P2 The refused value is not shown", report.partition("### For Not checked")[2].partition("###")[0])
        self.assertIn("### Findings\n\nnone", report)
        self.assertTrue(report.rstrip().endswith("cannot tell"), report)

    def test_a_recording_lists_the_successful_and_failing_cases_of_each_surface(self) -> None:
        folder = self.create()
        self.drive(folder)
        success, failure = recorded_cases("evidence/after.png")
        for cases, refused in (
                (None, "done needs its cases"),
                ([success], "the surface `form` has no failure case"),
                ([success, {**failure, "reason": ""}], "`form: a wrong value is refused` needs the file that shows it"),
                ([failure, {**success, "file": "evidence/other.png"}], "is not a video or a screenshot of a scenario")):
            self.record(folder)
            walked = yaml.safe_load((folder / evidence.EVIDENCE_FILE).read_text())
            walked["cases"] = cases
            (folder / evidence.EVIDENCE_FILE).write_text(yaml.safe_dump(walked), encoding="utf-8")
            self.assertIn(refused, self.drive(folder)[1])
        self.record(folder)
        self.drive(folder)
        self.assertIn("watch", self.prompts)

    def test_a_scenario_on_a_local_stand_says_why(self) -> None:
        folder = self.create()
        self.drive(folder)
        for given, refused in ({"ran_on": "here"}, "ran_on must be one of"), ({"ran_on": "local"}, "`why` says what"):
            self.record(folder)
            walked = yaml.safe_load((folder / evidence.EVIDENCE_FILE).read_text())
            walked["scenarios"][0].update(given)
            (folder / evidence.EVIDENCE_FILE).write_text(yaml.safe_dump(walked), encoding="utf-8")
            self.assertIn(refused, self.drive(folder)[1])

    def test_a_failed_watch_job_leaves_the_review_going(self) -> None:
        self.answers["watch"] = done("watch", None, status="failed")
        folder = self.create()
        self.drive(folder)
        (folder / evidence.EVIDENCE_FILE).write_text(yaml.safe_dump({"status": "done", "scenarios": [{
            "name": "Save", "ran_on": "preview", "expected": ["saved"], "screenshots": [],
            "assertions": [{"check": "saved", "result": "passed"}]}]}), encoding="utf-8")
        _code, printed = self.drive(folder)
        self.assertIn("done needs a video or a screenshot", printed)
        self.record(folder)
        _code, printed = self.drive(folder)
        self.assertIn("watch", self.prompts)
        self.assertIn("# Write the review report", printed)
        self.assertNotIn("verify-F3", self.prompts)

    def test_stopped_watch_job_uses_not_read_for_whole_and_partial_reviews(self) -> None:
        self.answers["review"] = done("review", {"claims": [], "not_read": [], "visible_change": True})
        self.answers["watch"] = {**done("watch", {"claims": [], "not_read": []}),
                                 "job": "watch", "stopped_at_limit": True, "stopped_how": "wrapup",
                                 "warnings": ["low frame rate"]}
        folder = self.create("watch-whole", size="small", ticket="ABC-1")
        self.drive(folder)
        self.record(folder)
        _, printed = self.drive(folder)
        run = scheme.open_run(folder)
        self.assertFalse(run.data.get("partial_review"))
        self.assertNotIn("> Partial review", printed)
        self.assertIn("watch: low frame rate", run.data["warnings"])
        self.assertIn("the watch step was cut off at its context limit; it reported nothing left unread.",
                      run.data["warnings"])
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("Verdict from the verified claims: ready", blocks)
        (folder / scheme.REPORT_FILE).write_text(placed(blocks, "ready: recordings match"), encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)

        self.answers["watch"] = {**done("watch", {"claims": [], "not_read": ["second scenario"]}),
                                 "job": "watch", "stopped_at_limit": True, "stopped_how": "steered",
                                 "warnings": ["low frame rate"]}
        folder2 = self.create("watch-partial", size="small", ticket="ABC-2")
        self.drive(folder2)
        self.record(folder2)
        _, printed2 = self.drive(folder2)
        self.assertIn("> Partial review: the watch step stopped at its context limit; not read: second scenario.",
                      printed2)
        run2 = scheme.open_run(folder2)
        self.assertTrue(run2.data.get("partial_review"))
        self.assertIn("watch: low frame rate", run2.data["warnings"])
        blocks2 = (folder2 / steps_review.BLOCKS_FILE).read_text()
        self.assertIn("Verdict from the verified claims: cannot tell", blocks2)

        self.answers["watch"] = {**done("watch", {"claims": []}),
                                 "job": "watch", "stopped_at_limit": True,
                                 "warnings": ["low frame rate"]}
        folder3 = self.create("watch-no-field", size="small", ticket="ABC-3")
        self.drive(folder3)
        self.record(folder3)
        _, printed3 = self.drive(folder3)
        self.assertIn("> Partial review: the watch step stopped at its context limit; not read: low frame rate.",
                      printed3)
        self.assertTrue(scheme.open_run(folder3).data.get("partial_review"))

    def test_frames_of_videos_of_one_name_stay_apart_and_a_screenshot_claim_gets_no_frames(self) -> None:
        run = scheme.open_run(self.create())
        listed = {}
        for scenario in ("one", "two"):
            frame = run.dir / evidence.WATCH_FRAMES_DIR / scenario / "frame-004.0s.png"
            frame.parent.mkdir(parents=True)
            frame.write_bytes(scenario.encode())
            listed[f"evidence/{scenario}/video.webm"] = [{"path": str(frame), "seconds": 4.0}]
        (run.dir / evidence.WATCH_FRAMES_FILE).write_text(yaml.safe_dump(listed), encoding="utf-8")
        inputs = run.dir / "inputs"
        evidence.watch_inputs(run, {"media": "evidence/two/video.webm @ 00:09"}, inputs)
        self.assertEqual([(path.name, path.read_bytes()) for path in (inputs / "frames").iterdir()],
                         [("evidence-two-video-frame-004.0s.png", b"two")])
        evidence.watch_inputs(run, {"media": "evidence/after.png"}, run.dir / "shot")
        self.assertFalse((run.dir / "shot" / "frames").exists())

    def test_the_review_key_differs_only_for_the_second_run_of_a_pair(self) -> None:
        keys = [steps_review._key(scheme.open_run(self.create(str(role), pair_role=role)), {"diff": "x"}, None)
                for role in (None, "primary", "secondary")]
        self.assertEqual(keys[0], keys[1])
        self.assertNotEqual(keys[1], keys[2])


class TestsStepTest(ReviewRunCase):
    def test_each_check_is_one_line_and_the_first_failure_stays_whole(self) -> None:
        noise = "print('\\n'.join(f'ok {n}' for n in range(3000)))"
        failing = ("import sys; print('\\n'.join(f'ok {n}' for n in range(2000))); "
                   "print('=' * 70); print('FAIL: test_save (app_test.SaveTest)'); print('-' * 70); "
                   "print('\\n'.join(f'  frame {n}' for n in range(150))); print('AssertionError: first != second'); "
                   "print('=' * 70); print('ERROR: test_other'); print('later failure'); sys.exit(1)")
        checks = self.temp / "checks.yaml"
        checks.write_text(yaml.safe_dump([{"name": "unit fast", "argv": [sys.executable, "-c", noise]},
                                          {"name": "unit", "argv": [sys.executable, "-c", failing]}]), encoding="utf-8")
        folder = self.create(checks_file=str(checks))
        self.drive(folder)
        text = (folder / "tests.md").read_text()
        logs = folder / steps_review.TESTS_OUTPUT_DIR
        self.assertIn(f"- unit fast: passed, exit 0; ", text)
        self.assertIn(f"full output: {logs / '1-unit-fast.log'}", text)
        self.assertIn(f"- unit: failed, exit 1; ", text)
        self.assertIn("ok 2999", (logs / "1-unit-fast.log").read_text())
        block = text.split("## First failure: unit", 1)[1]
        self.assertIn("FAIL: test_save (app_test.SaveTest)", block)
        self.assertIn("  frame 0\n", block)
        self.assertIn("AssertionError: first != second", block)
        self.assertNotIn("ERROR: test_other", block)
        self.assertNotIn("ok 1999", text)

    def test_a_failure_with_no_known_start_gives_the_end_of_the_output(self) -> None:
        output = "\n".join(f"line {n}" for n in range(200)) + "\nsegfault"
        block = steps_review._first_failure(output)
        self.assertTrue(block.endswith("segfault"))
        self.assertNotIn("line 100\n", block)
        self.assertIn("____ test_x ____", steps_review._first_failure("x\n____ test_x ____\nE  assert 1\n____ test_y ____\n"))
        self.assertNotIn("test_y", steps_review._first_failure("x\n____ test_x ____\nE  assert 1\n____ test_y ____\n"))
        split = steps_review._first_failure("summary: 1 of 3 failed\n", "\n".join(f"warn {n}" for n in range(200)))
        self.assertIn("summary: 1 of 3 failed", split)
        self.assertIn("warn 199", split)

    def test_the_pull_requests_checks_are_read_also_with_a_checks_file_and_name_their_head(self) -> None:
        review = {"pr": 7, "repo": str(self.repo), "head": "a" * 40, "pr_info": {"headRefOid": "a" * 40}}
        listed = json.dumps([{"name": "FrontJob", "state": "SUCCESS", "bucket": "pass", "link": "https://ci/1"}])
        with mock.patch.object(steps_review.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, listed, "")) as ran:
            same = steps_review._pr_checks(review)
            other = steps_review._pr_checks({**review, "pr_info": {"headRefOid": "b" * 40}})
        self.assertEqual(ran.call_args.args[0][:4], ["gh", "pr", "checks", "7"])
        self.assertIn("On the reviewed head aaaaaaaaaaaa: a check that passed here need not run again.", same)
        self.assertIn("- FrontJob: pass (https://ci/1)", same)
        self.assertIn("none of them counts for this review", other)
        checks = self.temp / "checks.yaml"
        checks.write_text(yaml.safe_dump([{"name": "ok", "argv": [sys.executable, "-c", "pass"]}]), encoding="utf-8")
        folder = self.create(checks_file=str(checks))
        run = scheme.open_run(folder)
        steps = {step.name: step for step in run.scheme.steps}
        with mock.patch.object(steps_review, "_pr_checks", return_value="- FrontJob: pass") as read:
            steps_review.context(run, steps["context"])
            run.data["review"]["pr"] = 7
            steps_review.checkout(run, steps["checkout"])
            steps_review.tests(run, steps["tests"])
        read.assert_called_once()
        self.assertIn("## Checks of the pull request\n\n- FrontJob: pass", (folder / "tests.md").read_text())


class ReserveTest(ReviewRunCase):
    def low(self, vendor: str, model: str) -> dict[str, Any]:
        return {"vendor": vendor, "left": 9.0, "reserve": 15}

    def test_the_second_run_of_a_pair_stays_on_the_first_vendor_on_a_lower_model(self) -> None:
        first = scheme.open_run(self.create("first"))
        first_model = first.job(steps_review._review_step(first)).model
        folder = self.create("second", vendor="gemini", pair_role="secondary")
        with mock.patch.object(common, "below_reserve", side_effect=self.low):
            run = scheme.open_run(folder)
            steps_review._reserve(run)
        job = run.job(steps_review._review_step(run))
        self.assertEqual(job.vendor, "claude")
        self.assertNotEqual(job.model, first_model)
        self.assertLess(common.agent_models.get(job.model).tier, common.agent_models.get(first_model).tier)
        self.assertIn("Second review of the pair on Claude with a lower model", run.data["marks"][0])

    def test_the_second_run_on_the_first_ones_vendor_takes_a_lower_model_or_does_not_run(self) -> None:
        run = scheme.open_run(self.create("lower", vendor="claude", pair_role="secondary", main_vendor="claude"))
        steps_review._reserve(run)
        self.assertEqual((run.vendor(), run.data["lower_models"]), ("claude", True))
        # Below its T3 model Codex has only a T1 one, and no review runs on that.
        run = scheme.open_run(self.create("none", vendor="codex", pair_role="secondary", main_vendor="codex"))
        with self.assertRaisesRegex(common.StepFailed, "no review can run"):
            steps_review._reserve(run)

    def test_a_single_review_below_reserve_moves_to_the_main_vendor(self) -> None:
        folder = self.create(vendor="gemini")
        with mock.patch.object(common, "below_reserve", side_effect=self.low):
            run = scheme.open_run(folder)
            steps_review._reserve(run)
        self.assertEqual(run.vendor(), "claude")
        self.assertFalse(run.data.get("lower_models"))
        self.assertIn("clean session", run.data["marks"][0])

    def test_a_nested_review_uses_its_main_vendor_option_when_headless(self) -> None:
        folder = self.create("headless-nested", vendor="claude", main_vendor="gemini")
        with mock.patch.object(common, "below_reserve", side_effect=self.low):
            run = scheme.open_run(folder)
            steps_review._reserve(run)
        self.assertEqual(run.vendor(), "gemini")
        self.assertIn("clean session", run.data["marks"][0])

    def test_a_review_the_calling_run_placed_is_not_moved_again(self) -> None:
        run = scheme.open_run(self.create("seated", vendor="gemini", main_vendor="claude"))
        run.data["seated"] = True
        with mock.patch.object(common, "below_reserve", side_effect=self.low):
            steps_review._reserve(run)
        self.assertEqual((run.vendor(), run.data["marks"]), ("gemini", []))

    def test_a_run_with_a_chat_never_moves_to_a_vendor_that_cannot_hold_it(self) -> None:
        low = lambda vendor, model: self.low(vendor, model) if vendor == "gemini" else None
        for headless, nested, expected in ((True, False, "claude"), (True, True, "codex"), (False, False, "codex")):
            with self.subTest(headless=headless, nested=nested), mock.patch.object(common, "below_reserve", side_effect=low):
                run = scheme.open_run(self.create(f"chat-{headless}-{nested}", vendor="gemini", pair_role="secondary",
                                                  main_vendor="claude", for_develop=nested))
                run.data["mode"] = "headless" if headless else "interactive"
                steps_review._reserve(run)
                self.assertEqual(run.vendor(), expected)
        self.assertIn("Codex cannot hold the chat of this run", scheme.open_run(self.temp / "runs/chat-True-False").data["marks"][0])

    def test_a_headless_run_starts_on_a_vendor_that_can_hold_its_chat(self) -> None:
        def made(name: str, **options: Any) -> dict[str, Any]:
            folder = scheme.create("review-task", target=None, workspace=str(self.repo), size="small", vendor="codex",
                                   ceiling=None, headless=True, run_dir=str(self.temp / name), project=None, options=options)
            return scheme.open_run(folder).data

        alone = made("alone")
        self.assertEqual(alone["vendor"], "claude")
        self.assertIn("ran on Claude: Codex cannot hold the chat of this run", alone["marks"][0])
        low = lambda vendor, model: self.low(vendor, model) if vendor == "claude" else None
        with mock.patch.object(common, "below_reserve", side_effect=low) as asked, \
                mock.patch.object(agent_vendors, "session_vendor", return_value="codex"):
            moved = made("low")
            self.assertEqual(moved["vendor"], "gemini")
            self.assertRegex(moved["marks"][0], "Codex cannot hold the chat.*; Claude had .*under the reserve")
            # The limit of the vendor of the chat itself is not asked.
            with mock.patch.object(agent_vendors, "session_vendor", return_value="claude"):
                asked.reset_mock()
                self.assertEqual(made("own")["vendor"], "claude")
                asked.assert_not_called()
        with mock.patch.object(common, "below_reserve", side_effect=lambda vendor, model: {"vendor": vendor, "left": None, "reserve": 15}), \
                mock.patch.object(agent_vendors, "session_vendor", return_value="codex"), \
                self.assertRaisesRegex(scheme.SchemeError, "Claude could not be read; the usage limits of Antigravity could not"):
            made("none")
        self.assertEqual((made("nested", for_develop=True)["vendor"], made("nested-2", for_develop=True)["marks"]), ("codex", []))

    def test_the_mark_reaches_the_report(self) -> None:
        folder = self.create(vendor="gemini", pair_role="secondary")
        with mock.patch.object(common, "below_reserve", side_effect=self.low):
            self.drive(folder)
        blocks = (folder / steps_review.BLOCKS_FILE).read_text()
        (folder / scheme.REPORT_FILE).write_text(placed(blocks), encoding="utf-8")
        self.drive(folder)
        self.assertTrue((folder / scheme.REPORT_FILE).read_text().startswith("> Second review of the pair"))

    def test_standalone_default_vendor_is_another_vendor_than_the_chat(self) -> None:
        for chat_vendor, expected in (("claude", "gemini"), ("gemini", "claude"), ("codex", "claude")):
            with self.subTest(chat=chat_vendor), \
                    mock.patch.object(agent_vendors, "home_vendor", return_value=chat_vendor):
                self.assertEqual(steps_review.default_vendor(), expected)
                folder = scheme.create(
                    "review-task", target=None, workspace=str(self.repo), size="small", vendor=None,
                    ceiling=None, headless=False, run_dir=str(self.temp / f"default-{chat_vendor}"),
                    project=None, options={"request_file": None, "notes_file": None, "checks_file": None,
                                           "decisions_file": None, "pair_role": None, "for_develop": False})
                data = scheme.open_run(folder).data
                self.assertEqual((data["vendor"], data["caller_vendor"]), (expected, chat_vendor))

    def test_standalone_without_vendor_moves_under_reserve_and_explicit_vendor_stays(self) -> None:
        def make(name: str, vendor: str | None) -> scheme.Run:
            return scheme.open_run(scheme.create(
                "review-task", target=None, workspace=str(self.repo), size="small", vendor=vendor, ceiling=None,
                headless=False, run_dir=str(self.temp / name), project=None,
                options={"request_file": None, "notes_file": None, "checks_file": None, "decisions_file": None,
                         "pair_role": None, "for_develop": False}))

        low_gemini = lambda v, m: self.low(v, m) if v == "gemini" else None
        with mock.patch.object(common, "below_reserve", side_effect=low_gemini):
            run = make("move-codex", None)
            steps_review._reserve(run)
            self.assertEqual(run.vendor(), "codex")
        asked: list[str] = []
        def low_others(v: str, m: str) -> dict[str, Any] | None:
            asked.append(v)
            return self.low(v, m)
        with mock.patch.object(common, "below_reserve", side_effect=low_others):
            run = make("move-own", None)
            steps_review._reserve(run)
            self.assertEqual(run.vendor(), "claude")
            self.assertNotIn("claude", asked)
            self.assertIn("clean session", run.data["marks"][0])
        with mock.patch.object(common, "below_reserve", side_effect=self.low):
            explicit = make("explicit-claude", "claude")
            steps_review._reserve(explicit)
            self.assertEqual((explicit.vendor(), explicit.data["marks"]), ("claude", []))

    def test_headless_standalone_without_vendor_respects_chat_access(self) -> None:
        def make(name: str, chat_vendor: str) -> scheme.Run:
            with mock.patch.object(agent_vendors, "home_vendor", return_value=chat_vendor), \
                    mock.patch.object(agent_vendors, "session_vendor", return_value=chat_vendor):
                return scheme.open_run(scheme.create(
                    "review-task", target=None, workspace=str(self.repo), size="small", vendor=None, ceiling=None,
                    headless=True, run_dir=str(self.temp / name), project=None,
                    options={"request_file": None, "notes_file": None, "checks_file": None, "decisions_file": None,
                             "pair_role": None, "for_develop": False}))

        low_gemini = lambda v, m: self.low(v, m) if v == "gemini" else None
        with mock.patch.object(common, "below_reserve", side_effect=low_gemini):
            run = make("hl-claude", "claude")
            self.assertEqual(run.vendor(), "gemini")
            steps_review._reserve(run)
            self.assertEqual(run.vendor(), "claude")
            self.assertIn("Codex cannot hold the chat", run.data["marks"][0])
        low_claude = lambda v, m: self.low(v, m) if v == "claude" else None
        with mock.patch.object(common, "below_reserve", side_effect=low_claude):
            run = make("hl-codex-fall", "codex")
            self.assertEqual(run.vendor(), "claude")
            steps_review._reserve(run)
            self.assertEqual(run.vendor(), "gemini")
        with mock.patch.object(common, "below_reserve", side_effect=self.low):
            run = make("hl-codex-fail", "codex")
            with self.assertRaisesRegex(common.StepFailed, "no review can run"):
                steps_review._reserve(run)

    def test_caller_vendor_persists_across_shells_and_falls_back_for_old_runs(self) -> None:
        with mock.patch.object(agent_vendors, "home_vendor", return_value="gemini"):
            folder = scheme.create(
                "review-task", target=None, workspace=str(self.repo), size="small", vendor=None, ceiling=None,
                headless=False, run_dir=str(self.temp / "persisted"), project=None, options={})
        with mock.patch.object(agent_vendors, "home_vendor", return_value="codex"):
            run = scheme.open_run(folder)
            self.assertEqual(steps_review.own_vendor(run), "gemini")
            run.data.pop("caller_vendor")
            run.save()
            self.assertEqual(steps_review.own_vendor(scheme.open_run(folder)), "codex")

    def test_verify_findings_picks_other_vendor_and_avoids_coder_or_local_caller(self) -> None:
        # Standalone non-local ref review on gemini -> verifier runs on claude (first other than raiser).
        folder = self.create("ref-gem", vendor="gemini", target="feature", size="small")
        self.drive(folder)
        self.assertEqual(self.jobs["verify-1"].vendor, "claude")

        # Standalone local diff review from Claude chat, review on gemini -> prefers codex (neither raiser nor caller).
        self.jobs.clear()
        folder = self.create("local-gem", vendor="gemini", size="small")
        self.drive(folder)
        self.assertEqual(self.jobs["verify-1"].vendor, "codex")

        # Standalone local diff when codex is below reserve -> falls back to claude (other than raiser) before gemini.
        self.jobs.clear()
        low_codex = lambda v, m: self.low(v, m) if v == "codex" else None
        with mock.patch.object(common, "below_reserve", side_effect=low_codex):
            folder = self.create("local-gem-fallback", vendor="gemini", size="small")
            self.drive(folder)
        self.assertEqual(self.jobs["verify-1"].vendor, "claude")

        # Nested for_develop review (coder=claude, review=gemini) -> prefers codex.
        self.jobs.clear()
        folder = self.create("dev-gem", vendor="gemini", size="small", for_develop=True, main_vendor="claude")
        self.drive(folder)
        self.assertEqual(self.jobs["verify-1"].vendor, "codex")

    def test_verify_findings_avoids_moved_reviewer_vendor_and_never_lowers_cross_vendor(self) -> None:
        # Nested review started on gemini, moved to codex -> verifier must avoid codex (raiser) and claude (coder) -> gemini.
        self.answers["review-codex"] = self.answers["review"]
        self.answers["review"] = {**done("review", None, "failed"), "error": {"message": "You've hit your usage limit."}}
        folder = self.create("dev-moved", vendor="gemini", size="small", for_develop=True, main_vendor="claude")
        self.drive(folder)
        self.assertEqual((self.jobs["review-codex"].vendor, self.jobs["verify-1"].vendor), ("codex", "gemini"))

        # Review with lower_models=True: cross-vendor verifier still runs at full T3.
        self.jobs.clear()
        self.answers["review"] = self.answers["review-codex"]
        folder = self.create("lowered", vendor="claude", size="small", for_develop=True, main_vendor="claude")
        run = scheme.open_run(folder)
        run.data["lower_models"] = True
        run.save()
        self.drive(folder)
        self.assertEqual(self.jobs["verify-1"].vendor, "gemini")
        self.assertEqual(self.jobs["verify-1"].model, common.model_for("gemini", "T3", "high", None)[0])

    def test_verify_findings_avoids_all_tried_vendors_when_saved_claims_were_kept(self) -> None:
        # Gemini saves a claim, fails (not reserve), moves to codex -> both gemini and codex raised claims,
        # so verify-findings avoids both and runs on claude instead of letting gemini verify its own claim.
        self.answers["review-codex"] = self.answers["review"]
        self.answers["review"] = {**done("review", None, "failed"), "error": {"message": "process exited 1"}}
        self.kept["review"] = [claim("Saved before crash")]
        folder = self.create("saved-moved", vendor="gemini", size="small", for_develop=True, main_vendor="claude")
        self.drive(folder)
        run = scheme.open_run(folder)
        self.assertEqual(run.data[replacing.TRIED]["review"], ["gemini", "codex"])
        self.assertIn("review", run.data["kept_replaced_claims"])
        self.assertEqual((self.jobs["review-codex"].vendor, self.jobs["verify-1"].vendor), ("codex", "claude"))

    def test_resumed_review_step_clears_stale_moved_jobs_before_verifier_routing(self) -> None:
        # Attempt 1: gemini hits usage limit, moves to codex, and codex returns invalid claims -> step fails with moved_jobs['review'] = 'codex'.
        limit = {**done("review", None, "failed"), "error": {"message": "You've hit your usage limit."}}
        ok_review = self.answers["review"]
        self.answers["review"] = limit
        self.answers["review-codex"] = done("review-codex", {"claims": "not-a-list", "visible_change": False})
        folder = self.create("resumed-moved", vendor="gemini", size="small", for_develop=True, main_vendor="claude")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_FAILED)
        self.assertEqual(scheme.open_run(folder).data[replacing.MOVED]["review"], "codex")
        # Attempt 2: gemini now succeeds on resume -> claims belong to gemini, so verifier must avoid gemini and claude -> codex.
        self.jobs.clear()
        self.answers["review"] = ok_review
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        run = scheme.open_run(folder)
        self.assertNotIn("review", run.data.get(replacing.MOVED) or {})
        self.assertNotIn("review", run.data.get(replacing.TRIED) or {})
        self.assertEqual(self.jobs["verify-1"].vendor, "codex")

    def test_verify_findings_lowers_model_when_falling_back_to_runs_own_vendor(self) -> None:
        folder = self.create("lower-fallback", vendor="claude", size="small", for_develop=True, main_vendor="claude")
        run = scheme.open_run(folder)
        run.data["lower_models"] = True
        run.save()
        with mock.patch.object(common, "below_reserve", side_effect=self.low):
            self.drive(folder)
        full_claude = common.model_for("claude", "T3", "high", None)[0]
        self.assertEqual(self.jobs["verify-1"].vendor, "claude")
        self.assertEqual(self.jobs["verify-1"].model, common.lower_model(full_claude))

    def test_verify_findings_with_no_claims_skips_reserve_probe(self) -> None:
        self.answers["review"] = done("review", {"claims": [], "visible_change": False})
        with mock.patch.object(common, "below_reserve", side_effect=self.low) as probed:
            folder = self.create("zero-claims", vendor="claude", size="small")
            self.drive(folder)
        probed.assert_not_called()
        self.assertEqual(scheme.open_run(folder).data["marks"], [])


class PairTest(ReviewRunCase):
    def test_a_cross_review_runs_two_full_runs_and_joins_their_reports(self) -> None:
        def finished(run: scheme.Run) -> int:
            run.data.update(status="completed", report_path=str(run.dir / scheme.REPORT_FILE))
            (run.dir / scheme.REPORT_FILE).write_text(f"report on {run.vendor()}\n", encoding="utf-8")
            run.save()
            return scheme.EXIT_DONE

        args = argparse.Namespace(target=None, workspace=str(self.repo), size="standard", vendor=None, tier_ceiling=None,
                                  run_dir=str(self.temp / "pair"), project=None, request_file=None, notes_file=None,
                                  checks_file=None, decisions_file=None, scope_file=None, pair_role=None, cross=True, no_analysis=False,
                                  for_develop=False, base=None, pr=None)
        with mock.patch.object(steps_review.scheme, "drive", side_effect=finished), \
                mock.patch.object(steps_review, "_compare", return_value="## Comparison\n\nThey agree.") as compare, \
                mock.patch.object(steps_review, "default_vendor", return_value="claude"):
            code, report = steps_review.run_pair(args)
        self.assertEqual(code, scheme.EXIT_DONE)
        roles = [yaml.safe_load((self.temp / "pair" / name / scheme.RUN_FILE).read_text())
                 for name, _role in steps_review.PAIR_DIRS]
        self.assertEqual([(data["vendor"], data["options"]["pair_role"]) for data in roles],
                         [("claude", "primary"), ("gemini", "secondary")])
        self.assertEqual([data["options"]["main_vendor"] for data in roles], [None, "claude"])
        text = report.read_text()
        self.assertTrue(text.startswith("## Comparison"))
        self.assertIn("## Independent Review: Claude (completed)\n\nreport on claude", text)
        self.assertIn("report on gemini", text)
        compare.assert_called_once()

    def pair_args(self, **changes: Any) -> argparse.Namespace:
        return argparse.Namespace(**{
            "target": None, "workspace": str(self.repo), "size": "standard", "vendor": None, "tier_ceiling": None,
            "run_dir": str(self.temp / "pair"), "project": None, "request_file": None, "notes_file": None, "checks_file": None,
            "decisions_file": None, "scope_file": None, "pair_role": None, "cross": True, "no_analysis": False,
            "for_develop": False, "base": None, "pr": None, **changes})

    def test_a_report_is_told_as_the_work_of_the_job_whose_claims_it_holds(self) -> None:
        # The first job gives nothing, its replacement saves a claim and fails, and the last one fails with nothing.
        failed = {**done("review", None, "failed"), "error": {"message": "process exited 1"}}
        self.answers.update({"review": failed, "review-codex": failed, "review-claude": failed})
        self.kept["review-codex"] = [claim("Saved before crash")]
        folder = self.create("moved-twice", vendor="gemini")
        self.drive(folder)
        self.assertEqual([name for name in self.jobs if name.startswith("review")], ["review", "review-codex", "review-claude"])
        self.assertRegex(steps_review.reviewed([(folder, "report.md")])[0][0], r"^- Codex, T3 high \(.+\): report\.md$")

    def test_the_comparing_run_works_in_a_copy_of_the_reviewed_commit_and_is_told_what_reviewed(self) -> None:
        main, head = (git(self.repo, "rev-parse", name).strip() for name in ("main", "feature"))
        _, folders = steps_review._pair(self.pair_args(vendor="claude"))

        def reviewed_by(folder: Path, commit: str, **data: Any) -> scheme.Run:
            run = scheme.open_run(folder)
            run.data.update(review={"repo": str(self.repo), "head": commit, "local": False},
                            report_path=str(folder / scheme.REPORT_FILE), **data)
            run.save()
            return run

        # The second took the report of an earlier review, which is gone; what reviewed came with the report.
        runs = [reviewed_by(folders[0], main),
                reviewed_by(folders[1], head, reused=str(self.temp / "gone"),
                            reviewer={"vendor": "gemini", "model": "gemini-4-neon", "effort": "high"})]
        (folders[0] / steps_review.JOBS_DIR).mkdir(exist_ok=True)
        (folders[0] / steps_review.JOBS_DIR / "review.yaml").write_text(
            yaml.safe_dump({"job": "review", "vendor": "claude", "model": "claude-opus-5-6", "effort": "high"}),
            encoding="utf-8")
        seen: list[tuple[Path, str, str]] = []

        def chat(run_dir: Path, record: dict[str, Any], prompt: str, *_: Any, **__: Any) -> tuple[int, str]:
            seen.append((Path(record["cwd"]), git(Path(record["cwd"]), "rev-parse", "HEAD").strip(), prompt))
            (run_dir / "result.md").write_text("### Verdict\nready\n", encoding="utf-8")
            return 0, yaml.safe_dump({"result": str(run_dir / "result.md")})

        with mock.patch.object(steps_review.run_chat, "_turn_on_opus_past_fable_limit", side_effect=chat):
            self.assertEqual(steps_review._compare(self.temp / "pair", "local", runs), "### Verdict\nready")
        copy, commit, prompt = seen[0]
        self.assertNotEqual(copy, self.repo)
        self.assertEqual((commit, copy.exists()), (main, False))
        self.assertIn(f"- Claude, T3 high (claude-opus-5-6): {folders[0] / scheme.REPORT_FILE}\n"
                      f"- Antigravity, T3 high (gemini-4-neon): {folders[1] / scheme.REPORT_FILE}\n"
                      f"The reviews read different commits: Claude read {main}, Antigravity read {head}.\n\n"
                      f"You work in a disposable copy of {self.repo} at commit {main}.", prompt)

        # Uncommitted changes are only where they were made.
        runs[0].data["review"]["local"] = True
        runs[0].save()
        # A report reused before its reviewer was kept with it: said so, not guessed.
        del runs[1].data["reviewer"]
        runs[1].save()
        with mock.patch.object(steps_review.run_chat, "_turn_on_opus_past_fable_limit", side_effect=chat):
            steps_review._compare(self.temp / "local-pair", "local", runs)
        self.assertEqual(seen[1][:2], (self.repo, head))
        self.assertNotIn("disposable copy", seen[1][2])
        self.assertIn("- Antigravity, model not recorded: ", seen[1][2])

    def test_a_pair_with_one_finished_review_is_not_a_success(self) -> None:
        def drive(run: scheme.Run) -> int:
            ended = "completed" if run.vendor() == "claude" else "failed"
            run.data.update(status=ended, report_path=str(run.dir / scheme.REPORT_FILE))
            (run.dir / scheme.REPORT_FILE).write_text(f"report on {run.vendor()}\n", encoding="utf-8")
            run.save()
            return scheme.EXIT_DONE if ended == "completed" else scheme.EXIT_FAILED

        with mock.patch.object(steps_review.scheme, "drive", side_effect=drive):
            code, report = steps_review.run_pair(self.pair_args(vendor="claude"))
        self.assertEqual(code, scheme.EXIT_FAILED)
        self.assertIn("report on claude", report.read_text())

    def test_pair_without_vendor_from_claude_chat_under_reserve_stays_claude_and_gemini(self) -> None:
        low_claude = lambda v, m: {"vendor": v, "left": 5.0, "reserve": 15} if v == "claude" else None
        with mock.patch.object(common, "below_reserve", side_effect=low_claude):
            _, folders = steps_review._pair(self.pair_args(vendor=None))
            runs = [scheme.open_run(folder) for folder in folders]
            for run in runs:
                steps_review._reserve(run)
        self.assertEqual([(run.vendor(), bool(run.data.get("lower_models"))) for run in runs],
                         [("claude", False), ("gemini", False)])

    def test_a_review_of_a_pair_that_moves_never_shares_the_model_of_the_other(self) -> None:
        _, folders = steps_review._pair(self.pair_args(vendor="claude"))
        runs = [scheme.open_run(folder) for folder in folders]
        limit = {**done("review", None, "failed"), "error": {"message": "You've hit your usage limit."}}
        used: list[list[tuple[str, str]]] = [[], []]

        def dispatch(number: int, fails: int) -> None:
            def send(jobs_dir: Path, job: common.Job, name: str, prompt: str, **_: Any) -> dict[str, Any]:
                used[number].append((job.vendor, job.model))
                return limit if len(used[number]) <= fails else done(name, {"claims": [], "visible_change": False})

            run = runs[number]
            run.data["review"] = {"head": "a" * 40, "base": "b" * 40, "pr": None, "pr_info": {}, "repo": str(self.repo)}
            with mock.patch.object(common, "dispatch", side_effect=send), mock.patch.object(steps_review, "_prompt", return_value=""):
                steps_review.review(run, steps_review._review_step(run), run.job(steps_review._review_step(run)))

        # Claude does not finish the first: Antigravity has the second, so Codex takes it. Then the second loses Antigravity.
        dispatch(0, fails=1)
        self.assertEqual([vendor for vendor, _model in used[0]], ["claude", "codex"])
        dispatch(1, fails=1)
        self.assertEqual([vendor for vendor, _model in used[1]], ["gemini", "claude"])
        self.assertNotEqual(used[0][-1], used[1][-1])

    def test_the_second_run_starts_beside_where_the_first_one_really_is(self) -> None:
        # As project-master starts them: the first was meant for Codex, which holds no chat, and moved to Claude.
        folders = [self.temp / name for name in ("a1", "a2")]
        runs = [scheme.open_run(scheme.create(
            "review-task", target=None, workspace=str(self.repo), size="small", vendor=vendor, ceiling=None, headless=True,
            run_dir=str(folder), project=None, options={"pair_role": role, "main_vendor": main, "beside_run": str(other), "beside_vendor": beside}))
            for folder, other, vendor, role, main, beside in (
                (folders[0], folders[1], "codex", "primary", None, "claude"),
                (folders[1], folders[0], "claude", "secondary", "codex", "codex"))]
        for run in runs:
            steps_review._reserve(run)
        self.assertEqual([run.vendor() for run in runs], ["claude", "gemini"])
        # The first is asked where the second went, not where it was meant to go.
        self.assertEqual(steps_review._beside(runs[0]), ["gemini"])

    def test_the_second_of_a_pair_takes_a_lower_model_when_only_the_first_ones_vendor_is_left(self) -> None:
        _, folders = steps_review._pair(self.pair_args(vendor="claude"))
        run = scheme.open_run(folders[1])
        low = lambda vendor, model: {"vendor": vendor, "left": 9.0, "reserve": 15} if vendor == "codex" else None
        with mock.patch.object(common, "below_reserve", side_effect=low):
            job = replacing.next_job(run, run.job(steps_review._review_step(run)), ["gemini"], "usage limit", "The review",
                                     steps_review._beside(run))
        first = scheme.open_run(folders[0])
        self.assertEqual((job.vendor, job.model),
                         ("claude", common.lower_model(first.job(steps_review._review_step(first)).model)))

    def test_a_pair_starts_on_two_vendors_that_can_hold_a_chat(self) -> None:
        _, folders = steps_review._pair(self.pair_args(vendor="codex"))
        runs = [scheme.open_run(folder) for folder in folders]
        self.assertEqual([run.vendor() for run in runs], ["claude", "gemini"])
        self.assertEqual(runs[1].option("main_vendor"), "claude")
        self.assertIn("Codex cannot hold the chat", runs[0].data["marks"][0])

    def test_a_pair_of_a_trigger_runs_on_two_models_when_its_first_vendor_cannot_hold_a_chat(self) -> None:
        run = {"command": "/review-task {ticket}", "model": "gpt-6.3-astra", "effort": "high", "second": "opus"}
        state = {"next_id": 1, "events": [{"id": 1, "key": "k", "state": "waiting", "trigger": "t", "run": "r", "ticket": "UIB-1",
                                          "project": "p"}]}
        project_watch._pair_up(state, {"t": {"run": {"r": run}}})
        first, second = state["events"]
        self.assertEqual((first["first_vendor"], second["first_vendor"]), ("claude", "claude"))
        self.assertNotEqual(first["who"], second["who"])
        runs = []
        for event, role, vendor in ((first, "primary", "codex"), (second, "secondary", "claude")):
            runs.append(scheme.open_run(scheme.create(
                "review-task", target=None, workspace=str(self.repo), size="small", vendor=vendor, ceiling=None, headless=True,
                run_dir=str(self.temp / role), project=None, options={"pair_role": role, "main_vendor": event["first_vendor"]})))
            steps_review._reserve(runs[-1])
        self.assertEqual(runs[0].vendor(), "claude")
        self.assertIn("ran on Claude", runs[0].data["marks"][0])
        self.assertNotEqual((runs[0].vendor(), bool(runs[0].data.get("lower_models"))),
                            (runs[1].vendor(), bool(runs[1].data.get("lower_models"))))

    def test_a_cross_review_gives_both_runs_the_pr(self) -> None:
        args = argparse.Namespace(target="UIB-6915", workspace=str(self.repo), size="standard", vendor=None,
                                  tier_ceiling=None, run_dir=str(self.temp / "pair"), project=None, request_file=None,
                                  notes_file=None, checks_file=None, decisions_file=None, scope_file=None, pair_role=None, cross=True,
                                  no_analysis=True, for_develop=False, base=None, pr=PR_URL)
        with mock.patch.object(steps_review.scheme, "drive", return_value=scheme.EXIT_FAILED), \
                mock.patch.object(steps_review, "default_vendor", return_value="claude"):
            steps_review.launch(args)
        runs = [yaml.safe_load((self.temp / "pair" / name / scheme.RUN_FILE).read_text())
                for name, _role in steps_review.PAIR_DIRS]
        self.assertEqual([(data["target"], data["options"]["pr"]) for data in runs], [("UIB-6915", PR_URL)] * 2)

    def test_sigterm_on_cross_review_pair_stops_detached_chat_clis_and_marks_runs_stopped(self) -> None:
        import time
        pids_dir = self.temp / "cli-pids"
        pids_dir.mkdir()
        fake_cli = self.temp / "fake-cli.py"
        fake_cli.write_text(
            f"#!{sys.executable}\n"
            "import os, pathlib, sys, time\n"
            f"pathlib.Path({str(pids_dir)!r}, f'{{os.getpid()}}.pid').write_text(str(os.getpid()), encoding='utf-8')\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        fake_cli.chmod(0o755)
        pair_dir = self.temp / "pair-kill"
        runner_root = Path(__file__).resolve().parents[1]
        driver = self.temp / "pair-driver.py"
        driver.write_text(
            f"import argparse, os, pathlib, sys\n"
            f"sys.path.insert(0, {str(runner_root)!r})\n"
            f"import steps_common as common, steps_review\n"
            f"def fake_dispatch(jobs_dir, job, name, prompt, **kwargs):\n"
            f"    return {{'code': 0, 'job': name, 'role': job.role, 'execution_status': 'completed', "
            f"'output': {{'claims': [], 'visible_change': False}}}}\n"
            f"common.dispatch = fake_dispatch\n"
            f"common.below_reserve = lambda *a, **kw: None\n"
            f"common.release_stands = lambda *a, **kw: None\n"
            f"steps_review.run_dispatch.populate_worktree_dependencies = lambda *a, **kw: None\n"
            f"os.environ['AGENT_SCHEME_SKILLS'] = {str(SKILLS)!r}\n"
            f"os.environ['AGENT_RUNNER_CLAUDE_BIN'] = {str(fake_cli)!r}\n"
            f"os.environ['AGENT_RUNNER_ANTIGRAVITY_BIN'] = {str(fake_cli)!r}\n"
            f"args = argparse.Namespace(target=None, workspace={str(self.repo)!r}, size='small', vendor='claude', "
            f"tier_ceiling=None, run_dir={str(pair_dir)!r}, project=None, request_file=None, notes_file=None, "
            f"checks_file=None, decisions_file=None, scope_file=None, pair_role=None, cross=True, no_analysis=True, "
            f"for_develop=False, base=None, pr=None)\n"
            f"code, _ = steps_review.run_pair(args)\n"
            f"raise SystemExit(code)\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen([sys.executable, str(driver)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 15.0
            while len(list(pids_dir.glob("*.pid"))) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            pid_files = sorted(pids_dir.glob("*.pid"))
            self.assertEqual(len(pid_files), 2, f"CLIs never started; stderr={proc.stderr.read() if proc.poll() is not None else ''}")
            cli_pids = [int(p.read_text(encoding="utf-8").strip()) for p in pid_files]
            proc.terminate()
            proc.wait(timeout=15)
            self.assertEqual(proc.returncode, scheme.EXIT_FAILED)
            for pid in cli_pids:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.05)
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
            for name, _role in steps_review.PAIR_DIRS:
                data = yaml.safe_load((pair_dir / name / scheme.RUN_FILE).read_text(encoding="utf-8"))
                self.assertEqual(data["status"], "stopped", name)
            self.assertFalse((pair_dir / scheme.REPORT_FILE).exists())
        finally:
            for p in pids_dir.glob("*.pid"):
                with contextlib.suppress(ValueError, ProcessLookupError, OSError):
                    os.kill(int(p.read_text(encoding="utf-8").strip()), 9)
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()

    def test_second_signal_on_cross_review_pair_keeps_both_runs_stopped(self) -> None:
        import signal
        import time
        pids_dir = self.temp / "cli-pids-second"
        pids_dir.mkdir()
        got_int_dir = self.temp / "cli-int"
        got_int_dir.mkdir()
        fake_cli = self.temp / "fake-cli-slow.py"
        fake_cli.write_text(
            f"#!{sys.executable}\n"
            "import os, pathlib, signal, sys, time\n"
            "def on_int(_s, _f):\n"
            f"    pathlib.Path({str(got_int_dir)!r}, f'{{os.getpid()}}.int').write_text('1', encoding='utf-8')\n"
            "    time.sleep(0.5)\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGINT, on_int)\n"
            f"pathlib.Path({str(pids_dir)!r}, f'{{os.getpid()}}.pid').write_text(str(os.getpid()), encoding='utf-8')\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        fake_cli.chmod(0o755)
        pair_dir = self.temp / "pair-kill-second"
        runner_root = Path(__file__).resolve().parents[1]
        driver = self.temp / "pair-driver-second.py"
        driver.write_text(
            f"import argparse, os, pathlib, sys\n"
            f"sys.path.insert(0, {str(runner_root)!r})\n"
            f"import steps_common as common, steps_review\n"
            f"def fake_dispatch(jobs_dir, job, name, prompt, **kwargs):\n"
            f"    return {{'code': 0, 'job': name, 'role': job.role, 'execution_status': 'completed', "
            f"'output': {{'claims': [], 'visible_change': False}}}}\n"
            f"common.dispatch = fake_dispatch\n"
            f"common.below_reserve = lambda *a, **kw: None\n"
            f"common.release_stands = lambda *a, **kw: None\n"
            f"steps_review.run_dispatch.populate_worktree_dependencies = lambda *a, **kw: None\n"
            f"os.environ['AGENT_SCHEME_SKILLS'] = {str(SKILLS)!r}\n"
            f"os.environ['AGENT_RUNNER_CLAUDE_BIN'] = {str(fake_cli)!r}\n"
            f"os.environ['AGENT_RUNNER_ANTIGRAVITY_BIN'] = {str(fake_cli)!r}\n"
            f"args = argparse.Namespace(target=None, workspace={str(self.repo)!r}, size='small', vendor='claude', "
            f"tier_ceiling=None, run_dir={str(pair_dir)!r}, project=None, request_file=None, notes_file=None, "
            f"checks_file=None, decisions_file=None, scope_file=None, pair_role=None, cross=True, no_analysis=True, "
            f"for_develop=False, base=None, pr=None)\n"
            f"code, _ = steps_review.run_pair(args)\n"
            f"raise SystemExit(code)\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen([sys.executable, str(driver)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 15.0
            while len(list(pids_dir.glob("*.pid"))) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            pid_files = sorted(pids_dir.glob("*.pid"))
            self.assertEqual(len(pid_files), 2, f"CLIs never started; stderr={proc.stderr.read() if proc.poll() is not None else ''}")
            cli_pids = [int(p.read_text(encoding="utf-8").strip()) for p in pid_files]
            proc.terminate()
            deadline = time.monotonic() + 5.0
            while not list(got_int_dir.glob("*.int")) and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(list(got_int_dir.glob("*.int")), "CLIs never received SIGINT from first SIGTERM")
            proc.terminate()
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=15)
            self.assertEqual(proc.returncode, scheme.EXIT_FAILED)
            for pid in cli_pids:
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
            for name, _role in steps_review.PAIR_DIRS:
                data = yaml.safe_load((pair_dir / name / scheme.RUN_FILE).read_text(encoding="utf-8"))
                self.assertEqual(data["status"], "stopped", name)
            self.assertFalse((pair_dir / scheme.REPORT_FILE).exists())
        finally:
            for p in pids_dir.glob("*.pid"):
                with contextlib.suppress(ValueError, ProcessLookupError, OSError):
                    os.kill(int(p.read_text(encoding="utf-8").strip()), 9)
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()


PR_URL = "https://github.com/acme/app/pull/7798"


def listed(number: int, branch: str, title: str = "Some change", repo: str = "acme/app") -> dict[str, Any]:
    return {"number": number, "headRefName": branch, "title": title, "url": f"https://github.com/{repo}/pull/{number}"}


class TicketPrTest(ReviewRunCase):
    def setUp(self) -> None:
        super().setUp()
        self.open_prs: list[dict[str, Any]] = []
        self.searched: list[dict[str, Any]] = []
        self.gh_error = ""
        self.gh_calls: list[list[str]] = []
        real_run = subprocess.run

        def fake_run(argv: list[str], *args: Any, **kwargs: Any) -> Any:
            if argv[:3] == ["gh", "pr", "checks"]:
                return subprocess.CompletedProcess(
                    argv, 0, json.dumps([{"name": "FrontJob", "state": "SUCCESS", "bucket": "pass"}]), "")
            if argv[:3] != ["gh", "pr", "list"]:
                return real_run(argv, *args, **kwargs)
            self.gh_calls.append(argv)
            if self.gh_error:
                return subprocess.CompletedProcess(argv, 1, "", self.gh_error)
            found = self.searched if "--search" in argv else self.open_prs
            return subprocess.CompletedProcess(argv, 0, json.dumps(found), "")

        patcher = mock.patch.object(steps_review.subprocess, "run", side_effect=fake_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def failure(self, ticket: str) -> str:
        with self.assertRaises(common.StepFailed) as caught:
            steps_review._ticket_pr(str(self.repo), ticket)
        return str(caught.exception)

    def test_the_ticket_id_in_the_branch_name_finds_the_pr(self) -> None:
        self.open_prs = [listed(7700, "codex/uib-69150-other"), listed(7701, "fix/xuib-6915"),
                         listed(7798, "codex/uib-6915-web-search-continuation"), listed(7702, "main-fix", "UIB-6916 x")]
        self.assertEqual(steps_review._ticket_pr(str(self.repo), "UIB-6915"), (7798, "acme/app"))
        self.assertEqual(len(self.gh_calls), 1)

    def test_the_title_finds_the_pr_when_no_branch_names_the_ticket(self) -> None:
        self.open_prs = [listed(7700, "feature-a"), listed(7701, "feature-b", "fix: UIB-6915 keep the search going")]
        self.assertEqual(steps_review._ticket_pr(str(self.repo), "UIB-6915"), (7701, "acme/app"))

    def test_the_text_search_is_the_last_resort(self) -> None:
        self.open_prs = [listed(7700, "feature-a")]
        self.searched = [listed(7799, "feature-c")]
        self.assertEqual(steps_review._ticket_pr(str(self.repo), "UIB-6915"), (7799, "acme/app"))

    def test_no_open_pr_asks_for_its_url(self) -> None:
        self.open_prs = [listed(7700, "feature-a")]
        self.assertEqual(self.failure("UIB-6915"), "no open PR found for UIB-6915: pass --pr <URL>")

    def test_several_prs_are_listed_with_one_run_per_pr(self) -> None:
        self.open_prs = [listed(7700, "uib-6915-part-1"), listed(7701, "uib-6915-part-2")]
        text = self.failure("UIB-6915")
        self.assertIn("several open PRs match UIB-6915", text)
        self.assertIn("https://github.com/acme/app/pull/7700 (uib-6915-part-1)", text)
        self.assertIn("one run per PR, each with --pr <URL>", text)

    def test_a_gh_failure_shows_its_message(self) -> None:
        self.gh_error = "HTTP 401: Bad credentials"
        self.assertEqual(self.failure("UIB-6915"), "gh pr list failed: HTTP 401: Bad credentials")

    def test_a_ticket_without_a_pr_never_falls_back_to_the_local_diff(self) -> None:
        folder = self.create(target="UIB-6915")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_FAILED)
        self.assertNotIn("review", self.prompts)

    def info(self, state: str = "OPEN", repo: str = "acme/app") -> dict[str, Any]:
        return {"available": True, "pr": {"number": 7798, "title": "Web search", "state": state, "body": "",
                                          "url": f"https://github.com/{repo}/pull/7798"}}

    def test_a_failed_fetch_of_the_target_branch_stops_the_review(self) -> None:
        head = git(self.repo, "rev-parse", "feature").strip()
        git(self.repo, "update-ref", "refs/remotes/origin/main", "main")
        git(self.repo, "remote", "add", "origin", str(self.temp / "gone.git"))
        folder = self.create(target="UIB-6915", pr=PR_URL)
        info = self.info()
        info["pr"].update(headRefName="codex/uib-6915-web-search", baseRefName="main", headRefOid=head)
        with mock.patch.object(wctx, "fetch_github_pr_context", return_value=info), \
                mock.patch.object(wctx, "fetch_pr_head_ref", return_value=head):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_FAILED)
        self.assertIn("cannot fetch the target branch main", scheme.open_run(folder).data["error"])
        self.assertNotIn("review", self.prompts)

    def test_pr_option_reviews_that_pr_and_keeps_the_ticket_as_the_target(self) -> None:
        head = git(self.repo, "rev-parse", "feature").strip()
        git(self.repo, "checkout", "-fq", "main")
        origin = self.temp / "origin.git"
        git(self.temp, "clone", "-q", "--bare", str(self.repo), str(origin))
        git(self.repo, "remote", "add", "origin", str(origin))
        folder = self.create(target="UIB-6915", pr=PR_URL)
        info = self.info()
        info["pr"].update(headRefName="codex/uib-6915-web-search", baseRefName="main", headRefOid=head,
                          body="long PR body", files=[{"path": "app.py"}])
        with mock.patch.object(wctx, "fetch_github_pr_context", return_value=info) as context, \
                mock.patch.object(wctx, "fetch_pr_head_ref", return_value=head) as fetched:
            code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(yaml.safe_load((folder / scheme.STEPS_DIR / "01-context.yaml").read_text())["head_sha"], head)
        self.assertIn("# Write the review report", printed)
        self.assertEqual(self.gh_calls, [])
        self.assertEqual(context.call_args.kwargs["repo"], "acme/app")
        self.assertEqual(fetched.call_args.kwargs["pr_repo"], "acme/app")
        run = scheme.open_run(folder)
        self.assertEqual((run.data["target"], run.data["ticket"], run.data["review"]["pr"]), ("UIB-6915", "UIB-6915", 7798))
        self.assertEqual(run.data["review"]["pr_info"]["headRefOid"], head)
        self.assertNotIn("body", run.data["review"]["pr_info"])
        self.assertNotIn("files", run.data["review"]["pr_info"])
        self.assertIn(f"On the reviewed head {head[:12]}: a check that passed here need not run again.",
                      (folder / "tests.md").read_text())
        self.assertIn("Ticket UIB-6915", (folder / "ticket.md").read_text())
        self.assertIn("Pull request #7798", (folder / "ticket.md").read_text())
        self.assertIn("Branch codex/uib-6915-web-search into main.", (folder / "ticket.md").read_text())

    def change_error(self, name: str = "a", **options: Any) -> str:
        run = scheme.open_run(self.create(name, target="UIB-6915", **options))
        snap = wctx.git_snapshot(self.repo)
        with self.assertRaises(common.StepFailed) as caught:
            steps_review._change(run, wctx.parse_target("UIB-6915"), snap)
        return str(caught.exception)

    def test_a_closed_pr_given_by_url_is_refused(self) -> None:
        with mock.patch.object(wctx, "fetch_github_pr_context", return_value=self.info("MERGED")):
            self.assertEqual(self.change_error(pr=PR_URL),
                             f"pull request {PR_URL} is merged: pass the URL of an open PR")

    def test_a_pr_in_another_repository_names_the_workspace_to_use(self) -> None:
        git(self.repo, "remote", "add", "origin", "https://github.com/acme/app.git")
        other = "https://github.com/acme/self-hosted/pull/113"
        with mock.patch.object(wctx, "fetch_github_pr_context", return_value=self.info(repo="acme/self-hosted")):
            self.assertEqual(self.change_error(pr=other),
                             "PR is in acme/self-hosted, workspace is acme/app: "
                             "start with --workspace <path to a clone of acme/self-hosted>")
            self.open_prs = [listed(113, "uib-6915-fix", repo="acme/self-hosted")]
            self.assertIn("PR is in acme/self-hosted, workspace is acme/app", self.change_error("b"))
            self.open_prs = [{"number": 113, "headRefName": "uib-6915-fix", "title": "Some change", "url": ""}]
            self.assertIn("PR is in acme/self-hosted, workspace is acme/app", self.change_error("c"))

    def test_bare_number_and_pr_url_targets_fail_fast(self) -> None:
        bare_msg = "a bare number is a ticket number: pass it with the tracker's prefix, e.g. UIB-7763"
        pr_msg = "the target is a ticket: pass the ticket and, if the run cannot find its pull request, --pr <URL>"
        cases = (
            ("review", scheme.main_review, []),
            ("review-cross", scheme.main_review, ["--cross"]),
            ("develop", scheme.main_develop, []),
            ("brainstorm", scheme.main_brainstorm, []),
        )
        for label, entry, extra in cases:
            for target, expected in (("7763", bare_msg), ("#7763", bare_msg), (PR_URL, pr_msg)):
                run_dir = self.temp / f"rejected-{label}-{abs(hash(target))}"
                err = io.StringIO()
                with self.subTest(label=label, target=target), contextlib.redirect_stderr(err):
                    code = entry(["start", target, "--workspace", str(self.repo), "--run-dir", str(run_dir), *extra])
                self.assertEqual(code, 2)
                self.assertEqual(err.getvalue().strip(), f"error: {expected}")
                self.assertFalse(run_dir.exists())

    def test_pr_option_needs_a_ticket_and_a_full_url(self) -> None:
        def args(target: str | None, pr: str | None) -> argparse.Namespace:
            return argparse.Namespace(target=target, pr=pr, cross=False, request_file=None, notes_file=None,
                                      checks_file=None, decisions_file=None, scope_file=None)
        with self.assertRaisesRegex(scheme.SchemeError, "full URL"):
            steps_review.launch(args("UIB-6915", "7798"))
        with self.assertRaisesRegex(scheme.SchemeError, "goes with a ticket target"):
            steps_review.launch(args(None, PR_URL))
        with self.assertRaisesRegex(scheme.SchemeError, "a bare number is a ticket number"):
            steps_review.launch(args("7763", None))
        with self.assertRaisesRegex(scheme.SchemeError, "the target is a ticket"):
            steps_review.launch(args(PR_URL, None))
        self.assertIsNone(steps_review.launch(args("UIB-6915", PR_URL)))


class PreviewWaitTest(unittest.TestCase):
    def _ok(self, data: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(["gh"], 0, json.dumps(data) if not isinstance(data, str) else data, "")

    def test_wait_preview_check_cmd_and_generic_deployment(self) -> None:
        head, comments, polls = "a" * 40, [], [0]
        with tempfile.TemporaryDirectory() as tmp:
            rd = Path(tmp) / "run"; (rd / steps_review.CHECKOUT_DIR).mkdir(parents=True); states = Path(tmp) / "s.json"
            (rd / steps_review.CHECKOUT_DIR / "chk.py").write_text(
                f"import json,os,pathlib\np=pathlib.Path({str(states)!r});s=json.loads(p.read_text());c=s.pop(0);p.write_text(json.dumps(s))\npathlib.Path(os.environ['GITHUB_OUTPUT']).write_text(f'preview_state={{c[0]}}\\npreview_url={{c[1]}}\\n')\n")
            (rd / scheme.RUN_FILE).write_text(yaml.safe_dump({
                "kind": scheme.RUN_KIND, "skill": "review-task", "size": "small", "target": "UIB-77", "workspace": tmp, "vendor": "claude",
                "mode": "interactive", "status": "waiting", "options": {}, "marks": [], "warnings": [],
                "review": {"repo": tmp, "head": head, "pr": 77, "pr_info": {"url": "https://github.com/acme/app/pull/77"}},
            }))
            def fake_gh(cwd: Any, *args: str) -> subprocess.CompletedProcess[str]:
                if args[:2] == ("pr", "view"): return self._ok({"state": "OPEN", "title": "feat: x", "headRefOid": head, "url": "https://github.com/acme/app/pull/77"})
                if args[:2] == ("auth", "token"): return self._ok("tok")
                if args[:2] == ("pr", "comment"): comments.append(args[-1]); return self._ok("")
                if "deployments?sha=" in args[-1]: return self._ok([{"id": 10}, {"id": 11}])
                if "deployments/10/statuses" in args[-1]: return self._ok([{"state": "inactive", "environment_url": "https://dead"}])
                if "deployments/11/statuses" in args[-1]: return self._ok([{"state": "success", "environment_url": "https://live"}])
                polls[0] += 1
                runs = [{"id": 1, "event": "pull_request", "head_sha": head, "status": "completed", "conclusion": "cancelled"}]
                if polls[0] >= 2: runs.insert(0, {"id": 2, "event": "issue_comment", "display_title": "feat: x", "status": "in_progress"})
                return self._ok({"workflow_runs": runs})
            cmd = f"{sys.executable} chk.py"
            with mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(SKILLS)}), mock.patch.object(pr_preview, "_gh_run", side_effect=fake_gh), mock.patch.object(pr_preview, "_preview_sleep"):
                states.write_text(json.dumps([["deleted", ""], ["deleted", ""], ["ready", "https://new"], ["ready", "https://live"], ["failed", ""]]))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = scheme.main("review-task", ["wait-preview", str(rd), "--check-cmd", cmd, "--workflow", "p.yml", "--trigger-comment", "/prev", "--poll-seconds", "1"])
                res = yaml.safe_load(out.getvalue())
                self.assertEqual((code, res["status"], res["url"], res["triggered"], comments), (scheme.EXIT_DONE, "ready", "https://new", True, ["/prev"]))
                self.assertEqual(pr_preview.wait_for_preview(rd / steps_review.CHECKOUT_DIR, 77, check_cmd=cmd, workflow="p.yml", trigger_comment="/prev")["status"], "ready")
                failed = pr_preview.wait_for_preview(rd / steps_review.CHECKOUT_DIR, 77, check_cmd=cmd, trigger_comment="/prev")
                self.assertEqual((failed["status"], failed["fallback"], comments), ("failed", "stand", ["/prev"]))
                self.assertEqual((pr_preview.wait_for_preview(".", 77, workflow="p.yml")["url"],), ("https://live",))

    def test_wait_preview_fails_fast_without_comment_when_pr_closed_or_head_moved(self) -> None:
        h1, h2, comments = "a" * 40, "b" * 40, []
        pr_doc: dict[str, Any] = {"state": "MERGED", "title": "feat: x", "headRefOid": h1, "url": "https://github.com/acme/app/pull/77"}
        def fake_gh(cwd: Any, *args: str) -> subprocess.CompletedProcess[str]:
            if args[:2] == ("pr", "view"):
                fields = set(args[-1].split(","))
                return self._ok({k: v for k, v in pr_doc.items() if k in fields})
            if args[:2] == ("auth", "token"): return self._ok("tok")
            if args[:2] == ("pr", "comment"): comments.append(args[-1]); return self._ok("")
            return self._ok({"workflow_runs": [{"id": 9, "event": "issue_comment", "display_title": "feat: x", "status": "in_progress"}]})
        with tempfile.TemporaryDirectory() as tmp:
            chk = Path(tmp) / "chk.py"
            chk.write_text(f"import os,pathlib\npathlib.Path(os.environ['GITHUB_OUTPUT']).write_text('preview_state=stale\\nhead_sha={h2}\\n')\n")
            cmd = f"{sys.executable} chk.py"
            with mock.patch.object(pr_preview, "_gh_run", side_effect=fake_gh), mock.patch.object(pr_preview, "_preview_sleep") as slept:
                closed = pr_preview.wait_for_preview(tmp, 77, head=h1, workflow="p.yml", trigger_comment="/prev")
                pr_doc.update(state="OPEN", headRefOid=h2)
                moved_before = pr_preview.wait_for_preview(tmp, 77, head=h1, workflow="p.yml", trigger_comment="/prev")
                pr_doc["headRefOid"] = h1
                moved_during = pr_preview.wait_for_preview(tmp, 77, head=h1, check_cmd=cmd, workflow="p.yml", trigger_comment="/prev")
        for res in (closed, moved_before, moved_during):
            self.assertEqual((res["status"], res["fallback"], res["triggered"]), ("failed", "stand", False))
        self.assertIn("merged", closed["reason"])
        self.assertIn(h2[:12], moved_before["reason"])
        self.assertIn(h2[:12], moved_during["reason"])
        self.assertEqual(comments, [])
        slept.assert_not_called()

    def test_wait_preview_asks_for_a_new_build_when_the_ready_address_serves_another_change(self) -> None:
        head, comments = "a" * 40, []
        states = [("completed", "success"), ("in_progress", ""), ("completed", "success")]

        def fake_gh(cwd: Any, *args: str) -> subprocess.CompletedProcess[str]:
            if args[:2] == ("pr", "view"):
                return self._ok({"state": "OPEN", "title": "feat: x", "headRefOid": head, "url": "https://github.com/acme/app/pull/77"})
            if args[:2] == ("pr", "comment"):
                comments.append(args[-1])
                return self._ok("")
            if "deployments?sha=" in args[-1]:
                return self._ok([{"id": 11}])
            if "deployments/11/statuses" in args[-1]:
                return self._ok([{"state": "success", "environment_url": "https://live"}])
            number = 1 if not comments else 2
            status, conclusion = states[0] if not comments else states[min(len(slept.mock_calls), 2)]
            return self._ok({"workflow_runs": [{"id": number, "event": "issue_comment", "display_title": "feat: x",
                                                "status": status, "conclusion": conclusion}]})

        with mock.patch.object(pr_preview, "_gh_run", side_effect=fake_gh), mock.patch.object(pr_preview, "_preview_sleep") as slept:
            found = pr_preview.wait_for_preview(".", 77, workflow="p.yml", trigger_comment="/prev", serves_another=True)
        self.assertEqual((found["status"], found["url"], found["triggered"], comments), ("ready", "https://live", True, ["/prev"]))
        self.assertTrue(slept.mock_calls)

    def test_wait_preview_asks_once_more_for_a_build_that_failed_before_and_fails_when_that_one_fails(self) -> None:
        head = "a" * 40
        for last in ("success", "failure"):
            comments: list[str] = []

            def fake_gh(cwd: Any, *args: str) -> subprocess.CompletedProcess[str]:
                if args[:2] == ("pr", "view"):
                    return self._ok({"state": "OPEN", "title": "feat: x", "headRefOid": head, "url": "https://github.com/acme/app/pull/77"})
                if args[:2] == ("pr", "comment"):
                    comments.append(args[-1])
                    return self._ok("")
                rebuilt = bool(comments) and len(slept.mock_calls) >= 2
                if "deployments?sha=" in args[-1]:
                    return self._ok([{"id": 11}])
                if "deployments/11/statuses" in args[-1]:
                    good = rebuilt and last == "success"
                    return self._ok([{"state": "success" if good else "failure", "environment_url": "https://new"}])
                runs = [{"id": 1, "event": "issue_comment", "display_title": "feat: x", "status": "completed", "conclusion": "failure"}]
                if comments:
                    runs.insert(0, {"id": 2, "event": "issue_comment", "display_title": "feat: x",
                                    "status": "completed" if rebuilt else "in_progress", "conclusion": last if rebuilt else ""})
                return self._ok({"workflow_runs": runs})

            with self.subTest(last=last), mock.patch.object(pr_preview, "_gh_run", side_effect=fake_gh), \
                    mock.patch.object(pr_preview, "_preview_sleep") as slept:
                found = pr_preview.wait_for_preview(".", 77, workflow="p.yml", trigger_comment="/prev")
                self.assertEqual((found["status"], found.get("url"), found["triggered"], comments),
                                 ("ready", "https://new", True, ["/prev"]) if last == "success"
                                 else ("failed", None, True, ["/prev"]))

    def test_wait_preview_waits_for_the_state_of_the_build_that_just_ended(self) -> None:
        """The workflow run ends before the preview's own state says so, or between the two readings of one poll."""
        head, build = "a" * 40, 6
        for before, until, serves, expected in (
                (("failure", ""), build + 2, False, ("ready", "https://new")),
                (("success", "https://old"), build, True, ("ready", "https://new")),
                (("failure", ""), 10 ** 6, False, ("failed", None))):
            asked, comments = [0], []

            def fake_gh(cwd: Any, *args: str) -> subprocess.CompletedProcess[str]:
                if args[:2] == ("pr", "view"):
                    return self._ok({"state": "OPEN", "title": "feat: x", "headRefOid": head, "url": "https://github.com/acme/app/pull/77"})
                if args[:2] == ("pr", "comment"):
                    comments.append(args[-1])
                    asked[0] = 0
                    return self._ok("")
                # Every reading is a moment later than the one before it.
                asked[0] += 1
                if "deployments?sha=" in args[-1]:
                    return self._ok([{"id": 11}])
                if "deployments/11/statuses" in args[-1]:
                    state, url = ("success", "https://new") if comments and asked[0] > until else before
                    return self._ok([{"state": state, "environment_url": url}])
                ended = asked[0] >= build
                runs = [{"id": 1, "event": "issue_comment", "display_title": "feat: x", "status": "completed", "conclusion": "failure"}]
                if comments:
                    runs.insert(0, {"id": 2, "event": "issue_comment", "display_title": "feat: x",
                                    "status": "completed" if ended else "in_progress", "conclusion": "success" if ended else ""})
                return self._ok({"workflow_runs": runs})

            with self.subTest(before=before, until=until), mock.patch.object(pr_preview, "_gh_run", side_effect=fake_gh), \
                    mock.patch.object(pr_preview, "_preview_sleep"):
                found = pr_preview.wait_for_preview(".", 77, workflow="p.yml", trigger_comment="/prev", serves_another=serves)
                self.assertEqual(((found["status"], found.get("url")), comments), (expected, ["/prev"]))


if __name__ == "__main__":
    unittest.main()
