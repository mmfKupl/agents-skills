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


def report(verdict_line: str, body: str) -> str:
    return f"### Verdict\n{verdict_line}\n\n### Findings\n{body}\n\n### Details\nnone\n"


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
        self.assertIn("#### P1 — New defect", cards)
        self.assertIn("- **How it was confirmed** — confirmed by a test (`pytest -k save`)", cards)
        self.assertNotIn("Old defect", cards)
        self.assertIn("Verdict from the verified claims: not ready", text)
        for title in ("Old defect", "Wrong claim", "Open question", "Unchecked"):
            self.assertIn(title, text)

    def test_ready_word_follows_new_confirmed_defects_only(self) -> None:
        self.assertEqual(findings.ready_word(verified((claim("a", "P3"), verdict("confirmed")))), "ready")
        self.assertEqual(findings.ready_word(verified((claim("a", "P2"), verdict("confirmed")))), "ready after fixes")
        self.assertEqual(findings.ready_word(verified((claim("a", "P0"), verdict("confirmed", on_base=True)))), "ready")
        self.assertEqual(findings.ready_word(verified((claim("a", "P0"), verdict("did_not_hold_up")))), "ready")

    def test_check_report_refuses_a_dropped_card(self) -> None:
        result = verified((claim("Lost save", "P2"), verdict("confirmed")), (claim("Ghost"), verdict("did_not_hold_up")))
        with self.assertRaisesRegex(findings.FindingsError, "F1 is a confirmed new defect"):
            findings.check_report(result, report("ready after fixes: one P2", "none\n\nGhost was wrong"))
        with self.assertRaisesRegex(findings.FindingsError, "F2 .* missing"):
            findings.check_report(result, report("ready after fixes", "#### P2 — Lost save\n- text"))
        findings.check_report(result, report("ready after fixes", "#### P2 — Lost save\n- text\n\nGhost: dropped"))

    def test_a_confirmed_cut_goes_to_simpler_code_and_not_to_the_verdict(self) -> None:
        result = verified((claim("Inline the one-use helper", "P2", "simpler"), verdict("confirmed")))
        text = findings.render(result)
        self.assertIn("Verdict from the verified claims: ready", text)
        cards = text.split("### Findings", 1)[1].split("### For", 1)[0]
        self.assertNotIn("Inline the one-use helper", cards)
        self.assertIn("app/save.py:12: Inline the one-use helper", text.split("### For Simpler code and tests", 1)[1])
        with self.assertRaisesRegex(findings.FindingsError, "F1 .* missing"):
            findings.check_report(result, report("ready", "none"))
        findings.check_report(result, report("ready", "none") + "\n### Simpler code and tests\n- Inline the one-use helper\n")

    def test_a_simplification_claim_tells_the_verifier_to_apply_the_cut(self) -> None:
        result: dict[str, object] = {"claims": []}
        item = findings.add_claims(result, [claim("Inline it", kind="simpler")], "review")[0]
        self.assertIn("apply the cut", findings.verifier_packet(item))
        with self.assertRaisesRegex(findings.FindingsError, "kind 'style'"):
            findings.validate_claims({"claims": [claim("a", kind="style")]})

    def test_check_report_refuses_a_milder_verdict(self) -> None:
        result = verified((claim("Lost save", "P1"), verdict("confirmed")))
        body = "#### P1 — Lost save\n- text"
        with self.assertRaisesRegex(findings.FindingsError, "milder than `not ready`"):
            findings.check_report(result, report("**ready after fixes**: P1 is small", body))
        with self.assertRaisesRegex(findings.FindingsError, "must start with one of"):
            findings.check_report(result, report("looks fine", body))
        findings.check_report(result, report("not ready: P1", body))
        findings.check_report(result, report("cannot tell: requirement open", body))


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
        self.assertIn("#### P1 — Continuation is dropped", cards)
        self.assertNotIn("#### P2 — Search stops early", cards)
        self.assertIn("- **Found by both review and approach** — F2 P1 `Continuation is dropped`, "
                      "F1 P2 `Search stops early`", cards)
        self.assertIn("#### P2 — Other bug", cards)
        findings.check_report(result, report("not ready", "#### P1 — Continuation is dropped\n\n#### P2 — Other bug"))
        with self.assertRaisesRegex(findings.FindingsError, "F2 and F1 are one confirmed new defect"):
            findings.check_report(result, report("not ready", "#### P2 — Search stops early\n\n#### P2 — Other bug"))

    def test_distinct_places_and_same_source_claims_keep_their_cards(self) -> None:
        result = self.found((self.at("A", "P2", "app/search.py:10"), "review"),
                            (self.at("B", "P2", "app/search.py:40"), "approach"),
                            (self.at("C", "P2", "app/search.py:10"), "review"),
                            (self.at("D", "P3", "app/search.py"), "approach"))
        self.assertEqual([len(group) for group in findings.defect_groups(result)], [1, 1, 1, 1])
        equal = self.found((self.at("E", "P2", "the retry loop in save()"), "review"),
                           (self.at("F", "P2", "The retry loop  in save()"), "approach"))
        self.assertEqual([[item["id"] for item in group] for group in findings.defect_groups(equal)], [["F1", "F2"]])


if __name__ == "__main__":
    unittest.main()
