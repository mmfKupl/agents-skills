"""The findings of one review run: claims in, one verdict per claim, the report's blocks out.

Nobody but the verifier drops a claim. This module enforces it: every claim gets an id
and a verifier packet without its severity, a report is refused while any id has no
verdict, and a report that leaves out a verified claim fails validation.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

SEVERITIES = ("P0", "P1", "P2", "P3")
VERDICTS = ("confirmed", "did_not_hold_up", "needs_a_decision", "could_not_check")
KINDS = ("defect", "simpler", "test")
CLAIM_FIELDS = (
    "kind", "title", "severity", "where", "what_happens", "why_it_matters", "how_to_check", "fix_direction",
)
HIDDEN_FROM_VERIFIER = ("severity", "fix_direction")
# A test claim above P3 names a regression that no test catches; it keeps its priority only when the
# verifier made that breaking change and the tests stayed green.
TEST_FLOOR = "P3"
# An approach claim that repeats a review claim names it here, so both share one card.
SAME_AS = "same_as"
READY_WORDS = ("ready", "ready after fixes", "not ready", "cannot tell")
PLACE = re.compile(r"([\w@~+-]*(?:[./][\w@~+-]+)*\.\w+)(?::(\d+)(?:\s*[-–]\s*(\d+))?)?")
# A card's heading: `#### P2 [F1] — title`, its priority first, then the ids it stands for.
CARD = re.compile(r"^#{2,6}\s*[*_`]*(P[0-3])[*_`]*\s*\[([^\]]+)\]", re.M)
# Where a claim that is no new defect goes, by its verdict; the chat may reword it but keeps its id.
SECTION_OF = {"needs_a_decision": "Needs from you", "did_not_hold_up": "Details", "could_not_check": "Checked and not checked"}

_TEXT = {"type": "string"}
CLAIMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["claims"],
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": list(CLAIM_FIELDS),
                "properties": {
                    **{name: _TEXT for name in CLAIM_FIELDS},
                    SAME_AS: _TEXT,
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "severity": {"type": "string", "enum": list(SEVERITIES)},
                },
            },
        },
    },
}
VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "evidence", "on_base", "check"],
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "evidence": _TEXT,
        "on_base": {"type": "boolean"},
        "check": _TEXT,
        "regression_missed": {"type": "boolean"},
    },
}


class FindingsError(ValueError):
    """Raised when claims or verdicts are malformed, or a report would drop a claim."""


def load(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"claims": []}
    value = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(value, dict) or not isinstance(value.get("claims"), list):
        raise FindingsError(f"{path} has no claims list")
    return value


def save(path: Path, findings: dict[str, Any]) -> None:
    path.write_text(yaml.safe_dump(findings, sort_keys=False, allow_unicode=True), encoding="utf-8")


def validate_claims(value: Any) -> list[dict[str, str]]:
    claims = value.get("claims") if isinstance(value, dict) else None
    if not isinstance(claims, list):
        raise FindingsError("the output has no claims list")
    checked: list[dict[str, str]] = []
    for number, claim in enumerate(claims, 1):
        if not isinstance(claim, dict):
            raise FindingsError(f"claim {number} is not a mapping")
        missing = [name for name in CLAIM_FIELDS if not isinstance(claim.get(name), str)]
        if missing:
            raise FindingsError(f"claim {number} lacks {', '.join(missing)}")
        if claim["kind"] not in KINDS:
            raise FindingsError(f"claim {number} has kind {claim['kind']!r}")
        if claim["severity"] not in SEVERITIES:
            raise FindingsError(f"claim {number} has severity {claim['severity']!r}")
        same = claim.get(SAME_AS)
        checked.append({name: claim[name].strip() for name in CLAIM_FIELDS}
                       | ({SAME_AS: same.strip()} if isinstance(same, str) and same.strip() else {}))
    return checked


def add_claims(findings: dict[str, Any], claims: list[dict[str, str]], source: str) -> list[dict[str, Any]]:
    """Give each claim the next free id and add it; return the added claims."""
    taken = [int(claim["id"][1:]) for claim in findings["claims"]]
    start = max(taken, default=0) + 1
    added = [{"id": f"F{start + offset}", "source": source, **claim} for offset, claim in enumerate(claims)]
    findings["claims"].extend(added)
    return added


def verifier_packet(claim: dict[str, Any]) -> str:
    """The claim as the verifier sees it: no severity and no fix, only what to check."""
    shown = {key: value for key, value in claim.items()
             if key in CLAIM_FIELDS and key not in HIDDEN_FROM_VERIFIER}
    return "\n".join([
        f"## Claim {claim['id']}: {shown['title']}",
        *(["- Kind: the change can be smaller; apply the cut in your copy and run the tests"]
          if shown["kind"] == "simpler" else []),
        *(["- Kind: a test is missing or weak; when How to check names a change that would break the code, make it "
           "in your copy and run the tests, and set `regression_missed` to true only when they all still pass"]
          if shown["kind"] == "test" else []),
        f"- Where: {shown['where']}",
        f"- What happens: {shown['what_happens']}",
        f"- What it would break: {shown['why_it_matters']}",
        f"- How to check: {shown['how_to_check']}",
    ]) + "\n"


def record_verdict(findings: dict[str, Any], claim_id: str, value: Any) -> None:
    claim = next((item for item in findings["claims"] if item["id"] == claim_id), None)
    if claim is None:
        raise FindingsError(f"no claim {claim_id}")
    if not isinstance(value, dict) or value.get("verdict") not in VERDICTS:
        raise FindingsError(f"{claim_id}: verdict must be one of {', '.join(VERDICTS)}")
    if not isinstance(value.get("evidence"), str) or not value["evidence"].strip():
        raise FindingsError(f"{claim_id}: a verdict needs its evidence")
    claim["result"] = {
        "verdict": value["verdict"], "evidence": value["evidence"].strip(),
        "on_base": bool(value.get("on_base")), "check": str(value.get("check") or "").strip(),
    }
    if claim["kind"] == "test":
        claim["result"]["regression_missed"] = bool(value.get("regression_missed"))
        _floor_test_claim(claim)


def _floor_test_claim(claim: dict[str, Any]) -> None:
    """A test claim keeps a priority above P3 only when the verifier showed the regression it names slips through."""
    severity = claim.get("claimed_severity", claim["severity"])
    if SEVERITIES.index(severity) >= SEVERITIES.index(TEST_FLOOR) or claim["result"]["regression_missed"]:
        claim["severity"] = severity
        claim.pop("claimed_severity", None)
    else:
        claim["claimed_severity"], claim["severity"] = severity, TEST_FLOOR


def unverified(findings: dict[str, Any]) -> list[str]:
    return [claim["id"] for claim in findings["claims"] if "result" not in claim]


def require_complete(findings: dict[str, Any]) -> None:
    missing = unverified(findings)
    if missing:
        raise FindingsError(f"no verdict yet for {', '.join(missing)}; the report waits for every claim")


def _verdict(claim: dict[str, Any]) -> str:
    return claim["result"]["verdict"]


def _new_defects(findings: dict[str, Any]) -> list[dict[str, Any]]:
    return [claim for claim in findings["claims"] if claim["kind"] == "defect"
            and _verdict(claim) == "confirmed" and not claim["result"]["on_base"]]


def _cuts(findings: dict[str, Any], kind: str = "simpler") -> list[dict[str, Any]]:
    return [claim for claim in findings["claims"] if claim["kind"] == kind and _verdict(claim) == "confirmed"]


def _missed_regressions(findings: dict[str, Any]) -> list[dict[str, Any]]:
    return [claim for claim in _cuts(findings, "test") if not claim["result"]["on_base"]
            and SEVERITIES.index(claim["severity"]) < SEVERITIES.index(TEST_FLOOR)]


def _place(where: str) -> tuple[str, int, int] | None:
    match = next((found for found in PLACE.finditer(where) if found.group(2)), None)
    if not match:
        return None
    start = int(match.group(2))
    return match.group(1).removeprefix("./"), start, int(match.group(3) or start)


def same_place(first: dict[str, Any], second: dict[str, Any]) -> bool:
    if " ".join(first["where"].lower().split()) == " ".join(second["where"].lower().split()):
        return True
    one, two = _place(first["where"]), _place(second["where"])
    return bool(one and two and one[0] == two[0] and one[1] <= two[2] and two[1] <= one[2])


def _twins(claim: dict[str, Any], other: dict[str, Any]) -> bool:
    return other.get(SAME_AS) == claim["id"] if other.get(SAME_AS) else same_place(claim, other)


def defect_groups(findings: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """The confirmed new defects, one card each; a review claim and an approach claim that names it, or that sits
    at the same place, share one card, led by the higher severity."""
    defects = _new_defects(findings)
    paired: dict[str, dict[str, Any]] = {}
    for claim in defects:
        if claim.get("source") != "review":
            continue
        candidates = [other for other in defects if other.get("source") == "approach" and other["id"] not in paired]
        twin = next((other for other in candidates if other.get(SAME_AS) == claim["id"]), None) or next(
            (other for other in candidates if _twins(claim, other)), None)
        if twin:
            paired[claim["id"]], paired[twin["id"]] = twin, claim
    groups: list[list[dict[str, Any]]] = []
    placed: set[str] = set()
    for claim in defects:
        if claim["id"] in placed:
            continue
        group = sorted([claim, *([paired[claim["id"]]] if claim["id"] in paired else [])],
                       key=lambda item: SEVERITIES.index(item["severity"]))
        placed.update(item["id"] for item in group)
        groups.append(group)
    return groups


def heading(claim: dict[str, Any]) -> str:
    return f"#### {claim['severity']} [{claim['id']}] — {claim['title']}"


def _confirmation(claim: dict[str, Any]) -> str:
    result = claim["result"]
    return result["evidence"] + (f" (`{result['check']}`)" if result["check"] else "")


def _card(group: list[dict[str, Any]]) -> str:
    claim, others = group[0], group[1:]
    return "\n".join([
        heading(claim),
        "",
        *([f"- **Also found by** — " + ", ".join(f"the {item['source']} as [{item['id']}] {item['severity']} `{item['title']}`"
                                              for item in others) + "; found by both review and approach"]
          if others else []),
        f"- **What happens** — {claim['what_happens']}",
        f"- **Why it matters** — {claim['why_it_matters']}",
        f"- **Where and since when** — {claim['where']}; new in this change",
        f"- **How it was confirmed** — " + "; ".join(
            [_confirmation(claim), *(f"[{item['id']}]: {_confirmation(item)}" for item in others)]),
        f"- **Fix direction** — {claim['fix_direction']}",
    ])


def _same(claim: dict[str, Any]) -> str:
    return f" (same as [{claim[SAME_AS]}])" if claim.get(SAME_AS) else ""


def _line(claim: dict[str, Any]) -> str:
    return f"- [{claim['id']}] {claim['severity']} {claim['title']}{_same(claim)}: {claim['result']['evidence']}"


def _cut_line(claim: dict[str, Any]) -> str:
    return (f"- [{claim['id']}] {claim['where']}: {claim['title']}{_same(claim)}. {claim['fix_direction']} "
            f"({claim['result']['evidence']})")


def _test_line(claim: dict[str, Any]) -> str:
    lowered = (f"; asked as {claim['claimed_severity']}, the verifier did not show the regression slip through"
               if claim.get("claimed_severity") else "")
    return (f"- [{claim['id']}] {claim['severity']} {claim['where']}: {claim['title']}{_same(claim)}. "
            f"{claim['fix_direction']} ({claim['result']['evidence']}{lowered})")


def ready_word(findings: dict[str, Any]) -> str:
    severities = {claim["severity"] for claim in _new_defects(findings) + _missed_regressions(findings)}
    if severities & {"P0", "P1"}:
        return "not ready"
    if "P2" in severities:
        return "ready after fixes"
    return "ready"


def render(findings: dict[str, Any]) -> str:
    """The blocks of the report that Python owns, for the chat to place as they are."""
    require_complete(findings)
    claims = findings["claims"]

    def where(verdict: str, *, on_base: bool | None = None) -> list[dict[str, Any]]:
        return [claim for claim in claims if _verdict(claim) == verdict
                and not (claim["kind"] != "defect" and verdict == "confirmed")
                and (on_base is None or claim["result"]["on_base"] == on_base)]

    blocks = [
        "### Findings",
        "\n\n".join(_card(group) for group in defect_groups(findings)) or "none",
        "### For Simpler code and tests (confirmed cuts)",
        "\n".join(_cut_line(claim) for claim in _cuts(findings)) or "none",
        "### For Simpler code and tests, Tests (confirmed test gaps)",
        "\n".join(_test_line(claim) for claim in _cuts(findings, "test")) or "none",
        "### For Needs from you (needs_a_decision)",
        "\n".join(_line(claim) for claim in where("needs_a_decision")) or "none",
        "### For Checked and not checked, Not checked (could_not_check)",
        "\n".join(_line(claim) for claim in where("could_not_check")) or "none",
        "### For Details, Older problems (confirmed, already on the base)",
        "\n".join(_line(claim) for claim in where("confirmed", on_base=True)) or "none",
        "### For Details, Dropped claims (did_not_hold_up)",
        "\n".join(_line(claim) for claim in where("did_not_hold_up")) or "none",
        f"Verdict from the verified claims: {ready_word(findings)}",
    ]
    return "\n\n".join(blocks) + "\n"


def _section(report: str, name: str) -> str:
    match = re.search(rf"^###\s+{re.escape(name)}\s*$(.*?)(?=^###\s|\Z)", report, re.M | re.S)
    return match.group(1) if match else ""


def _written_verdict(report: str) -> str | None:
    text = re.sub(r"[*_`]", "", _section(report, "Verdict")).strip().lower()
    return next((word for word in sorted(READY_WORDS, key=len, reverse=True) if text.startswith(word)), None)


def _cards(block: str) -> list[tuple[str, set[str]]]:
    return [(match.group(1), {part.strip() for part in match.group(2).split(",")}) for match in CARD.finditer(block)]


def _names(text: str, claim_id: str) -> bool:
    return re.search(rf"(?<![\w]){re.escape(claim_id)}(?!\d)", text) is not None


def _home(claim: dict[str, Any]) -> str:
    if claim["kind"] != "defect" and _verdict(claim) == "confirmed":
        return "Simpler code and tests"
    if _verdict(claim) == "confirmed":
        return "Details"
    return SECTION_OF[_verdict(claim)]


def check_report(findings: dict[str, Any], report: str) -> None:
    """Refuse a report that drops a verified claim or changes what the verdicts decided. A claim is found by its id,
    its priority and its section, so the chat may write the titles in the developer's language."""
    require_complete(findings)
    problems: list[str] = []
    findings_block = _section(report, "Findings")
    cards = _cards(findings_block)
    defects = _new_defects(findings)
    for group in defect_groups(findings):
        lead = group[0]
        ids = " and ".join(f"[{item['id']}]" for item in group)
        card = next((card for card in cards if lead["id"] in card[1]), None)
        if card is None:
            what = ("is a confirmed new defect" if len(group) == 1
                    else "are one confirmed new defect found by both review and approach")
            problems.append(f"{ids} {what}; its card `#### {lead['severity']} [{lead['id']}] — …` is missing under ### Findings")
        elif card[0] != lead["severity"]:
            problems.append(f"the card of [{lead['id']}] says {card[0]}; the verified claim is {lead['severity']}")
        missing = [item["id"] for item in group[1:] if not _names(findings_block, item["id"])]
        if card is not None and missing:
            problems.append(f"the card of [{lead['id']}] does not name {', '.join(missing)}, found by both")
    for claim in findings["claims"]:
        if claim in defects:
            continue
        home = _home(claim)
        if not _names(_section(report, home), claim["id"]):
            problems.append(f"[{claim['id']}] ({_verdict(claim)}) is missing under ### {home}: `{claim['title']}`")
    written = _written_verdict(report)
    expected = ready_word(findings)
    if written is None:
        problems.append(f"### Verdict must start with one of: {', '.join(READY_WORDS)}")
    elif written != "cannot tell" and READY_WORDS.index(written) < READY_WORDS.index(expected):
        problems.append(f"### Verdict says `{written}`, milder than `{expected}` that the verified claims give")
    if problems:
        raise FindingsError("; ".join(problems))
