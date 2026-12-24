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

    def test_scope_part_strips_base_sha_without_affecting_raw_header_parsing(self) -> None:
        for header in ("Base-SHA: f1f432e3f33d82c3a29adde0c833f6e70f59c200",
                       "**Base-SHA**: f1f432e3f33d82c3a29adde0c833f6e70f59c200",
                       "- Base-SHA: `f1f432e3f33d82c3a29adde0c833f6e70f59c200`"):
            raw = f"{header}\nOwning-modules: back/app\n\n## Goal\nKeep edits.\n"
            with self.subTest(header=header):
                self.assertEqual(wctx.parse_scope_header(raw)["base_sha"], "f1f432e3f33d82c3a29adde0c833f6e70f59c200")
                part = task_context.scope_part(raw)
                self.assertNotIn("f1f432e3f33d82c3a29adde0c833f6e70f59c200", part)
                self.assertNotIn("Base-SHA", part)
                self.assertIn("Owning-modules: back/app", part)
                self.assertIn("Keep edits.", part)

    def test_uib_6868_scope_fixtures_drop_path_hint_lists_and_keep_parts_that_change(self) -> None:
        scope_a2141e = (
            "Base-SHA: d52a4668cfc08412ec9e01aa7b03eba928186b5d\n"
            "Owning-modules: back/projects/bakery front/projects/bakery\n"
            "Fresh-plan-checked: yes\n\n"
            "# UIB-6868 — Scope\n\n"
            "## Changes from previous version\n- Changed: step-level check\n\n"
            "## Goal\nAllow only workflow steps.\n\n"
            "## Requirements\n- R1: reject unknown stepId.\n\n"
            "## Technical approach\n\n"
            "- **Parts that change:**\n"
            "  - Backend (`back/projects/bakery`): step allowlist.\n"
            "  - Не меняются: runtime (`front/projects/oven`).\n"
            "- **Data and migrations:** reuse `release.datasource_usage`.\n"
            "- **Rollout:** single backend + frontend deploy.\n\n"
            "Где начинать (подсказки):\n"
            "1. `back/projects/bakery/src/main/java/com/bakery/project/datasourceusage/UsageModelParserService.java` — parser.\n"
            "2. `back/projects/bakery/src/main/java/com/bakery/datasource/DatasourceService.java` — check.\n"
            "3. `back/projects/bakery/src/main/java/com/bakery/datasource/DatasourceRequestPermissionChecker.java` — deny.\n"
            "4. `front/projects/bakery/src/app/tools/datasource/datasource-request-protection.ts` — copy.\n"
            "5. `agent_runner/steps_review.py:42` — underscore path.\n\n"
            "## Implementation constraints\n- Keep `UserContextHolder.getUser()` unchanged.\n\n"
            "## Changed in its modules since this Scope was written\n"
            "- back/projects/bakery/src/main/java/com/bakery/Old.java\n"
        )
        scope_c2c945 = (
            "# UIB-6868 — Scope\n\n"
            "## Changes from previous version\n- Added: query check.\n\n"
            + "\n".join(f"- detail {i}" for i in range(20)) + "\n"
            "Base-SHA: f1f432e3f33d82c3a29adde0c833f6e70f59c200\n"
            "Owning-modules: back/projects/bakery front/projects/e2e\n\n"
            "## Goal\nAllow only browser actions.\n\n"
            "## Requirements\n- R1: enforce plain lowercase method.\n\n"
            "## Technical approach\n\n"
            "- **Parts that change:**\n"
            "  - `back/projects/bakery`: check browser actions.\n"
            "  - `front/projects/e2e`: update two specs.\n"
            "  - **Не меняются:** strict mode services.\n"
            "- **Contracts:**\n"
            "  - `POST /datasource/{id}/request`: returns 403.\n"
            "- **Rollout:** single backend deploy.\n\n"
            "Ключевые точки в коде:\n"
            "1. `back/projects/bakery/src/main/java/com/bakery/datasource/DatasourceRequestPermissionChecker.java` — auth.\n"
            "2. `back/projects/bakery/src/main/java/com/bakery/project/datasourceusage/UsageModelParserService.java` — parser.\n"
            "3. `back/projects/bakery/src/main/java/com/bakery/user/UserContextHolder.java` — principal.\n\n"
            "## Implementation constraints\n- Never check version <= 64 globally.\n\n"
            "## Changed in its modules since this Scope was written\n"
            "- back/projects/bakery/src/main/java/com/bakery/Recent.java\n"
        )
        for name, fixture, sha, leaked_label, kept_line in (
            ("a2141e", scope_a2141e, "d52a4668cfc08412ec9e01aa7b03eba928186b5d", "Где начинать (подсказки):",
             "Backend (`back/projects/bakery`): step allowlist."),
            ("c2c945", scope_c2c945, "f1f432e3f33d82c3a29adde0c833f6e70f59c200", "Ключевые точки в коде:",
             "`back/projects/bakery`: check browser actions."),
        ):
            with self.subTest(fixture=name):
                blind = task_context.blind_request_text(ticket="UIB-6868", scope=fixture)
                self.assertNotIn(sha, blind)
                self.assertNotIn("Base-SHA", blind)
                self.assertNotIn(leaked_label, blind)
                self.assertNotIn("UsageModelParserService.java", blind)
                self.assertNotIn("Changed in its modules since this Scope was written", blind)
                self.assertIn("**Parts that change:**", blind)
                self.assertIn(kept_line, blind)
                self.assertIn("Implementation constraints", blind)

    def test_plain_solution_label_does_not_swallow_following_unknown_heading(self) -> None:
        scope = "Goal: preserve edits.\n\nSolution:\nUse a row lock.\n\n## Edge cases\n- empty input returns 400\n"
        cleaned = task_context.without_solution(scope)
        self.assertIn("Goal: preserve edits.", cleaned)
        self.assertNotIn("Use a row lock.", cleaned)
        self.assertIn("## Edge cases", cleaned)
        self.assertIn("- empty input returns 400", cleaned)

    def test_path_hint_list_with_underscores_is_dropped(self) -> None:
        scope = (
            "## Goal\nKeep edits.\n\n"
            "## Technical approach\n"
            "- **Parts that change:** backend.\n\n"
            "Где смотреть:\n"
            "- `agent_runner/steps_review.py:42` — review.\n"
            "- `agent_runner/task_context.py` — context.\n"
        )
        cleaned = task_context.without_solution(scope)
        self.assertIn("**Parts that change:** backend.", cleaned)
        self.assertNotIn("Где смотреть:", cleaned)
        self.assertNotIn("steps_review.py", cleaned)
        self.assertNotIn("task_context.py", cleaned)

    def test_blind_request_keeps_comments_and_drops_solution_and_findings_and_keeps_tracker(self) -> None:
        request = (
            "## Description\nKeep the latest edit.\n\n"
            "## Solution\nAdd a mutex in app.py.\n\n"
            "## Comments\n- Ada: requirement from comment must reach approach.\n\n"
            "### Findings\n#### P1 [F1] — Stale finding\n- Where: app.py:2\n"
        )
        blind = task_context.blind_request_text(ticket="ABC-7", request=request)
        self.assertIn("Keep the latest edit.", blind)
        self.assertIn("## Comments", blind)
        self.assertIn("requirement from comment must reach approach.", blind)
        self.assertIn(task_context.BLIND_TICKET_READING, blind)
        self.assertNotIn("Add a mutex in app.py.", blind)
        self.assertNotIn("Stale finding", blind)

    def test_dispatch_solution_without_tracker_strips_blind_ticket_reading(self) -> None:
        import scheme
        root = temp_folder.make(self, "solution-no-tracker-")
        text = root / "approach.md"
        text.write_text("# Solve\n", encoding="utf-8")
        run = scheme.Run(root, {"vendor": "claude", "options": {}}, None, None)
        job = common.Job("reader", "claude", "claude-opus-5-6", "high", "standard", text, tracker=False)
        seen: list[str] = []

        def fake_dispatch(jobs_dir: Path, job: Any, name: str, prompt: str, **kwargs: Any) -> dict[str, Any]:
            seen.append(prompt)
            return {"code": 0, "job": name, "role": "reader", "execution_status": "completed", "output": {"approach": "ok"}}

        req = task_context.blind_request_text(ticket="ABC-7", request="Keep edits.")
        with mock.patch.object(common, "dispatch", side_effect=fake_dispatch):
            task_context.dispatch_solution(run, job, root / "jobs", "approach", req, workspace=str(root))
        self.assertEqual(len(seen), 1)
        self.assertNotIn(task_context.BLIND_TICKET_READING, seen[0])


if __name__ == "__main__":
    unittest.main()
