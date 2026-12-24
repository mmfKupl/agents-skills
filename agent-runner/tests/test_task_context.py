from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import steps_common as common
import task_context
import temp_folder
import workflow_context as wctx

BODY = """{0}Goal{1}
No edit is lost.
{0}Technical approach{1}
**Parts that change**: the server.
### Key places
- app.py
{0}Implementation constraints{1}
- keep the table
"""


class ScopeTest(unittest.TestCase):
    def test_the_solution_sections_go_in_both_forms_a_scope_is_written_in(self) -> None:
        for form in (("## ", ""), ("# ", ""), ("", ":"), ("**", ":**")):
            text = task_context.without_solution(BODY.format(*form))
            with self.subTest(form=form):
                self.assertIn("No edit is lost.", text)
                self.assertIn("- keep the table", text)
                self.assertNotIn("app.py", text)
                self.assertIn("**Parts that change**: the server.", text)

    def test_the_five_points_stay_whole_without_the_places_in_the_code(self) -> None:
        points = ("{0}Parts that change{1} the server adds a check in `check.py`;\n    a line that goes on\n"
                  "    - not changed: the web\n\n    - the job runs later\n"
                  "{0}Data and migrations{1} migrate existing tenants\n{0}Configuration{1} `LIMIT`, 5 when unset\n"
                  "{0}Contracts{1} old clients keep the field\n{0}Rollout{1} server first,\n    then the web\n")
        for label in (("- **", "**:"), ("  - **", "**:"), ("- ", ":"), ("1. ", ":"), ("**", ":**"), ("", ":"), ("### ", "\n\n")):
            for places in ("Key places in the code:\n- app.py\n- lib/save.py\n", "At most these places matter: `app.py`,\n`lib/save.py`.\n",
                           "- **Key places in code:**\n  - `app.py` and\n    `lib/save.py`\n", "**Key places:**\n1. app.py\n2. lib/save.py\n",
                           "### Where to start\n\napp.py\n\nlib/save.py\n", "- Key code locations: app.py, lib/save.py\n"):
                body = points.format(*label)
                for text in (f"{body}\n{places}", f"{places}{body}"):
                    with self.subTest(text=text):
                        left = task_context.without_solution(f"Goal: g\n\nTechnical approach:\n{text}\nOut of scope:\n- the API\n")
                        for line in body.splitlines():
                            self.assertIn(line, left)
                        self.assertIn("- the API", left)
                        self.assertNotIn("app.py", left)
                        self.assertNotIn("save.py", left)

    def test_an_older_label_and_a_step_named_start_stay(self) -> None:
        text = "Technical approach:\n- Data: migrate existing tenants\n- **Rollout**:\n  1. Start in staging\n  2. Places: EU, then US\n"
        self.assertEqual(task_context.without_solution(text), text.strip())

    def test_a_subheading_belongs_to_its_point_and_a_hint_after_a_point_does_not(self) -> None:
        for text, kept in (("### Rollout\n#### Phase 1\ndeploy the API first\n### Key places\n#### Server\napp.py\n", "deploy the API first"),
                           ("- **Rollout**: deploy the API first\nWhere to start: app.py\n", "deploy the API first"),
                           ("**Rollout**:\n- deploy the API first\n\n- **Places in the code**: app.py\n", "deploy the API first"),
                           ("- **Rollout**: deploy the API first\n\n  Places that matter: app.py\n", "deploy the API first")):
            with self.subTest(text=text):
                left = task_context.without_solution(f"## Goal\ng\n## Technical approach\n{text}## Out of scope\n- the API\n")
                self.assertIn(kept, left)
                self.assertIn("- the API", left)
                self.assertNotIn("app.py", left)

    def test_a_scope_is_known_by_its_sections(self) -> None:
        self.assertLessEqual({"goal", "requirements"}, task_context.scope_sections("## Goal\ng\n**Requirements:**\n- r\n"))
        self.assertEqual(task_context.scope_sections("a summary of the Scope"), set())

    def test_a_given_scope_that_is_missing_stops_the_step(self) -> None:
        with self.assertRaises(common.StepFailed):
            task_context.scope_text("/nowhere", "ABC-7", "/nowhere/scope.md")

    def test_the_given_scope_wins_over_a_local_one(self) -> None:
        folder = temp_folder.make(self, "context-test-")
        for name in ("given.md", "local.md"):
            (folder / name).write_text(name, encoding="utf-8")
        with mock.patch.object(wctx, "find_local_scope_file", return_value=folder / "local.md"):
            self.assertEqual(task_context.scope_text("/w", "ABC-7", str(folder / "given.md")), "given.md")
            self.assertEqual(task_context.scope_text("/w", "ABC-7"), "local.md")


class RequestTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.object(wctx, "ticket_record_context", return_value={"available": True, "content": "history"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_ticket_is_read_in_the_tracker_also_with_a_request(self) -> None:
        text = task_context.request_text(ticket="ABC-7", request="r", scope="s", decisions="d", notes="n", judging=True)
        for part in (wctx.TICKET_READING, "<scope>\ns\n</scope>", "## Decisions already taken\n\nd",
                     task_context.YARDSTICK):
            self.assertIn(part, text)
        self.assertNotIn("history", text)

        non_judging = task_context.request_text(ticket="ABC-7", request="r", scope="s", decisions="d", notes="n", judging=False)
        self.assertIn("history", non_judging)
        self.assertNotIn(task_context.YARDSTICK, non_judging)

    def test_only_a_review_is_told_what_to_judge_by(self) -> None:
        self.assertNotIn(task_context.YARDSTICK, task_context.request_text(ticket="ABC-7"))

    def test_the_blind_copy_has_no_history_and_its_own_reading_rule(self) -> None:
        text = task_context.blind_request_text(ticket="ABC-7", request="r", scope="Goal: g\nSolution: t\n")
        self.assertIn(task_context.BLIND_TICKET_READING, text)
        self.assertIn("Goal: g", text)
        for part in (wctx.TICKET_READING, "history", "Solution: t"):
            self.assertNotIn(part, text)


if __name__ == "__main__":
    unittest.main()
