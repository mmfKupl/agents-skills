from __future__ import annotations

import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scheme
import steps_common as common
import temp_folder

SKILL = "fake-task"
MODULE = "fake_scheme_steps"


def scheme_text(steps: list[dict[str, Any]], sizes: list[str] | None = None) -> str:
    return yaml.safe_dump({"skill": SKILL, "sizes": sizes or ["small", "standard"], "steps": steps})


class SchemeCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = temp_folder.make(self, "scheme-test-")
        self.skills = self.temp / "skills"
        (self.skills / SKILL / "steps").mkdir(parents=True)
        for name in ("look", "write", "polish", "read"):
            (self.skills / SKILL / "steps" / f"{name}.md").write_text(f"Do {name}.\n", encoding="utf-8")
        self.calls: list[str] = []
        self.module = types.ModuleType(MODULE)
        self.module.CONDITIONS = {"never": lambda run: False}
        self.module.STEPS = {"prepare": self.prepare, "between": self.between, "ask": self.ask}
        self.module.AGENTS = {"look": self.look}
        self.module.PROG = "agent-fake"
        sys.modules[MODULE] = self.module
        for patcher in (
            mock.patch.dict(scheme.REGISTRY, {SKILL: MODULE}),
            mock.patch.dict(os.environ, {scheme.SKILLS_ENV: str(self.skills)}),
            mock.patch.object(common.projects, "home", return_value=self.temp / "no-home"),
            mock.patch.object(scheme.vendor_routing, "is_vendor_installed", return_value=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, MODULE, None)
        self.addCleanup(scheme._reset_stop_for_tests)

    def prepare(self, run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
        self.calls.append("prepare")
        return {"prepared": True}

    def between(self, run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
        self.calls.append("between")
        return {}

    def ask(self, run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
        raise common.Stop("Which datasource should the report use?")

    def look(self, run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
        self.calls.append(f"look:{job.model}")
        return {}

    def write_scheme(self, steps: list[dict[str, Any]]) -> Path:
        path = self.skills / SKILL / scheme.SCHEME_FILE
        path.write_text(scheme_text(steps), encoding="utf-8")
        return path

    def start(self, steps: list[dict[str, Any]], *, size: str = "standard", headless: bool = False) -> Path:
        self.write_scheme(steps)
        return scheme.create(SKILL, target=None, workspace=str(self.temp), size=size, vendor="claude", ceiling=None,
                             headless=headless, run_dir=str(self.temp / "run"), project=None, options={})

    def drive(self, folder: Path) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scheme.drive(scheme.open_run(folder))
        return code, out.getvalue()

    def records(self, folder: Path) -> dict[str, str]:
        return {path.stem.split("-", 1)[1]: yaml.safe_load(path.read_text())["status"]
                for path in sorted((folder / scheme.STEPS_DIR).glob("*.yaml"))}


class ValidationTest(SchemeCase):
    def refused(self, steps: list[dict[str, Any]], words: str) -> None:
        path = self.write_scheme(steps)
        with self.assertRaises(scheme.SchemeError) as caught:
            scheme.validate(path, self.module)
        self.assertIn(words, str(caught.exception))

    def test_a_valid_scheme_loads(self) -> None:
        self.write_scheme([{"name": "prepare"}, {"name": "write", "chat": True, "artifact": "out.md"}])
        loaded = scheme.load(SKILL)
        self.assertEqual([step.kind for step in loaded.steps], ["python", "chat"])

    def test_a_step_may_take_the_text_of_another_skill(self) -> None:
        shared = self.skills / "other-task" / "steps"
        shared.mkdir(parents=True)
        (shared / "solve.md").write_text("Solve it.\n", encoding="utf-8")
        spec = {"name": "look", "agent": "reader", "sizes": {"standard": {"tier": "T3", "effort": "high"}}}
        self.write_scheme([{**spec, "text": "other-task/steps/solve.md"}])
        loaded = scheme.load(SKILL)
        self.assertEqual(loaded.text(loaded.steps[0]).read_text(), "Solve it.\n")
        self.refused([{**spec, "text": "other-task/steps/absent.md"}], "no text other-task/steps/absent.md")

    def test_errors_name_the_step_and_the_problem(self) -> None:
        tier = {"standard": {"tier": "T3", "effort": "high"}}
        self.refused([{"name": "prepare", "colour": "red"}], "step prepare: unknown key colour")
        self.refused([{"name": "look", "agent": "reader"}], "an agent step needs sizes")
        self.refused([{"name": "look", "agent": "reader", "sizes": {"standard": {"tier": "T4", "effort": "high"}}}],
                     "a stronger tier comes from --tier-ceiling")
        self.refused([{"name": "look", "agent": "reader", "sizes": {"huge": {"tier": "T3", "effort": "high"}}}],
                     "unknown size huge")
        self.refused([{"name": "look", "agent": "nobody", "sizes": tier}], "unknown role nobody")
        self.refused([{"name": "write", "chat": True}], "a chat step needs its artifact")
        self.refused([{"name": "prepare", "when": "sometimes"}], "unknown condition sometimes")
        self.refused([{"name": "missing"}], "no python step function missing")
        self.refused([{"name": "prepare", "parallel_with": "write"}, {"name": "between"},
                      {"name": "write", "chat": True, "artifact": "out.md"}], "parallel_with must name a neighbouring step")
        self.refused([{"name": "absent", "chat": True, "artifact": "out.md"}], "no text steps/absent.md")
        self.refused([{"name": "prepare"}, {"name": "prepare"}], "step names repeat")
        self.refused([{"name": "look", "agent": "implementation-worker", "sizes": tier, "tracker": False}],
                     "tracker: false goes only on a reader step")
        self.refused([{"name": "look", "agent": "reader", "sizes": tier, "tracker": True}],
                     "tracker: false goes only on a reader step")


class LoopTest(SchemeCase):
    def test_a_size_turns_steps_off(self) -> None:
        folder = self.start([{"name": "prepare", "sizes": ["standard"]}, {"name": "between", "unless": "never"},
                            {"name": "look", "agent": "reader", "sizes": {"standard": {"tier": "T3", "effort": "high"}}}],
                           size="small")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(self.records(folder), {"prepare": "skipped", "between": "done", "look": "skipped"})
        self.assertEqual(self.calls, ["between"])

    def test_the_tier_picks_the_model_of_the_run_vendor(self) -> None:
        folder = self.start([{"name": "look", "agent": "reader", "sizes": {"small": {"tier": "T2", "effort": "high"},
                                                                          "standard": {"tier": "T3", "effort": "high"}}}])
        self.drive(folder)
        self.assertEqual(self.calls, ["look:claude-opus-5-6"])

    def test_t4_ceiling_lifts_gemini_xhigh_step_to_carbon_high_while_t3_stays_neon(self) -> None:
        self.assertEqual(common.model_for("gemini", "T3", "xhigh", "T4"), ("gemini-4-carbon", "high"))
        self.assertEqual(common.model_for("claude", "T3", "xhigh", "T4"), ("claude-fable-5-2", "xhigh"))
        self.assertEqual(common.model_for("gemini", "T3", "xhigh", None), ("gemini-4-neon", "xhigh"))
        self.assertEqual(common.model_for("gemini", "T3", "high", "T4"), ("gemini-4-neon", "high"))
        # T3+ runs at its own effort and goes to T4 only when the developer asks for T4.
        self.assertEqual(common.model_for("claude", "T3+", "high", None), ("claude-opus-5-6", "high"))
        self.assertEqual(common.model_for("claude", "T3+", "high", "T4"), ("claude-fable-5-2", "xhigh"))
        self.assertEqual(common.model_for("gemini", "T3+", "high", "T4"), ("gemini-4-carbon", "high"))
        self.assertEqual(common.model_for("claude", "T3+", "high", "T2"), ("claude-sonnet-5-6", "high"))
        self.write_scheme([{"name": "look", "agent": "reader", "sizes": {"standard": {"tier": "T3", "effort": "xhigh"}}}])
        t4_run = scheme.open_run(scheme.create(
            SKILL, target=None, workspace=str(self.temp), size="standard", vendor="gemini", ceiling="T4",
            headless=False, run_dir=str(self.temp / "run-t4"), project=None, options={},
        ))
        t3_run = scheme.open_run(scheme.create(
            SKILL, target=None, workspace=str(self.temp), size="standard", vendor="gemini", ceiling=None,
            headless=False, run_dir=str(self.temp / "run-t3"), project=None, options={},
        ))
        step = t4_run.scheme.steps[0]
        self.assertEqual((t4_run.job(step).model, t4_run.job(step).effort), ("gemini-4-carbon", "high"))
        self.assertEqual((t3_run.job(step).model, t3_run.job(step).effort), ("gemini-4-neon", "xhigh"))
        t4_run.data["lower_models"] = True
        self.assertEqual((t4_run.job(step).model, t4_run.job(step).effort), ("gemini-4-neon", "xhigh"))

    def test_a_launch_sets_the_size_and_the_state_of_its_nested_run(self) -> None:
        self.write_scheme([{"name": "inner", "run": SKILL, "sizes": {"standard": {"size": "standard"}}}])
        folder = scheme.create(SKILL, target=None, workspace=str(self.temp), size="standard", vendor="claude", ceiling=None,
                               headless=True, run_dir=str(self.temp / "outer"), project=None, options={})
        run = scheme.open_run(folder)
        self.module.nested_launches = lambda _run, _step: [
            {"folder": "inner", "vendor": "gemini", "workspace": str(self.temp), "size": "small",
             "data": {"seated": True, "lower_models": True}}]
        with mock.patch.object(scheme, "drive", return_value=scheme.EXIT_DONE):
            scheme._run_nested(run, run.scheme.steps[0])
        child = scheme.open_run(folder / "inner")
        self.assertEqual((child.size, child.data["seated"], child.data["lower_models"]), ("small", True, True))

    def test_the_lower_model_of_a_second_review_never_serves_t1_only(self) -> None:
        self.assertEqual(common.lower_model("claude-opus-5-6"), "claude-sonnet-5-6")
        self.assertIsNone(common.lower_model("claude-sonnet-5-6"))

    def test_a_second_vendor_step_falls_back_to_main_below_reserve_even_when_headless(self) -> None:
        self.write_scheme([{"name": "look", "agent": "reader", "vendor": "second",
                            "sizes": {"standard": {"tier": "T3", "effort": "high"}}}])
        folder = scheme.create(SKILL, target=None, workspace=str(self.temp), size="standard", vendor="gemini",
                               ceiling=None, headless=True, run_dir=str(self.temp / "run-reserve"), project=None,
                               options={})
        with mock.patch.object(common, "below_reserve", side_effect=lambda v, m: {
                "vendor": v, "left": 8.0, "reserve": 15} if v != "gemini" else None), \
                mock.patch.object(scheme.agent_vendors, "home_vendor", return_value="claude"):
            self.drive(folder)
        self.assertEqual(self.calls, ["look:gemini-4-neon"])
        marks = scheme.open_run(folder).data["marks"]
        self.assertTrue(any("look ran on Antigravity" in mark and "under the reserve of 15%" in mark for mark in marks))

    def test_a_vendor_whose_limits_cannot_be_read_gets_no_review(self) -> None:
        self.write_scheme([{"name": "prepare"}])
        run = scheme.open_run(self.start([{"name": "prepare"}]))
        asked: list[str] = []

        def windows(vendor: str, model: str, state: Any = None) -> tuple[Any, bool]:
            asked.append(vendor)
            return (None, False) if vendor == "codex" else ({"name": "seven_day", "left": 80.0}, True)

        with mock.patch.object(common.usage_limits, "vendor_limiting_window", side_effect=windows), \
                mock.patch.object(common.usage_limits, "configured_reserve", return_value=15):
            seats = run.review_seats(2)
        self.assertEqual([seat.vendor for seat in seats], ["gemini", "claude"])
        self.assertIn("the usage limits of Codex could not be read", seats[1].moved)
        self.assertNotIn("claude", asked)
        with mock.patch.object(common.usage_limits, "vendor_limiting_window", side_effect=windows), \
                mock.patch.object(common.usage_limits, "configured_reserve", return_value=0):
            self.assertEqual([seat.vendor for seat in run.review_seats(2)], ["gemini", "codex"])

    def test_a_chat_step_is_done_only_when_its_artifact_exists(self) -> None:
        folder = self.start([{"name": "prepare"}, {"name": "write", "chat": True, "artifact": "out.md"},
                            {"name": "between"}])
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("Do write.", printed)
        self.assertIn(f"Write: {(folder / 'out.md').resolve()}", printed)
        self.assertIn("agent-fake next", printed)
        self.assertEqual(self.records(folder), {"prepare": "done", "write": "waiting"})
        self.assertEqual(wctx_status(folder), "waiting")
        (folder / "out.md").write_text("written\n", encoding="utf-8")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(self.records(folder), {"prepare": "done", "write": "done", "between": "done"})
        self.assertEqual(wctx_status(folder), "completed")

    def test_a_run_resumes_from_its_step_records(self) -> None:
        folder = self.start([{"name": "prepare"}, {"name": "write", "chat": True, "artifact": "out.md"},
                            {"name": "between"}])
        self.drive(folder)
        (folder / "out.md").write_text("written\n", encoding="utf-8")
        self.drive(folder)
        self.assertEqual(self.calls, ["prepare", "between"])

    def test_a_mid_run_skill_edit_keeps_finished_steps_done_and_updates_pending_steps(self) -> None:
        folder = self.start([{"name": "prepare"}, {"name": "look", "agent": "reader", "sizes": {"standard": {"tier": "T3", "effort": "high"}}},
                            {"name": "write", "chat": True, "artifact": "out.md"}, {"name": "between"}], size="small")
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("Do write.", printed)
        self.assertEqual(self.records(folder), {"prepare": "done", "look": "skipped", "write": "waiting"})
        self.assertEqual(self.calls, ["prepare"])
        # Edit step text, edit step spec, and insert an earlier skipped step mid-run.
        (self.skills / SKILL / "steps" / "write.md").write_text("Write v2.\n", encoding="utf-8")
        (self.skills / SKILL / "steps" / "polish.md").write_text("Polish v2.\n", encoding="utf-8")
        self.write_scheme([
            {"name": "ask", "when": "never"},
            {"name": "prepare", "sizes": ["small", "standard"]},
            {"name": "look", "agent": "reader", "sizes": {"small": {"tier": "T2", "effort": "high"}, "standard": {"tier": "T3", "effort": "high"}}},
            {"name": "write", "chat": True, "artifact": "out.md"},
            {"name": "polish", "chat": True, "artifact": "polish.md"},
            {"name": "between"},
        ])
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("Write v2.", printed)
        self.assertIn("Polish v2.", printed)
        self.assertEqual(self.calls, ["prepare"])
        (folder / "out.md").write_text("written\n", encoding="utf-8")
        (folder / "polish.md").write_text("polished\n", encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(self.calls, ["prepare", "between"])
        self.assertEqual(self.records(folder)["look"], "skipped")

    def test_a_stop_files_a_report_with_the_question(self) -> None:
        folder = self.start([{"name": "prepare"}, {"name": "ask"}, {"name": "between"}])
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        data = yaml.safe_load((folder / scheme.RUN_FILE).read_text())
        self.assertEqual(data["status"], "needs_user_input")
        report = (folder / scheme.REPORT_FILE).read_text()
        self.assertIn("### Needs from you\n\nWhich datasource should the report use?", report)
        self.assertEqual(self.records(folder)["ask"], "needs_user_input")

    def test_the_report_of_a_stop_is_not_taken_for_the_report_step(self) -> None:
        (self.skills / SKILL / "steps" / "report.md").write_text("Write the report.\n", encoding="utf-8")
        answered: list[bool] = []
        self.module.STEPS["ask"] = lambda run, step: {} if answered else (_ for _ in ()).throw(common.Stop("Which?"))
        folder = self.start([{"name": "ask"}, {"name": "report", "chat": True, "artifact": scheme.REPORT_FILE}])
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        answered.append(True)
        code, printed = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("Write the report.", printed)
        self.assertEqual(self.records(folder)["report"], "waiting")
        self.assertTrue((folder / "report-needs_user_input.md").is_file())

    def test_next_with_an_answer_hands_it_to_the_rest_of_the_run(self) -> None:
        answered: list[bool] = []
        self.module.STEPS["ask"] = lambda run, step: {} if answered else (_ for _ in ()).throw(common.Stop("Which?"))
        folder = self.start([{"name": "ask"}, {"name": "write", "chat": True, "artifact": "out.md"}])
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        answered.append(True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scheme.main(SKILL, ["next", str(folder), "--answer", "Use the orders table."])
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertIn("Question: Which?\n\nAnswer: Use the orders table.", out.getvalue())
        data = yaml.safe_load((folder / scheme.RUN_FILE).read_text())
        self.assertEqual(data["answers"], [{"question": "Which?", "answer": "Use the orders table."}])

    def test_an_empty_answer_is_refused(self) -> None:
        folder = self.start([{"name": "ask"}])
        self.drive(folder)
        with self.assertRaises(scheme.SchemeError):
            common.answer(scheme.open_run(folder), "  \n")

    def test_chat_decision_is_recorded_rendered_and_checked_apart_from_developer_answers(self) -> None:
        answered: list[bool] = []
        self.module.STEPS["ask"] = lambda run, step: {} if answered else (_ for _ in ()).throw(common.Stop("Which table?"))
        (self.skills / SKILL / "steps" / "report.md").write_text("Write report.\n", encoding="utf-8")
        folder = self.start([{"name": "ask"}, {"name": "report", "chat": True, "artifact": scheme.REPORT_FILE}])
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        # Simulate an old run.yaml answer with no `by` field: treated as developer's.
        run = scheme.open_run(folder)
        run.data["answers"] = [{"question": "Old?", "answer": "Keep old format."}]
        run.save()
        self.assertEqual(common.developer_answer_count(run.data), 1)
        decision_file = self.temp / "decision.txt"
        decision_file.write_text("Use orders table for pre-v17 fallback.\n", encoding="utf-8")
        answered.append(True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scheme.main(SKILL, ["next", str(folder), "--chat-decision-file", str(decision_file)])
        self.assertEqual(code, scheme.EXIT_DONE)
        printed = out.getvalue()
        self.assertIn("## The developer's answers", printed)
        self.assertIn("Answer: Keep old format.", printed)
        self.assertIn("## Decisions taken by the chat without asking the developer", printed)
        self.assertIn("Decision: Use orders table for pre-v17 fallback.", printed)
        self.assertIn("Decided without you: Use orders table for pre-v17 fallback.", printed)
        data = yaml.safe_load((folder / scheme.RUN_FILE).read_text(encoding="utf-8"))
        self.assertEqual(data["answers"][1]["by"], common.ANSWER_BY_CHAT)
        self.assertEqual(common.developer_answer_count(data), 1)
        # Report without Decided without you is refused.
        (folder / scheme.REPORT_FILE).write_text("### Needs from you\n\nnone\n", encoding="utf-8")
        _, refused = self.drive(folder)
        self.assertIn("chat decisions", refused)
        # Report with Decided without you passes and carries the banner.
        (folder / scheme.REPORT_FILE).write_text(
            "### Needs from you\n\n- Decided without you: Use orders table for pre-v17 fallback.\n", encoding="utf-8")
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        final_report = (folder / scheme.REPORT_FILE).read_text(encoding="utf-8")
        self.assertTrue(final_report.startswith("> Decided without you: Use orders table for pre-v17 fallback."))

    def test_report_check_requires_every_chat_decision_and_marks_are_not_silently_cut(self) -> None:
        (self.skills / SKILL / "steps" / "report.md").write_text("Write report.\n", encoding="utf-8")
        folder = self.start([{"name": "report", "chat": True, "artifact": scheme.REPORT_FILE}])
        long_text = "Repaired missing tool file " + ("x" * 260) + " tail-marker"
        run = scheme.open_run(folder)
        for text in ("First small choice.", "Second small choice.", long_text):
            common.answer(run, text, by=common.ANSWER_BY_CHAT)
        marks = common.chat_decision_marks(scheme.open_run(folder).data)
        self.assertEqual(len(marks), 3)
        self.assertIn("tail-marker", marks[2])
        # Listing only 1 of 3 decisions is refused.
        (folder / scheme.REPORT_FILE).write_text(
            "### Needs from you\n\n- Decided without you: First small choice.\n", encoding="utf-8")
        _, refused = self.drive(folder)
        self.assertIn("lists 1 of 3 chat decisions", refused)
        # Listing all 3 distinct decisions passes.
        (folder / scheme.REPORT_FILE).write_text(
            "### Needs from you\n\n"
            "- Decided without you: First small choice.\n"
            "- Decided without you: Second small choice.\n"
            f"- Decided without you: {long_text}\n",
            encoding="utf-8",
        )
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        final_report = (folder / scheme.REPORT_FILE).read_text(encoding="utf-8")
        self.assertIn("tail-marker", final_report)

    def test_stop_report_lists_chat_decisions_in_banner_and_needs_from_you(self) -> None:
        self.module.STEPS["ask"] = lambda run, step: (_ for _ in ()).throw(common.Stop("Still stuck?"))
        folder = self.start([{"name": "ask"}])
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
        with contextlib.redirect_stdout(io.StringIO()):
            code = scheme.main(SKILL, ["next", str(folder), "--chat-decision", "Repaired missing tool file."])
        self.assertEqual(code, scheme.EXIT_STOP)
        report = (folder / scheme.REPORT_FILE).read_text(encoding="utf-8")
        self.assertIn("> Decided without you: Repaired missing tool file.", report)
        needs = report.partition("### Needs from you")[2].partition("\n### ")[0]
        self.assertIn("Decided without you: Repaired missing tool file.", needs)

    def test_a_question_from_the_chat_stops_the_run(self) -> None:
        folder = self.start([{"name": "write", "chat": True, "artifact": "out.md"}])
        self.drive(folder)
        (folder / scheme.QUESTION_FILE).write_text("Keep the old endpoint?\n", encoding="utf-8")
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_STOP)
        self.assertIn("Keep the old endpoint?", (folder / scheme.REPORT_FILE).read_text())

    def test_a_failed_step_fails_the_run_with_its_reason(self) -> None:
        self.module.STEPS["between"] = lambda run, step: (_ for _ in ()).throw(common.StepFailed("no diff"))
        folder = self.start([{"name": "between"}])
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_FAILED)
        self.assertIn("no diff", (folder / scheme.REPORT_FILE).read_text())

    def test_parallel_steps_run_together(self) -> None:
        folder = self.start([{"name": "prepare", "parallel_with": "between"}, {"name": "between"}])
        self.drive(folder)
        self.assertEqual(sorted(self.calls), ["between", "prepare"])
        self.assertEqual(self.records(folder), {"prepare": "done", "between": "done"})

    def test_a_parallel_step_that_ended_stays_done_when_its_partner_stops(self) -> None:
        answered: list[bool] = []
        self.module.STEPS["ask"] = lambda run, step: {} if answered else (_ for _ in ()).throw(common.Stop("Which?"))
        for steps in ([{"name": "prepare", "parallel_with": "ask"}, {"name": "ask"}],
                      [{"name": "ask", "parallel_with": "prepare"}, {"name": "prepare"}]):
            with self.subTest(first=steps[0]["name"]):
                self.calls.clear()
                answered.clear()
                self.write_scheme(steps)
                folder = scheme.create(SKILL, target=None, workspace=str(self.temp), size="standard", vendor="claude",
                                       ceiling=None, headless=False, run_dir=str(self.temp / steps[0]["name"]),
                                       project=None, options={})
                self.assertEqual(self.drive(folder)[0], scheme.EXIT_STOP)
                self.assertEqual(self.records(folder), {"prepare": "done", "ask": "needs_user_input"})
                answered.append(True)
                self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
                self.assertEqual(self.calls, ["prepare"])
                self.assertEqual(self.records(folder), {"prepare": "done", "ask": "done"})

    def test_a_parallel_step_that_ended_stays_done_when_its_partner_fails(self) -> None:
        self.module.STEPS["between"] = lambda run, step: (_ for _ in ()).throw(common.StepFailed("no diff"))
        folder = self.start([{"name": "prepare", "parallel_with": "between"}, {"name": "between"}])
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_FAILED)
        self.assertEqual(self.records(folder), {"prepare": "done", "between": "failed"})

    def test_keyboard_interrupt_marks_run_and_active_step_stopped_without_writing_report(self) -> None:
        self.module.STEPS["between"] = lambda run, step: (_ for _ in ()).throw(KeyboardInterrupt())
        folder = self.start([{"name": "prepare"}, {"name": "between"}])
        with mock.patch.object(common, "release_stands") as release:
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_FAILED)
        data = yaml.safe_load((folder / scheme.RUN_FILE).read_text())
        self.assertEqual(data["status"], "stopped")
        self.assertNotIn("pid", data)
        self.assertFalse((folder / scheme.REPORT_FILE).exists())
        self.assertEqual(self.records(folder), {"prepare": "done", "between": "stopped"})
        release.assert_called_once()
        self.assertTrue(scheme.run_dispatch.is_stopping())
        # Resuming with next runs the stopped step cleanly after resetting process-wide stop state.
        scheme._reset_stop_for_tests()
        self.module.STEPS["between"] = self.between
        code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(wctx_status(folder), "completed")

    def test_open_run_reconciles_dead_pid_running_run_to_stopped(self) -> None:
        folder = self.start([{"name": "prepare"}])
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        run_path = folder / scheme.RUN_FILE
        data = yaml.safe_load(run_path.read_text())
        data.update(status="running", pid=dead.pid)
        run_path.write_text(yaml.safe_dump(data), encoding="utf-8")
        (folder / scheme.STEPS_DIR).mkdir(exist_ok=True)
        (folder / scheme.STEPS_DIR / "01-prepare.yaml").write_text(
            yaml.safe_dump({"status": "running", "started": "2026-12-16T00:00:00Z"}), encoding="utf-8")
        with mock.patch.object(common, "release_stands") as release:
            run = scheme.open_run(folder)
        self.assertEqual(run.data["status"], "stopped")
        self.assertNotIn("pid", run.data)
        self.assertEqual(self.records(folder)["prepare"], "stopped")
        release.assert_called_once()

    def test_sigterm_on_scheme_process_kills_child_job_and_marks_run_stopped(self) -> None:
        child_pid_file = self.temp / "child.pid"
        fake_runner = self.temp / "fake-runner.py"
        fake_runner.write_text(
            f"#!{sys.executable}\n"
            "import os, pathlib, sys, time\n"
            f"pathlib.Path({str(child_pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        fake_runner.chmod(0o755)
        driver = self.temp / "run-driver.py"
        runner_root = Path(__file__).resolve().parents[1]
        folder = self.start([{"name": "prepare"}])
        driver.write_text(
            f"import os, pathlib, sys, types\n"
            f"sys.path.insert(0, {str(runner_root)!r})\n"
            f"import run_dispatch, scheme\n"
            f"mod = types.ModuleType({MODULE!r})\n"
            f"prompt = pathlib.Path({str(self.temp / 'p.md')!r})\n"
            f"prompt.write_text('hello\\n', encoding='utf-8')\n"
            f"def step(run, _step):\n"
            f"    run_dispatch.dispatch(role='reader', profile='fast', prompt_file=str(prompt), "
            f"workspace={str(self.temp)!r}, vendor='claude', runner={str(fake_runner)!r})\n"
            f"    return {{}}\n"
            f"mod.STEPS = {{'prepare': step}}\n"
            f"sys.modules[{MODULE!r}] = mod\n"
            f"scheme.REGISTRY[{SKILL!r}] = {MODULE!r}\n"
            f"os.environ[scheme.SKILLS_ENV] = {str(self.skills)!r}\n"
            f"raise SystemExit(scheme.drive(scheme.open_run(pathlib.Path({str(folder)!r}))))\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen([sys.executable, str(driver)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 10.0
            while not child_pid_file.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(child_pid_file.is_file(), f"child never started; stderr={proc.stderr.read() if proc.poll() is not None else ''}")
            child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
            proc.terminate()
            proc.wait(timeout=10)
            self.assertEqual(proc.returncode, scheme.EXIT_FAILED)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            with self.assertRaises(ProcessLookupError):
                os.kill(child_pid, 0)
            data = yaml.safe_load((folder / scheme.RUN_FILE).read_text(encoding="utf-8"))
            self.assertEqual(data["status"], "stopped")
            self.assertNotIn("pid", data)
            self.assertEqual(self.records(folder)["prepare"], "stopped")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()

    def test_sigterm_stops_parallel_nested_runs_without_advancing_to_next_step(self) -> None:
        pids_dir = self.temp / "pids"
        pids_dir.mkdir()
        advanced = self.temp / "advanced"
        fake_runner = self.temp / "fake-runner-nested.py"
        fake_runner.write_text(
            f"#!{sys.executable}\n"
            "import os, pathlib, signal, sys, time\n"
            "signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))\n"
            f"pathlib.Path({str(pids_dir)!r}, f'{{os.getpid()}}.pid').write_text(str(os.getpid()), encoding='utf-8')\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        fake_runner.chmod(0o755)
        self.write_scheme([{"name": "prepare"}, {"name": "between"}])
        parent = scheme.create(SKILL, target=None, workspace=str(self.temp), size="standard", vendor="claude",
                               ceiling=None, headless=True, run_dir=str(self.temp / "parent"), project=None, options={})
        driver = self.temp / "nested-driver.py"
        runner_root = Path(__file__).resolve().parents[1]
        driver.write_text(
            f"import os, pathlib, sys, types\n"
            f"sys.path.insert(0, {str(runner_root)!r})\n"
            f"import run_dispatch, scheme, steps_common as common\n"
            f"mod = types.ModuleType({MODULE!r})\n"
            f"prompt = pathlib.Path({str(self.temp / 'np.md')!r})\n"
            f"prompt.write_text('hello\\n', encoding='utf-8')\n"
            f"def prepare(run, _step):\n"
            f"    if run.dir.name == 'parent':\n"
            f"        common.dispatch_many([\n"
            f"            lambda name=name: scheme.nested(run, {SKILL!r}, 'standard', "
            f"{{'folder': name, 'vendor': 'claude', 'target': None, 'workspace': {str(self.temp)!r}, 'options': {{}}}})\n"
            f"            for name in ('child-a', 'child-b')\n"
            f"        ])\n"
            f"        return {{}}\n"
            f"    run_dispatch.dispatch(role='reader', profile='fast', prompt_file=str(prompt), "
            f"workspace={str(self.temp)!r}, vendor='claude', runner={str(fake_runner)!r})\n"
            f"    return {{}}\n"
            f"def between(run, _step):\n"
            f"    pathlib.Path({str(advanced)!r}).write_text(run.dir.name, encoding='utf-8')\n"
            f"    return {{}}\n"
            f"mod.STEPS = {{'prepare': prepare, 'between': between}}\n"
            f"sys.modules[{MODULE!r}] = mod\n"
            f"scheme.REGISTRY[{SKILL!r}] = {MODULE!r}\n"
            f"os.environ[scheme.SKILLS_ENV] = {str(self.skills)!r}\n"
            f"raise SystemExit(scheme.drive(scheme.open_run(pathlib.Path({str(parent)!r}))))\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen([sys.executable, str(driver)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 10.0
            while len(list(pids_dir.glob("*.pid"))) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            pid_files = sorted(pids_dir.glob("*.pid"))
            self.assertEqual(len(pid_files), 2, f"children did not start; stderr={proc.stderr.read() if proc.poll() is not None else ''}")
            child_pids = [int(p.read_text(encoding="utf-8").strip()) for p in pid_files]
            proc.terminate()
            proc.wait(timeout=10)
            self.assertEqual(proc.returncode, scheme.EXIT_FAILED)
            self.assertFalse(advanced.exists(), "worker thread advanced to the next step after SIGTERM")
            for pid in child_pids:
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
            for run_dir in (parent, parent / "child-a", parent / "child-b"):
                data = yaml.safe_load((run_dir / scheme.RUN_FILE).read_text(encoding="utf-8"))
                self.assertEqual(data["status"], "stopped", run_dir)
                self.assertEqual(self.records(run_dir)["prepare"], "stopped", run_dir)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()

    def test_second_signal_during_pool_shutdown_does_not_abort_or_let_workers_advance(self) -> None:
        pids_dir = self.temp / "pids-second"
        pids_dir.mkdir()
        termed_dir = self.temp / "termed"
        termed_dir.mkdir()
        advanced = self.temp / "advanced-second"
        fake_runner = self.temp / "fake-runner-slow-stop.py"
        fake_runner.write_text(
            f"#!{sys.executable}\n"
            "import os, pathlib, signal, sys, time\n"
            "def on_term(_s, _f):\n"
            f"    pathlib.Path({str(termed_dir)!r}, f'{{os.getpid()}}.term').write_text('1', encoding='utf-8')\n"
            "    time.sleep(0.5)\n"
            "    sys.exit(0)\n"
            "signal.signal(signal.SIGTERM, on_term)\n"
            f"pathlib.Path({str(pids_dir)!r}, f'{{os.getpid()}}.pid').write_text(str(os.getpid()), encoding='utf-8')\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        fake_runner.chmod(0o755)
        self.write_scheme([{"name": "prepare"}, {"name": "between"}])
        parent = scheme.create(SKILL, target=None, workspace=str(self.temp), size="standard", vendor="claude",
                               ceiling=None, headless=True, run_dir=str(self.temp / "parent-second"), project=None,
                               options={})
        driver = self.temp / "nested-second-driver.py"
        runner_root = Path(__file__).resolve().parents[1]
        driver.write_text(
            f"import os, pathlib, sys, types\n"
            f"sys.path.insert(0, {str(runner_root)!r})\n"
            f"import run_dispatch, scheme, steps_common as common\n"
            f"mod = types.ModuleType({MODULE!r})\n"
            f"prompt = pathlib.Path({str(self.temp / 'np2.md')!r})\n"
            f"prompt.write_text('hello\\n', encoding='utf-8')\n"
            f"def prepare(run, _step):\n"
            f"    if run.dir.name == 'parent-second':\n"
            f"        common.dispatch_many([\n"
            f"            lambda name=name: scheme.nested(run, {SKILL!r}, 'standard', "
            f"{{'folder': name, 'vendor': 'claude', 'target': None, 'workspace': {str(self.temp)!r}, 'options': {{}}}})\n"
            f"            for name in ('child-a', 'child-b')\n"
            f"        ])\n"
            f"        return {{}}\n"
            f"    run_dispatch.dispatch(role='reader', profile='fast', prompt_file=str(prompt), "
            f"workspace={str(self.temp)!r}, vendor='claude', runner={str(fake_runner)!r})\n"
            f"    return {{}}\n"
            f"def between(run, _step):\n"
            f"    pathlib.Path({str(advanced)!r}).write_text(run.dir.name, encoding='utf-8')\n"
            f"    return {{}}\n"
            f"mod.STEPS = {{'prepare': prepare, 'between': between}}\n"
            f"sys.modules[{MODULE!r}] = mod\n"
            f"scheme.REGISTRY[{SKILL!r}] = {MODULE!r}\n"
            f"os.environ[scheme.SKILLS_ENV] = {str(self.skills)!r}\n"
            f"raise SystemExit(scheme.drive(scheme.open_run(pathlib.Path({str(parent)!r}))))\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen([sys.executable, str(driver)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 10.0
            while len(list(pids_dir.glob("*.pid"))) < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            pid_files = sorted(pids_dir.glob("*.pid"))
            self.assertEqual(len(pid_files), 2, f"children did not start; stderr={proc.stderr.read() if proc.poll() is not None else ''}")
            child_pids = [int(p.read_text(encoding="utf-8").strip()) for p in pid_files]
            proc.terminate()
            deadline = time.monotonic() + 5.0
            while not list(termed_dir.glob("*.term")) and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(list(termed_dir.glob("*.term")), "children never received first SIGTERM")
            # Send duplicate signals while ThreadPoolExecutor.__exit__ is waiting for worker threads.
            proc.terminate()
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=10)
            self.assertEqual(proc.returncode, scheme.EXIT_FAILED)
            self.assertFalse(advanced.exists(), "worker thread advanced to next step after duplicate signal")
            for pid in child_pids:
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
            for run_dir in (parent, parent / "child-a", parent / "child-b"):
                data = yaml.safe_load((run_dir / scheme.RUN_FILE).read_text(encoding="utf-8"))
                self.assertEqual(data["status"], "stopped", run_dir)
                self.assertEqual(self.records(run_dir)["prepare"], "stopped", run_dir)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()

    def test_terminate_active_stops_parallel_non_main_thread_children_without_clearing_stop(self) -> None:
        self.write_scheme([{"name": "prepare"}, {"name": "between"}])
        child_a = scheme.create(SKILL, target=None, workspace=str(self.temp), size="standard", vendor="claude",
                                ceiling=None, headless=True, run_dir=str(self.temp / "child-a"), project=None, options={})
        child_b = scheme.create(SKILL, target=None, workspace=str(self.temp), size="standard", vendor="claude",
                                ceiling=None, headless=True, run_dir=str(self.temp / "child-b"), project=None, options={})
        both_started = threading.Barrier(2, timeout=5.0)
        advanced: list[str] = []

        def prepare(run: scheme.Run, _step: scheme.Step) -> dict[str, Any]:
            both_started.wait()
            if run.dir.name == "child-a":
                scheme.run_dispatch.terminate_active()
                return {}
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if wctx_status(child_a) == "stopped":
                    break
                time.sleep(0.02)
            return {}

        def between(run: scheme.Run, _step: scheme.Step) -> dict[str, Any]:
            advanced.append(run.dir.name)
            return {}

        self.module.STEPS["prepare"] = prepare
        self.module.STEPS["between"] = between
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(scheme._Stopped):
            common.dispatch_many([
                lambda folder=folder: scheme.drive(scheme.open_run(folder))
                for folder in (child_a, child_b)
            ])
        self.assertTrue(scheme.run_dispatch.is_stopping())
        self.assertEqual(advanced, [])
        for folder in (child_a, child_b):
            self.assertEqual(wctx_status(folder), "stopped", folder)
            self.assertEqual(self.records(folder), {"prepare": "stopped"}, folder)
        # Process-wide stop stays set for any later run until explicitly reset in tests.
        later = scheme.create(SKILL, target=None, workspace=str(self.temp), size="standard", vendor="claude",
                              ceiling=None, headless=True, run_dir=str(self.temp / "later"), project=None, options={})
        self.module.STEPS["prepare"] = self.prepare
        self.module.STEPS["between"] = self.between
        code, _ = self.drive(later)
        self.assertEqual(code, scheme.EXIT_FAILED)
        self.assertEqual(wctx_status(later), "stopped")
        self.assertEqual(self.calls, [])
        scheme._reset_stop_for_tests()
        code, _ = self.drive(later)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(self.calls, ["prepare", "between"])


class ChatModelHintTest(SchemeCase):
    def start_from_cli(self, *extra: str) -> str:
        self.write_scheme([{"name": "prepare"}, {"name": "write", "chat": True, "artifact": "out.md"}, {"name": "between"},
                           {"name": "polish", "chat": True, "artifact": "polish.md"}])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            scheme.main(SKILL, ["start", "--workspace", str(self.temp), "--run-dir", str(self.temp / "run"), *extra])
        return out.getvalue()

    def test_the_first_packet_of_an_interactive_run_carries_the_model_hint_once(self) -> None:
        verdict = {"fit": "too_high", "message": "T4 is overkill here, T2 is enough"}
        with mock.patch.object(scheme.vendor_routing, "check_main_model_for_skill", return_value=verdict) as check:
            printed = self.start_from_cli()
            (self.temp / "run" / "out.md").write_text("one\n", encoding="utf-8")
            _, later = self.drive(self.temp / "run")
        check.assert_called_once_with(SKILL, depth=None, has_scope=None)
        packet = printed[printed.index(f"# {SKILL}: write"):]
        self.assertIn("show them this line, ask whether to go on with this model", packet)
        self.assertIn("stop until they answer", packet)
        self.assertIn("> T4 is overkill here, T2 is enough", packet)
        self.assertIn("## Step polish", later)
        self.assertNotIn("T4 is overkill", later)

    def test_the_hint_knows_whether_the_chat_writes_the_scope(self) -> None:
        for writes, known in ((True, False), (False, True)):
            self.module.chat_writes_scope = lambda run, writes=writes: writes
            with mock.patch.object(scheme.vendor_routing, "check_main_model_for_skill", return_value={"fit": "ok"}) as check:
                self.start_from_cli("--run-dir", str(self.temp / f"run-{writes}"))
            check.assert_called_once_with(SKILL, depth=None, has_scope=known)

    def test_a_headless_start_and_a_fitting_model_print_nothing(self) -> None:
        with mock.patch.object(scheme.vendor_routing, "check_main_model_for_skill",
                               return_value={"fit": "too_high", "message": "x"}) as check, \
                mock.patch.object(scheme.run_chat, "start", return_value=(1, "status: failed\nerror: no model here\n")):
            printed = self.start_from_cli("--headless")
        check.assert_not_called()
        self.assertNotIn("show them this line", printed)
        with mock.patch.object(scheme.vendor_routing, "check_main_model_for_skill",
                               return_value={"fit": "ok", "message": None}):
            printed = self.start_from_cli("--run-dir", str(self.temp / "fitting"))
        self.assertIn("## Step write", printed)
        self.assertNotIn("show them this line", printed)


class HeadlessTest(SchemeCase):
    def test_headless_starts_one_chat_and_resumes_it(self) -> None:
        turns: list[str] = []

        def start(**kwargs: Any) -> tuple[int, str]:
            Path(kwargs["run_dir"]).mkdir(parents=True)
            (Path(kwargs["run_dir"]) / "chat.yaml").write_text("session: s1\n", encoding="utf-8")
            turns.append("start")
            (self.temp / "run" / "out.md").write_text("one\n", encoding="utf-8")
            return 0, "status: completed\nvendor: claude\n"

        def resume(**kwargs: Any) -> tuple[int, str]:
            turns.append("resume")
            (self.temp / "run" / "polish.md").write_text("two\n", encoding="utf-8")
            return 0, "status: completed\n"

        folder = self.start([{"name": "write", "chat": True, "artifact": "out.md"}, {"name": "between"},
                            {"name": "polish", "chat": True, "artifact": "polish.md"}], headless=True)
        with mock.patch.object(scheme.run_chat, "start", side_effect=start), \
                mock.patch.object(scheme.run_chat, "resume", side_effect=resume):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(turns, ["start", "resume"])
        self.assertEqual(wctx_status(folder), "completed")

    def test_headless_gives_up_after_the_chat_keeps_failing_validation(self) -> None:
        self.module.VALIDATORS = {"write": lambda run: (_ for _ in ()).throw(ValueError("Findings block missing"))}
        prompts: list[str] = []

        def turn(**kwargs: Any) -> tuple[int, str]:
            Path(kwargs["run_dir"]).mkdir(parents=True, exist_ok=True)
            (Path(kwargs["run_dir"]) / "chat.yaml").write_text("session: s1\n", encoding="utf-8")
            prompts.append(Path(kwargs["prompt_file"]).read_text())
            (self.temp / "run" / "out.md").write_text("draft\n", encoding="utf-8")
            return 0, "status: completed\n"

        folder = self.start([{"name": "write", "chat": True, "artifact": "out.md"}], headless=True)
        with mock.patch.object(scheme.run_chat, "start", side_effect=turn), \
                mock.patch.object(scheme.run_chat, "resume", side_effect=turn):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_FAILED)
        self.assertEqual(len(prompts), scheme.CHAT_TURNS)
        self.assertIn("The last attempt was refused: Findings block missing", prompts[1])

    def test_sigterm_during_headless_chat_saves_stopped_chat_and_next_starts_fresh(self) -> None:
        cli_pid_file = self.temp / "chat-cli.pid"
        fake_cli = self.temp / "fake-chat-cli.py"
        fake_cli.write_text(
            f"#!{sys.executable}\n"
            "import os, pathlib, sys, time\n"
            f"pathlib.Path({str(cli_pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
            "time.sleep(30)\n",
            encoding="utf-8",
        )
        fake_cli.chmod(0o755)
        folder = self.start([{"name": "write", "chat": True, "artifact": "out.md"}], headless=True)
        driver = self.temp / "headless-chat-driver.py"
        runner_root = Path(__file__).resolve().parents[1]
        driver.write_text(
            f"import os, pathlib, sys, types\n"
            f"sys.path.insert(0, {str(runner_root)!r})\n"
            f"import scheme\n"
            f"mod = types.ModuleType({MODULE!r})\n"
            f"sys.modules[{MODULE!r}] = mod\n"
            f"scheme.REGISTRY[{SKILL!r}] = {MODULE!r}\n"
            f"os.environ[scheme.SKILLS_ENV] = {str(self.skills)!r}\n"
            f"os.environ['AGENT_RUNNER_CLAUDE_BIN'] = {str(fake_cli)!r}\n"
            f"raise SystemExit(scheme.drive(scheme.open_run(pathlib.Path({str(folder)!r}))))\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen([sys.executable, str(driver)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 10.0
            while not cli_pid_file.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(
                cli_pid_file.is_file(),
                f"chat CLI never started; stderr={proc.stderr.read() if proc.poll() is not None else ''}",
            )
            cli_pid = int(cli_pid_file.read_text(encoding="utf-8").strip())
            proc.terminate()
            proc.wait(timeout=10)
            self.assertEqual(proc.returncode, scheme.EXIT_FAILED)
            with self.assertRaises(ProcessLookupError):
                os.kill(cli_pid, 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()

        self.assertEqual(wctx_status(folder), "stopped")
        self.assertEqual(self.records(folder), {"write": "stopped"})
        chat_record = yaml.safe_load((folder / scheme.CHAT_DIR / "chat.yaml").read_text(encoding="utf-8"))
        self.assertEqual(chat_record["status"], "stopped")
        self.assertTrue(chat_record.get("finished"))
        self.assertEqual(chat_record["error"], "stopped by SIGTERM")
        self.assertIsNone(chat_record["session"])
        self.assertEqual(chat_record["turns"][-1]["status"], "stopped")
        self.assertTrue(chat_record["turns"][-1].get("finished"))
        self.assertEqual(chat_record["turns"][-1]["error"], "stopped by SIGTERM")

        calls: list[str] = []

        def start(**kwargs: Any) -> tuple[int, str]:
            calls.append("start")
            Path(kwargs["run_dir"]).mkdir(parents=True, exist_ok=True)
            (Path(kwargs["run_dir"]) / "chat.yaml").write_text("session: s-fresh\n", encoding="utf-8")
            (folder / "out.md").write_text("written\n", encoding="utf-8")
            return 0, "status: completed\nvendor: claude\n"

        def resume(**_kwargs: Any) -> tuple[int, str]:
            calls.append("resume")
            raise AssertionError("resume must not be called for a sessionless chat")

        with mock.patch.object(scheme.run_chat, "start", side_effect=start), \
                mock.patch.object(scheme.run_chat, "resume", side_effect=resume):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_DONE)
        self.assertEqual(calls, ["start"])
        self.assertEqual(wctx_status(folder), "completed")
        self.assertTrue((folder / "chat-stopped" / "chat.yaml").is_file())
        self.assertEqual(yaml.safe_load((folder / scheme.CHAT_DIR / "chat.yaml").read_text(encoding="utf-8"))["session"],
                         "s-fresh")

    def test_chat_turn_surfaces_stopped_runner_error_as_stop_not_failed_step(self) -> None:
        folder = self.start([{"name": "write", "chat": True, "artifact": "out.md"}], headless=True)
        real_packet = scheme.packet

        def packet_then_stop(*args: Any, **kwargs: Any) -> str:
            text = real_packet(*args, **kwargs)
            scheme.run_chat.request_stop("SIGTERM")
            scheme.run_dispatch.terminate_active()
            return text

        with mock.patch.object(scheme, "packet", side_effect=packet_then_stop):
            code, _ = self.drive(folder)
        self.assertEqual(code, scheme.EXIT_FAILED)
        self.assertEqual(wctx_status(folder), "stopped")
        self.assertEqual(self.records(folder), {"write": "stopped"})
        self.assertFalse((folder / scheme.REPORT_FILE).exists())
        self.assertFalse((folder / scheme.CHAT_DIR).exists())

        # Direct _chat_turn on both start and resume paths surfaces _Stopped when only run_chat stop is set.
        scheme._reset_stop_for_tests()
        run = scheme.open_run(folder)
        scheme.run_chat.request_stop("SIGTERM")
        with self.assertRaises(scheme._Stopped):
            scheme._chat_turn(run, "start prompt", [], "out.md")
        self.assertFalse((folder / scheme.CHAT_DIR).exists())

        (folder / scheme.CHAT_DIR).mkdir()
        (folder / scheme.CHAT_DIR / "chat.yaml").write_text("kind: agent-chat\nsession: s1\n", encoding="utf-8")
        with self.assertRaises(scheme._Stopped):
            scheme._chat_turn(run, "resume prompt", [], "out.md")

        # Unrelated RunnerError without a stop still fails the step.
        scheme._reset_stop_for_tests()
        with mock.patch.object(scheme.run_chat, "resume", side_effect=scheme.agent_models.RunnerError("missing binary")):
            with self.assertRaisesRegex(common.StepFailed, "the chat did not start: missing binary"):
                scheme._chat_turn(run, "resume prompt", [], "out.md")


class TreeTest(SchemeCase):
    def test_run_tree_and_chat_dirs_find_nested_runs(self) -> None:
        folder = self.start([{"name": "between"}])
        child = folder / "second"
        child.mkdir()
        (child / scheme.RUN_FILE).write_text(yaml.safe_dump({"kind": scheme.RUN_KIND}), encoding="utf-8")
        (child / scheme.CHAT_DIR).mkdir()
        (child / scheme.CHAT_DIR / "chat.yaml").write_text("session: s2\n", encoding="utf-8")
        self.assertEqual(scheme.run_tree(folder), [folder.resolve(), child.resolve()])
        self.assertEqual(scheme.chat_dirs(folder), [child.resolve() / scheme.CHAT_DIR])

    def test_cost_adds_the_jobs_and_turns_of_every_run_in_the_tree(self) -> None:
        folder = self.start([{"name": "between"}])
        child = folder / "second"
        (child / scheme.STEPS_DIR).mkdir(parents=True)
        (child / scheme.RUN_FILE).write_text(yaml.safe_dump({"kind": scheme.RUN_KIND}), encoding="utf-8")
        (folder / scheme.STEPS_DIR).mkdir(exist_ok=True)
        (folder / scheme.STEPS_DIR / "90-review.yaml").write_text(
            yaml.safe_dump({"jobs": [{"cost_usd": 1.25}, {"cost_usd": None}]}), encoding="utf-8")
        (child / scheme.STEPS_DIR / "01-report.yaml").write_text(
            yaml.safe_dump({"turns": [{"cost_usd": 0.5}]}), encoding="utf-8")
        self.assertAlmostEqual(scheme.cost(folder), 1.75)

    def test_stopped_step_keeps_dispatched_jobs_and_retry_preserves_them(self) -> None:
        n = [0]
        def step_jobs(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
            n[0] += 1; common._record_dispatched({"code": 0, "job": f"j{n[0]}", "role": "reader", "execution_status": "completed", "cost_usd": 0.4})
            if n[0] == 1: raise common.Stop("need help")
            return {}
        self.module.STEPS["between"] = step_jobs
        folder = self.start([{"name": "between"}])
        self.assertEqual((self.drive(folder)[0], round(scheme.cost(folder), 2)), (scheme.EXIT_STOP, 0.4))
        self.assertEqual(self.drive(folder)[0], scheme.EXIT_DONE)
        rec = yaml.safe_load((folder / scheme.STEPS_DIR / "01-between.yaml").read_text())
        self.assertEqual(([i["job"] for i in rec["jobs"]], round(scheme.cost(folder), 2)), (["j1", "j2"], 0.8))

    def test_head_sha_hook_and_warnings_packet(self) -> None:
        self.module.head_sha = lambda _run: "deadbeef"
        (self.skills / SKILL / "steps" / "report.md").write_text("Write report.\n")
        folder = self.start([{"name": "prepare"}, {"name": "report", "chat": True, "artifact": scheme.REPORT_FILE}])
        scheme.open_run(folder).warn(["setup failed once"])
        _, printed = self.drive(folder)
        self.assertEqual(yaml.safe_load((folder / scheme.STEPS_DIR / "01-prepare.yaml").read_text())["head_sha"], "deadbeef")
        self.assertIn("- setup failed once", printed)

    def test_stop_command_kills_live_pid_and_records_parent_chat(self) -> None:
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "p1", "ANTIGRAVITY_AGENT": "", "ANTIGRAVITY_CONVERSATION_ID": ""}):
            folder = self.start([{"name": "between"}])
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            run = scheme.open_run(folder); run.data.update(status="running", pid=sleeper.pid); run.save()
            hooks: list[str] = []; self.module.finish = lambda _run, st: hooks.append(st)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(scheme.main(SKILL, ["stop", str(folder)]), scheme.EXIT_DONE)
            sleeper.wait(timeout=5)
            self.assertEqual((run.data["parent_chat"], wctx_status(folder), hooks), ("p1", "stopped", ["stopped"]))
        finally:
            if sleeper.poll() is None: sleeper.kill(); sleeper.wait()


def wctx_status(folder: Path) -> str:
    return yaml.safe_load((folder / scheme.RUN_FILE).read_text())["status"]


if __name__ == "__main__":
    unittest.main()


class VersionTest(SchemeCase):
    def test_a_run_names_the_installed_version_that_started_it_and_its_next_call_goes_there(self) -> None:
        with mock.patch.object(scheme.installed, "version", return_value=self.temp / "versions" / "v1"):
            folder = self.start([{"name": "prepare"}])
        self.assertEqual(yaml.safe_load((folder / scheme.RUN_FILE).read_text())[scheme.VERSION_KEY], "v1")
        for arguments in (["status", str(folder)], ["next", str(folder)]):
            with mock.patch.object(scheme.installed, "continue_in") as moved, contextlib.redirect_stdout(io.StringIO()):
                scheme.main(SKILL, arguments)
            moved.assert_called_once_with("v1", "agent-fake", arguments)
        # The run's version may know a command that this one does not: it takes over before the arguments are read.
        later = ["wait-for-something", "--answer", "a long answer is no path " * 20, str(folder), "--new-option"]
        with mock.patch.object(scheme.installed, "continue_in", side_effect=SystemExit(0)) as moved, self.assertRaises(SystemExit):
            scheme.main(SKILL, later)
        moved.assert_called_once_with("v1", "agent-fake", later)

    def test_a_run_from_a_checkout_names_no_version_and_a_start_moves_nowhere(self) -> None:
        folder = self.start([{"name": "prepare"}])
        self.assertNotIn(scheme.VERSION_KEY, yaml.safe_load((folder / scheme.RUN_FILE).read_text()))
        with mock.patch.object(scheme.installed, "continue_in") as moved, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            scheme.main(SKILL, ["status", str(folder)])
            # A start is a new run, also when it is given the folder of an old one.
            scheme.main(SKILL, ["start", "--workspace", str(self.temp), "--run-dir", str(folder)])
        moved.assert_called_once_with(None, "agent-fake", ["status", str(folder)])


class ArtifactProblemTest(unittest.TestCase):
    def test_unreadable_yaml_is_a_refusal_the_chat_can_fix(self) -> None:
        import steps_develop
        with tempfile.TemporaryDirectory() as tmp:
            decision = Path(tmp) / "decision-1.yaml"
            decision.write_text("decision: wait\nreason: started e2e for test: Can export\n", encoding="utf-8")
            problem = scheme._artifact_problem(decision, steps_develop._check_decision)
            self.assertIsNotNone(problem)
            self.assertIn("not valid YAML", str(problem))
            decision.write_text("decision: wait\nreason: \"started e2e for test: Can export\"\n", encoding="utf-8")
            self.assertIsNone(scheme._artifact_problem(decision, steps_develop._check_decision))
