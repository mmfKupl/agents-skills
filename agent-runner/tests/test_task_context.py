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

    def test_uib_6868_scope_fixtures_strip_base_sha_and_keep_parts_that_change_and_sub_labels(self) -> None:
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
            "  - Backend:\n"
            "    - `back/projects/bakery/SaveService.java`: must reject a stale version with 409.\n"
            "  - Не меняются: runtime (`front/projects/oven`).\n"
            "- **Data and migrations:** reuse `release.datasource_usage`.\n"
            "- **Rollout:** single backend + frontend deploy.\n\n"
            "Key places in the code:\n"
            "- `back/projects/bakery/HintOnly.java`\n\n"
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
            "## Implementation constraints\n- Never check version <= 64 globally.\n\n"
            "## Changed in its modules since this Scope was written\n"
            "- back/projects/bakery/src/main/java/com/bakery/Recent.java\n"
        )
        for name, fixture, sha, kept_line in (
            ("a2141e", scope_a2141e, "d52a4668cfc08412ec9e01aa7b03eba928186b5d",
             "`back/projects/bakery/SaveService.java`: must reject a stale version with 409."),
            ("c2c945", scope_c2c945, "f1f432e3f33d82c3a29adde0c833f6e70f59c200",
             "`back/projects/bakery`: check browser actions."),
        ):
            with self.subTest(fixture=name):
                blind = task_context.blind_request_text(ticket="UIB-6868", scope=fixture)
                self.assertNotIn(sha, blind)
                self.assertNotIn("Base-SHA", blind)
                self.assertNotIn("HintOnly.java", blind)
                self.assertNotIn("Changes from previous version", blind)
                self.assertIn("**Parts that change:**", blind)
                self.assertIn(kept_line, blind)
                self.assertIn("Implementation constraints", blind)
                self.assertIn("Changed in its modules since this Scope was written", blind)

    def test_plain_solution_label_does_not_swallow_following_unknown_heading(self) -> None:
        scope = "Goal: preserve edits.\n\nSolution:\nUse a row lock.\n\n## Edge cases\n- empty input returns 400\n"
        cleaned = task_context.without_solution(scope)
        self.assertIn("Goal: preserve edits.", cleaned)
        self.assertNotIn("Use a row lock.", cleaned)
        self.assertIn("## Edge cases", cleaned)
        self.assertIn("- empty input returns 400", cleaned)

    def test_blind_request_passes_request_through_without_dropping_requirements(self) -> None:
        cases = [
            ("Solution: use a lock\n\nRequirements:\n- R1: keep order\n- R2: reject stale\n",
             ["- R1: keep order", "- R2: reject stale"]),
            ("Solution must work on Postgres 12: no MERGE statement.\n- R2: keep old ids\n- R3: log failures\n",
             ["Solution must work on Postgres 12: no MERGE statement.", "- R2: keep old ids", "- R3: log failures"]),
            ("# Fix the security audit\n\n## Findings\n- The export must return 403\n\n## Out of scope\n- admin UI\n",
             ["## Findings", "- The export must return 403", "## Out of scope"]),
            ("## Solution requirements\n- must keep old tokens valid\n",
             ["## Solution requirements", "- must keep old tokens valid"]),
        ]
        for request, expected in cases:
            with self.subTest(request=request.splitlines()[0]):
                blind = task_context.blind_request_text(ticket="ABC-7", request=request)
                self.assertIn(task_context.BLIND_TICKET_READING, blind)
                for line in expected:
                    self.assertIn(line, blind)

    def test_without_code_places_keeps_nested_path_lists_and_scope_content_beyond_base_sha(self) -> None:
        scope = (
            "Base-SHA: f1f432e3f33d82c3a29adde0c833f6e70f59c200\n\n"
            "## Goal\nKeep edits.\n\n"
            "## Technical approach\n"
            "- **Parts that change:**\n"
            "  - Backend:\n"
            "    - `back/app/SaveService.java`: must reject a stale version with 409.\n"
            "    - `back/app/SaveController.java`: returns the current version.\n"
            "  - Frontend: show the conflict.\n"
            "- **Contracts:**\n"
            "  - Endpoints:\n"
            "    - `back/app/Api.java`: keeps v1 payload.\n"
            "Must not be touched:\n"
            "- `legacy/export.py`: customers import it.\n\n"
            "Key places in the code:\n"
            "- `back/app/Hint.java`\n\n"
            "## Changed in its modules since this Scope was written\n"
            "- back/app/Old.java\n"
        )
        blind = task_context.blind_request_text(ticket="ABC-7", scope=scope)
        self.assertNotIn("Base-SHA", blind)
        self.assertNotIn("f1f432e3f33d82c3a29adde0c833f6e70f59c200", blind)
        self.assertNotIn("Hint.java", blind)
        for expected in (
            "`back/app/SaveService.java`: must reject a stale version with 409.",
            "`back/app/SaveController.java`: returns the current version.",
            "Frontend: show the conflict.",
            "`back/app/Api.java`: keeps v1 payload.",
            "Must not be touched:",
            "`legacy/export.py`: customers import it.",
            "## Changed in its modules since this Scope was written",
            "- back/app/Old.java",
        ):
            self.assertIn(expected, blind)

    def test_without_bot_blocks_cuts_only_matching_start_end_pairs_and_keeps_surrounding_text(self) -> None:
        body = (
            "## Summary\nChecks every step.\n\n"
            "<!-- suggest-e2e-coverage:start -->\n<details>\n- 46 tests\n</details>\n<!-- suggest-e2e-coverage:end -->\n\n"
            "Middle note stays.\n\n"
            "<!-- preview-hetzner:start -->\nStatus: Deleted\n<!-- preview-hetzner:end -->\n\n"
            "Tail stays.\n"
        )
        cleaned = task_context.without_bot_blocks(body)
        self.assertIn("## Summary\nChecks every step.\n\n", cleaned)
        self.assertIn("\n\nMiddle note stays.\n\n", cleaned)
        self.assertIn("\n\nTail stays.\n", cleaned)
        self.assertNotIn("46 tests", cleaned)
        self.assertNotIn("Status: Deleted", cleaned)
        self.assertIn("suggest-e2e-coverage", cleaned)
        self.assertIn("preview-hetzner", cleaned)
        self.assertIn("read it on the pull request", cleaned)

        unmatched = "Intro.\n<!-- orphan:start -->\nStill part of the description.\n<!-- other:end -->\nEnd."
        self.assertEqual(task_context.without_bot_blocks(unmatched), unmatched)

        mixed = "Keep A.\n<!-- orphan:start -->\nKeep B.\n<!-- bot:start -->\nDrop me.\n<!-- bot:end -->\nKeep C."
        cleaned_mixed = task_context.without_bot_blocks(mixed)
        self.assertIn("Keep A.\n<!-- orphan:start -->\nKeep B.\n", cleaned_mixed)
        self.assertIn("\nKeep C.", cleaned_mixed)
        self.assertNotIn("Drop me.", cleaned_mixed)

    def test_without_bot_blocks_handles_unmatched_same_name_nested_and_inline_markers(self) -> None:
        unmatched_same = (
            "Intro.\n<!-- a:start -->\nHuman text stays.\n<!-- a:start -->\nDrop me.\n<!-- a:end -->\nOutro.\n"
        )
        cleaned = task_context.without_bot_blocks(unmatched_same)
        self.assertEqual(
            cleaned,
            "Intro.\n<!-- a:start -->\nHuman text stays.\n"
            "[bot block `a` omitted; read it on the pull request]\nOutro.\n",
        )

        nested_same = (
            "Intro.\n<!-- a:start -->\nouter head\n<!-- a:start -->\ninner\n<!-- a:end -->\n"
            "outer tail\n<!-- a:end -->\nOutro.\n"
        )
        cleaned_nested = task_context.without_bot_blocks(nested_same)
        self.assertEqual(
            cleaned_nested,
            "Intro.\n[bot block `a` omitted; read it on the pull request]\nOutro.\n",
        )

        quoted_inline = "The bot wraps output in `<!-- a:start -->` and `<!-- a:end -->` comments.\n"
        self.assertEqual(task_context.without_bot_blocks(quoted_inline), quoted_inline)
        quoted_multiline = "Mention `<!-- a:start -->`\nKeep middle.\n`<!-- a:end -->` end.\n"
        self.assertEqual(task_context.without_bot_blocks(quoted_multiline), quoted_multiline)


if __name__ == "__main__":
    unittest.main()
