from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import findings


def claim(title: str, severity: str = "P2", kind: str = "defect") -> dict[str, str]:
    return {
        "kind": kind, "title": title, "severity": severity, "where": "app/save.py:12",
        "what_happens": "saving twice keeps the first value", "why_it_matters": "users lose edits",
        "how_to_check": "save twice and read back", "fix_direction": "write the latest value",
    }


def verdict(name: str, on_base: bool = False) -> dict[str, object]:
    return {"verdict": name, "evidence": f"{name} by a test", "on_base": on_base, "check": "pytest -k save"}


def verified(*pairs: tuple[dict[str, str], dict[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {"claims": []}
    added = findings.add_claims(result, [item for item, _ in pairs], "review")
    for item, (_, value) in zip(added, pairs):
        findings.record_verdict(result, item["id"], value)
    return result


def report(verdict_line: str, body: str, details: str = "none") -> str:
    return f"### Findings\n{body}\n\n---\n\n### Details\n{details}\n\n---\n\n### Verdict\n{verdict_line}\n"


class ClaimsTest(unittest.TestCase):
    def test_ids_continue_across_sources(self) -> None:
        result: dict[str, object] = {"claims": []}
        findings.add_claims(result, [claim("a"), claim("b")], "review")
        added = findings.add_claims(result, [claim("c")], "approach")
        self.assertEqual([item["id"] for item in result["claims"]], ["F1", "F2", "F3"])
        self.assertEqual(added[0]["source"], "approach")

    def test_validation_names_the_claim_and_the_missing_field(self) -> None:
        broken = claim("a")
        del broken["where"]
        with self.assertRaisesRegex(findings.FindingsError, "claim 2 lacks where"):
            findings.validate_claims({"claims": [claim("ok"), broken]})
        with self.assertRaisesRegex(findings.FindingsError, "severity 'P9'"):
            findings.validate_claims({"claims": [claim("a", "P9")]})
        with self.assertRaisesRegex(findings.FindingsError, "no claims list"):
            findings.validate_claims({"claim": []})

    def test_verifier_packet_hides_severity_and_fix(self) -> None:
        result: dict[str, object] = {"claims": []}
        item = findings.add_claims(result, [claim("Second save is lost", "P0")], "review")[0]
        packet = findings.verifier_packet(item)
        self.assertIn("Claim F1: Second save is lost", packet)
        self.assertIn("save twice and read back", packet)
        self.assertNotIn("P0", packet)
        self.assertNotIn("write the latest value", packet)

    def test_a_verdict_needs_a_known_word_and_evidence(self) -> None:
        result: dict[str, object] = {"claims": []}
        findings.add_claims(result, [claim("a")], "review")
        with self.assertRaisesRegex(findings.FindingsError, "verdict must be one of"):
            findings.record_verdict(result, "F1", {"verdict": "maybe", "evidence": "x"})
        with self.assertRaisesRegex(findings.FindingsError, "needs its evidence"):
            findings.record_verdict(result, "F1", {"verdict": "confirmed", "evidence": " "})
        with self.assertRaisesRegex(findings.FindingsError, "no claim F7"):
            findings.record_verdict(result, "F7", verdict("confirmed"))

    def test_save_and_load_round_trip(self) -> None:
        result = verified((claim("a"), verdict("confirmed")))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "findings.yaml"
            self.assertEqual(findings.load(path), {"claims": []})
            findings.save(path, result)
            self.assertEqual(findings.load(path), result)


class ReportTest(unittest.TestCase):
    def test_nothing_renders_while_a_claim_has_no_verdict(self) -> None:
        result: dict[str, object] = {"claims": []}
        findings.add_claims(result, [claim("a"), claim("b")], "review")
        findings.record_verdict(result, "F1", verdict("confirmed"))
        with self.assertRaisesRegex(findings.FindingsError, "no verdict yet for F2"):
            findings.render(result)
        with self.assertRaisesRegex(findings.FindingsError, "no verdict yet for F2"):
            findings.check_report(result, report("ready", "none"))

    def test_render_places_each_claim_by_its_verdict(self) -> None:
        result = verified(
            (claim("New defect", "P1"), verdict("confirmed")),
            (claim("Old defect", "P1"), verdict("confirmed", on_base=True)),
            (claim("Wrong claim"), verdict("did_not_hold_up")),
            (claim("Open question"), verdict("needs_a_decision")),
            (claim("Unchecked"), verdict("could_not_check")),
        )
        text = findings.render(result)
        cards = text.split("### Findings", 1)[1].split("### For", 1)[0]
        self.assertIn("#### P1 [F1] — New defect", cards)
        self.assertIn("- **How it was confirmed** — confirmed by a test (`pytest -k save`)", cards)
        self.assertNotIn("Old defect", cards)
        self.assertTrue(text.rstrip().endswith("Verdict from the verified claims: not ready"))
        for line in ("- [F2] P1 Old defect", "- [F3] P2 Wrong claim", "- [F4] P2 Open question", "- [F5] P2 Unchecked"):
            self.assertIn(line, text)

    def test_ready_word_follows_new_confirmed_defects_only(self) -> None:
        self.assertEqual(findings.ready_word(verified((claim("a", "P3"), verdict("confirmed")))), "ready")
        self.assertEqual(findings.ready_word(verified((claim("a", "P2"), verdict("confirmed")))), "ready after fixes")
        self.assertEqual(findings.ready_word(verified((claim("a", "P0"), verdict("confirmed", on_base=True)))), "ready")
        self.assertEqual(findings.ready_word(verified((claim("a", "P0"), verdict("did_not_hold_up")))), "ready")

    def test_check_report_refuses_a_dropped_card(self) -> None:
        result = verified((claim("Lost save", "P2"), verdict("confirmed")), (claim("Ghost"), verdict("did_not_hold_up")))
        with self.assertRaisesRegex(findings.FindingsError, r"\[F1\] is a confirmed new defect"):
            findings.check_report(result, report("ready after fixes: one P2", "none", "[F2] Ghost was wrong"))
        with self.assertRaisesRegex(findings.FindingsError, r"\[F2\] \(did_not_hold_up\) is missing under ### Details"):
            findings.check_report(result, report("ready after fixes", "#### P2 [F1] — Lost save\n- text, unlike [F2]"))
        findings.check_report(result, report("ready after fixes", "#### P2 [F1] — Потерянное сохранение\n- text",
                                             "- [F2] Призрак: опровергнут"))

    def test_a_confirmed_cut_goes_to_simpler_code_and_not_to_the_verdict(self) -> None:
        result = verified((claim("Inline the one-use helper", "P2", "simpler"), verdict("confirmed")))
        text = findings.render(result)
        self.assertIn("Verdict from the verified claims: ready", text)
        cards = text.split("### Findings", 1)[1].split("### For", 1)[0]
        self.assertNotIn("Inline the one-use helper", cards)
        self.assertIn("app/save.py:12: Inline the one-use helper", text.split("### For Simpler code and tests", 1)[1])
        with self.assertRaisesRegex(findings.FindingsError, r"\[F1\] .* missing under ### Simpler code and tests"):
            findings.check_report(result, report("ready", "none"))
        findings.check_report(result, report("ready", "none") + "\n### Simpler code and tests\n- [F1] Inline the helper\n")

    def test_check_report_finds_a_claim_by_id_priority_and_section(self) -> None:
        result = verified((claim("Lost save", "P1"), verdict("confirmed")), (claim("Which limit"), verdict("needs_a_decision")),
                          (claim("Needs a stand"), verdict("could_not_check")))
        needs = "\n### Needs from you\n1. [F2] Which limit?\n"
        checked = "\n### Not checked\n- [F3] needs a stand\n"
        with self.assertRaisesRegex(findings.FindingsError, r"the card of \[F1\] says P2; the verified claim is P1"):
            findings.check_report(result, report("not ready", "#### P2 [F1] — Сохранение теряется") + needs + checked)
        with self.assertRaisesRegex(findings.FindingsError, r"\[F2\] \(needs_a_decision\) is missing under ### Needs from you"):
            findings.check_report(result, report("not ready", "#### P1 [F1] — x", "[F2]") + checked)
        with self.assertRaisesRegex(findings.FindingsError, r"\[F12\]|\[F3\] \(could_not_check\) is missing"):
            findings.check_report(result, report("not ready", "#### P1 [F1] — x") + needs
                                  + "\n### Not checked\n- F31 is another claim\n")
        findings.check_report(result, report("not ready", "#### **P1** [F1] — Сохранение теряется") + needs + checked)
        old_heading = "\n### Checked and not checked\n- [F3] needs a stand\n"
        findings.check_report(result, report("not ready", "#### P1 [F1] — x") + needs + old_heading)

    def test_a_simplification_claim_tells_the_verifier_to_apply_the_cut(self) -> None:
        result: dict[str, object] = {"claims": []}
        item = findings.add_claims(result, [claim("Inline it", kind="simpler")], "review")[0]
        self.assertIn("apply the cut", findings.verifier_packet(item))
        with self.assertRaisesRegex(findings.FindingsError, "kind 'style'"):
            findings.validate_claims({"claims": [claim("a", kind="style")]})

    def test_check_report_refuses_a_milder_verdict(self) -> None:
        result = verified((claim("Lost save", "P1"), verdict("confirmed")))
        body = "#### P1 [F1] — Lost save\n- text"
        with self.assertRaisesRegex(findings.FindingsError, "milder than `not ready`"):
            findings.check_report(result, report("**ready after fixes**: P1 is small", body))
        with self.assertRaisesRegex(findings.FindingsError, "must start with one of"):
            findings.check_report(result, report("looks fine", body))
        findings.check_report(result, report("not ready: P1", body))
        findings.check_report(result, report("cannot tell: requirement open", body))

    def test_partial_review_forbids_ready_but_allows_stricter_verdicts(self) -> None:
        clean = {"claims": []}
        self.assertEqual(findings.ready_word(clean, partial=True), "cannot tell")
        self.assertTrue(findings.render(clean, partial=True).rstrip().endswith("Verdict from the verified claims: cannot tell"))
        with self.assertRaisesRegex(findings.FindingsError, "cannot be `ready` on a partial review"):
            findings.check_report(clean, report("ready: looks fine", "none"), partial=True)
        for verdict_line in ("cannot tell: partial", "ready after fixes: live check failed", "not ready: live P1"):
            findings.check_report(clean, report(verdict_line, "none"), partial=True)
        with_p2 = verified((claim("Lost save", "P2"), verdict("confirmed")))
        self.assertEqual(findings.ready_word(with_p2, partial=True), "ready after fixes")
        findings.check_report(with_p2, report("ready after fixes", "#### P2 [F1] — Lost save"), partial=True)


class TestClaimsTest(unittest.TestCase):
    def test_a_test_claim_keeps_its_priority_only_when_the_regression_slipped_through(self) -> None:
        shown = {**verdict("confirmed"), "regression_missed": True}
        result = verified((claim("No test catches a dropped save", "P2", "test"), shown),
                          (claim("Save test is weak", "P1", "test"), verdict("confirmed")),
                          (claim("Duplicate test", "P3", "test"), verdict("confirmed")))
        self.assertEqual([item["severity"] for item in result["claims"]], ["P2", "P3", "P3"])
        self.assertEqual(result["claims"][1]["claimed_severity"], "P1")
        self.assertEqual(findings.ready_word(result), "ready after fixes")
        text = findings.render(result)
        tests = text.split("### For Simpler code and tests, Tests", 1)[1].split("### For", 1)[0]
        self.assertIn("- [F1] P2 app/save.py:12: No test catches a dropped save.", tests)
        self.assertIn("asked as P1, the verifier did not show the regression slip through", tests)
        self.assertNotIn("[F", text.split("### For Simpler code and tests, Tests", 1)[0].split("### For", 1)[1])
        findings.record_verdict(result, "F2", shown)
        self.assertEqual(result["claims"][1]["severity"], "P1")
        self.assertNotIn("claimed_severity", result["claims"][1])

    def test_test_claims_belong_under_simpler_code_and_tests(self) -> None:
        result = verified((claim("No test for the empty list", "P3", "test"), verdict("confirmed")),
                          (claim("Retry test is flaky", "P3", "test"), verdict("did_not_hold_up")))
        self.assertEqual(findings.ready_word(result), "ready")
        body = "none\n\n### Simpler code and tests\n- **Tests:** [F1] add one"
        findings.check_report(result, report("ready", body, details="- [F2] dropped"))
        with self.assertRaisesRegex(findings.FindingsError, r"\[F1\].*Simpler code and tests"):
            findings.check_report(result, report("ready", "none", details="- [F1] [F2]"))

    def test_the_verifier_packet_asks_for_the_breaking_change(self) -> None:
        packet = findings.verifier_packet({"id": "F1", **claim("No test catches it", "P2", "test")})
        self.assertIn("regression_missed", packet)
        self.assertNotIn("P2", packet)


class SamePlaceTest(unittest.TestCase):
    def found(self, *items: tuple[dict[str, str], str]) -> dict[str, object]:
        result: dict[str, object] = {"claims": []}
        for item, source in items:
            added = findings.add_claims(result, [item], source)[0]
            findings.record_verdict(result, added["id"], verdict("confirmed"))
        return result

    def at(self, title: str, severity: str, where: str) -> dict[str, str]:
        return {**claim(title, severity), "where": where}

    def test_review_and_approach_at_the_same_place_share_one_card(self) -> None:
        result = self.found((self.at("Search stops early", "P2", "app/search.py:40-48"), "review"),
                            (self.at("Continuation is dropped", "P1", "`app/search.py:44` in continue()"), "approach"),
                            (self.at("Other bug", "P2", "app/other.py:3"), "approach"))
        text = findings.render(result)
        cards = text.split("### Findings", 1)[1].split("### For", 1)[0]
        self.assertEqual(cards.count("#### "), 2)
        self.assertIn("#### P1 [F2] — Continuation is dropped", cards)
        self.assertNotIn("Search stops early\n", cards)
        self.assertIn("- **Also found by** — the review as [F1] P2 `Search stops early`; found by review and approach",
                      cards)
        self.assertIn("#### P2 [F3] — Other bug", cards)
        findings.check_report(result, report("not ready", "#### P1 [F2] — Continuation is dropped\n- also [F1]\n\n"
                                                          "#### P2 [F3] — Other bug"))
        findings.check_report(result, report("not ready", "#### P1 [F2, F1] — Continuation\n\n#### P2 [F3] — Other"))
        with self.assertRaisesRegex(findings.FindingsError, r"\[F2\] and \[F1\] are one confirmed new defect"):
            findings.check_report(result, report("not ready", "#### P2 [F1] — Search stops early\n\n#### P2 [F3] — Other"))
        with self.assertRaisesRegex(findings.FindingsError, "does not name F1"):
            findings.check_report(result, report("not ready", "#### P1 [F2] — Continuation\n\n#### P2 [F3] — Other"))

    def test_distinct_places_and_same_source_claims_keep_their_cards(self) -> None:
        result = self.found((self.at("A", "P2", "app/search.py:10"), "review"),
                            (self.at("B", "P2", "app/search.py:40"), "approach"),
                            (self.at("C", "P2", "app/search.py:10"), "review"),
                            (self.at("D", "P3", "app/search.py"), "approach"))
        self.assertEqual([len(group) for group in findings.defect_groups(result)], [1, 1, 1, 1])
        equal = self.found((self.at("E", "P2", "the retry loop in save()"), "review"),
                           (self.at("F", "P2", "The retry loop  in save()"), "approach"))
        self.assertEqual([[item["id"] for item in group] for group in findings.defect_groups(equal)], [["F1", "F2"]])

    def test_an_approach_claim_that_names_a_review_claim_shares_its_card_wherever_it_points(self) -> None:
        result = self.found((self.at("A", "P2", "app/search.py:10"), "review"),
                            (self.at("B", "P3", "app/search.py:10"), "review"),
                            ({**self.at("A again", "P1", "the loop in search()"), "same_as": "F1"}, "approach"),
                            ({**self.at("Not B", "P2", "app/search.py:10"), "same_as": "F9"}, "approach"))
        self.assertEqual([[item["id"] for item in group] for group in findings.defect_groups(result)],
                         [["F3", "F1"], ["F2"], ["F4"]])

    def test_same_as_is_watch_only_in_schema_and_optional_in_validation(self) -> None:
        checked = findings.validate_claims({"claims": [{**claim("A"), "same_as": " R1 "}, claim("B")]})
        self.assertEqual(checked[0]["same_as"], "R1")
        self.assertNotIn("same_as", checked[1])
        self.assertNotIn("same_as", findings.CLAIMS_SCHEMA["properties"]["claims"]["items"]["properties"])
        watch_props = findings.WATCH_SCHEMA["properties"]["claims"]["items"]["properties"]
        self.assertIn("same_as", watch_props)
        self.assertNotIn("same_as", findings.WATCH_SCHEMA["properties"]["claims"]["items"]["required"])
        packet = findings.verifier_packet({"id": "F2", **checked[0]})
        self.assertNotIn("R1", packet)

    def test_shared_card_does_not_duplicate_identical_confirmation_evidence(self) -> None:
        result = self.found((self.at("A", "P2", "app/search.py:10"), "review"),
                            (self.at("A again", "P2", "app/search.py:10"), "approach"))
        cards = findings.render(result).split("### Findings", 1)[1].split("### For", 1)[0]
        self.assertIn("- **How it was confirmed** — confirmed by a test (`pytest -k save`)\n", cards)
        self.assertNotIn("[F2]: confirmed by a test", cards)

    def test_a_watch_claim_carries_its_moment_and_may_name_no_line(self) -> None:
        schema = findings.WATCH_SCHEMA["properties"]["claims"]["items"]
        self.assertEqual(schema["properties"]["kind"]["enum"], ["defect"])
        self.assertNotIn("media", schema["required"])
        self.assertNotIn("media", findings.CLAIMS_SCHEMA["properties"]["claims"]["items"]["properties"])
        checked = findings.validate_claims({"claims": [{**claim("Badge is missing"), "where": "",
                                                        "media": " evidence/one.webm @ 00:04 "}, claim("B")]})
        self.assertEqual(checked[0]["media"], "evidence/one.webm @ 00:04")
        self.assertNotIn("media", checked[1])
        packet = findings.verifier_packet({"id": "F1", **checked[0]})
        self.assertIn("- Where: no line named\n- Seen in the recording: evidence/one.webm @ 00:04", packet)
        unplaced = self.found((self.at("A", "P2", ""), "review"), (self.at("B", "P2", ""), "watch"))
        self.assertEqual([len(group) for group in findings.defect_groups(unplaced)], [1, 1])

    def test_every_moment_of_the_recording_that_repeats_a_claim_is_on_its_card(self) -> None:
        seen = [({**self.at(title, "P2", ""), "media": f"evidence/one.webm @ {moment}", "same_as": "F1"}, "watch")
                for title, moment in (("No badge on screen", "00:04"), ("No badge after a reload", "00:12"))]
        result = self.found((self.at("Badge is missing", "P2", "app/badge.ts:7"), "review"), *seen)
        self.assertEqual(findings.repeats(result), {"F2": "F1", "F3": "F1"})
        cut = self.found(({**self.at("The helper is used once", "P3", "app/badge.ts:7"), "kind": "simpler"}, "review"), seen[0])
        self.assertEqual(findings.repeats(cut), {})
        findings.share_verdicts(result)
        self.assertEqual([[item["id"] for item in group] for group in findings.defect_groups(result)], [["F1", "F2", "F3"]])
        cards = findings.render(result).split("### Findings", 1)[1].split("### For", 1)[0]
        self.assertEqual(cards.count("####"), 1)
        self.assertIn("seen in the recording at evidence/one.webm @ 00:04; seen in the recording at "
                      "evidence/one.webm @ 00:12", cards)
        self.assertIn("; found by review and watch", cards)

    def test_three_sources_share_one_card_and_a_watch_lead_is_seen_in_the_recording(self) -> None:
        result = self.found((self.at("Badge is missing", "P2", "app/badge.ts:7"), "review"),
                            (self.at("No badge state", "P2", "app/badge.ts:7"), "approach"),
                            ({**self.at("No badge on screen", "P1", ""), "media": "evidence/one.webm @ 00:04",
                              "same_as": "F1"}, "watch"),
                            ({**self.at("Wrong label", "P2", ""), "media": "evidence/one.webm @ 00:09"}, "watch"))
        self.assertEqual([[item["id"] for item in group] for group in findings.defect_groups(result)],
                         [["F3", "F1", "F2"], ["F4"]])
        cards = findings.render(result).split("### Findings", 1)[1].split("### For", 1)[0]
        self.assertIn("; found by review, approach and watch", cards)
        self.assertIn("- **Where and since when** — app/badge.ts:7; new in this change; seen in the recording at "
                      "evidence/one.webm @ 00:04", cards)
        self.assertIn("- **Where and since when** — no line found; seen in the recording at evidence/one.webm @ 00:09",
                      cards)
        with self.assertRaisesRegex(findings.FindingsError, "one confirmed new defect found by review, approach and watch"):
            findings.check_report(result, report("not ready", "#### P2 [F4] — Wrong label"))

    def test_approach_and_watch_share_a_card_without_a_review_claim(self) -> None:
        result = self.found((self.at("Badge is missing", "P2", "app/badge.ts:7"), "review"),
                            (self.at("Label is stale", "P2", "app/label.ts:3"), "approach"),
                            ({**self.at("Old label on screen", "P2", "app/label.ts:3"), "media": "evidence/one.webm @ 00:02"},
                             "watch"))
        self.assertEqual([[item["id"] for item in group] for group in findings.defect_groups(result)],
                         [["F1"], ["F2", "F3"]])


class ProofFieldsTest(unittest.TestCase):
    CLAIM = {"kind": "defect", "title": "t", "severity": "P1", "where": "a.py:1", "what_happens": "w",
             "why_it_matters": "y", "how_to_check": "h", "fix_direction": "f"}

    def test_the_schema_asks_for_the_check_and_the_base(self) -> None:
        for schema in (findings.CLAIMS_SCHEMA, findings.WATCH_SCHEMA):
            self.assertLessEqual(set(findings.PROOF_FIELDS), set(schema["properties"]["claims"]["items"]["required"]))
            self.assertNotIn(findings.NOT_READ, schema["required"])
            self.assertEqual(schema["properties"][findings.NOT_READ], {"type": "array", "items": {"type": "string"}})

    def test_not_read_of_distinguishes_empty_list_from_missing_or_malformed_field(self) -> None:
        self.assertEqual(findings.not_read_of({"claims": [], "not_read": []}), [])
        self.assertEqual(findings.not_read_of({"claims": [], "not_read": ["  ", ""]}), [])
        self.assertEqual(findings.not_read_of({"claims": [], "not_read": [" staging ", "non-default branches"]}),
                         ["staging", "non-default branches"])
        self.assertIsNone(findings.not_read_of({"claims": []}))
        for bad in (None, [], {"not_read": None}, {"not_read": "staging"}, {"not_read": [123]}):
            self.assertIsNone(findings.not_read_of(bad))

    def test_a_defect_that_leaves_them_out_is_kept_and_marked(self) -> None:
        cut = {**self.CLAIM, "kind": "simpler", "title": "cut"}
        claims = findings.validate_claims({"claims": [self.CLAIM, cut]})
        self.assertEqual([item["check_run"] for item in claims], [findings.UNSTATED, ""])
        self.assertEqual(findings.unproven(claims), ["t"])

    def test_the_verifier_sees_them_as_the_reviewers_words(self) -> None:
        full = {**self.CLAIM, "id": "F1", "check_run": "pytest: 1 failed", "base_behaviour": "passes"}
        packet = findings.verifier_packet(full)
        self.assertIn("What the reviewer says it ran: pytest: 1 failed", packet)
        self.assertIn("What the reviewer says about the base revision: passes", packet)
        self.assertNotIn("P1", packet)


class SavedClaimsTest(unittest.TestCase):
    """Claims of real reviews, shortened: as the job saved them, and as its last answer repeats them."""

    def told(self, title: str, where: str, what: str, run: str = findings.UNSTATED, base: str = findings.UNSTATED,
             ) -> dict[str, str]:
        return {**claim(title), "where": where, "what_happens": what, "check_run": run, "base_behaviour": base}

    def steering(self, what: str, run: str, base: str) -> dict[str, str]:
        return self.told('An oversized steering message gets a generic 400 instead of the agreed 413',
                         "front/projects/chat/app/api/module.ts:86", what, run, base)

    # UIB-6709, F2 and F11.
    SAVED_STEERING = (
        "Text over 100,000 characters returns 400 with no code. The earlier version of this PR did that; commit "
        "0d58797afb removed it, together with the 413 handling in chat-api.service.ts:103. The builder itself cannot "
        "reach this with the default settings, so the affected caller is an API client.",
        "project-chat-routes.spec.ts on the head passes with 400; `git show 0d58797afb` shows the 413 branch being removed.",
        "The base returned 400 for steering text over 100,000 characters (hard-coded limit).")
    FINAL_STEERING = (
        "Text over 100,000 characters returns 400 with no code. An earlier version of this PR did that; commit "
        "0d58797afb removed it, together with the 413 handling in chat-api.service.ts:103. The builder cannot reach "
        "this with default settings. The affected callers are API clients.",
        "project-chat-routes.spec.ts passes on the head with 400.",
        "The base returned 400 for steering text over a hard-coded 100,000 characters limit.")

    def test_a_repeated_claim_is_one_in_its_final_words_and_keeps_the_saved_proof(self) -> None:
        saved, final = self.steering(*self.SAVED_STEERING), self.steering(*self.FINAL_STEERING)
        merged = findings.add_saved([final], [saved])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["what_happens"], final["what_happens"])
        self.assertTrue(merged[0]["check_run"].startswith(final["check_run"]))
        self.assertIn("`git show 0d58797afb` shows the 413 branch", merged[0]["check_run"])
        self.assertEqual(merged[0]["base_behaviour"], final["base_behaviour"])
        silent = {**final, "check_run": findings.UNSTATED}
        self.assertEqual(findings.add_saved([silent], [saved])[0]["check_run"], saved["check_run"])

    def test_a_repeated_claim_may_name_other_lines(self) -> None:
        what = "For requests over 300 a minute from one IP the Worker answers 429 and the export stops."
        title = "A group notebook export fails instead of pausing when the per-IP request limit is reached"
        saved = self.told(title, "public/note-export.js:67 with cloudflare/worker.mjs:16,175", what)
        final = self.told(title, "public/note-export.js:66 with cloudflare/worker.mjs:16,181", what)
        self.assertEqual(findings.add_saved([final], [saved]), [final])

    def test_two_failures_at_one_place_both_stay(self) -> None:
        # UIB-6091: one line, two failures. The last answer may repeat either, both, or none.
        where = "emailverification/EmailVerificationService.java:90"
        spam = self.told("One person can be sent far more than five code emails a day", where,
                         "The limits count rows by the whole email string, and the backend accepts two addresses in it.")
        hang = self.told("Sign-up hangs when the SMTP server does not answer", where,
                         "The code email is sent inside the register request, and the mail library waits without limit.")
        self.assertEqual(findings.add_saved([hang], [spam, hang]), [hang, spam])
        self.assertEqual(findings.add_saved([hang], [spam]), [hang, spam])
        # Under one title as well: what happens tells them apart.
        renamed = {**spam, "title": hang["title"]}
        self.assertEqual(findings.add_saved([hang], [renamed]), [hang, renamed])

    def test_a_final_claim_stands_for_one_saved_claim_only(self) -> None:
        def refused(path: str) -> dict[str, str]:
            return self.told("A refused request shows the wrong message", "chat.ts:824",
                             f"When a {path} task is refused by the parallel limit, the chat says it has trouble connecting.")
        paused, resumed = refused("paused"), refused("resumed")
        final = {**resumed, "what_happens": resumed["what_happens"].replace("it has trouble", "there is trouble")}
        self.assertEqual(findings.add_saved([final], [paused, resumed]), [final, paused])
        self.assertEqual(findings.add_saved([final], [paused, paused, final]), [final, paused])

    def test_another_kind_or_another_file_is_another_claim(self) -> None:
        what = "The three settings are parsed by hand although a helper rejects bad values."
        final = self.told("Settings are parsed by hand", "chat/config.ts:132", what)
        for other in ({**final, "kind": "simpler"}, {**final, "where": "chat/env.ts:132"}):
            self.assertEqual(findings.add_saved([final], [other]), [final, other])


if __name__ == "__main__":
    unittest.main()
