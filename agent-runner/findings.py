"""The findings of one review run: claims in, one verdict per claim, the report's blocks out.

Nobody but the verifier drops a claim. This module enforces it: every claim gets an id
and a verifier packet without its severity, a verifier that gets several claims answers
each with its own verdict and evidence, a report is refused while any id has no
verdict, and a report that leaves out a verified claim fails validation.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import yaml

SEVERITIES = ("P0", "P1", "P2", "P3")
VERDICTS = ("confirmed", "did_not_hold_up", "needs_a_decision", "could_not_check")
KINDS = ("defect", "simpler", "test")
CLAIM_FIELDS = (
    "kind", "title", "severity", "where", "what_happens", "why_it_matters", "how_to_check", "fix_direction",
)
# What the reviewer ran for a claim, with its output or why nothing was run, and how the base behaves. A defect
# that leaves one out is kept and says so: a claim is never lost for its form.
PROOF_FIELDS = ("check_run", "base_behaviour")
UNSTATED = "the reviewer did not say"
HIDDEN_FROM_VERIFIER = ("severity", "fix_direction")
# A test claim above P3 names a regression that no test catches; it keeps its priority only when the
# verifier made that breaking change and the tests stayed green.
TEST_FLOOR = "P3"
# From this share of common words on, two claims of one job under one title tell the same failure. In real runs a
# repeated claim shared at least 0.81 and two different claims about one file at most 0.34.
SAME_TOLD = 0.5
# How many claims one verifier job gets, and how many jobs one set of claims: they all start at once, so the jobs are
# no more than run together. Of 16 claims of one real review, 5 were about one file and 9 about one folder.
GROUP_SIZE, MAX_GROUPS = 4, 4
# A watch claim that repeats a review claim names it here, so they share one card.
SAME_AS = "same_as"
# Where a watch claim shows in the recording: `<video file> @ mm:ss`.
MEDIA = "media"
# What a watch claim is about: the change, or the recording itself, which then lacks something or shows something else.
ABOUT = "about"
# What a reader job did not read or run because it ran out of context room.
NOT_READ = "not_read"
READY_WORDS = ("ready", "ready after fixes", "not ready", "cannot tell")
PLACE = re.compile(r"([\w@~+-]*(?:[./][\w@~+-]+)*\.\w+)(?::(\d+)(?:\s*[-–]\s*(\d+))?)?")
# A card's heading: `#### P2 [F1] — title`, its priority first, then the ids it stands for.
CARD = re.compile(r"^#{2,6}\s*[*_`]*(P[0-3])[*_`]*\s*\[([^\]]+)\]", re.M)
# Where a claim that is no new defect goes, by its verdict; the chat may reword it but keeps its id.
SECTION_OF = {"needs_a_decision": "Needs from you", "did_not_hold_up": "Details", "could_not_check": "Not checked"}

_TEXT = {"type": "string"}


def claims_schema(kinds: tuple[str, ...] = KINDS, media: bool = False) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["claims"],
        "properties": {
            "claims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [*CLAIM_FIELDS, *PROOF_FIELDS, *([ABOUT] if media else [])],
                    "properties": {
                        **{name: _TEXT for name in (*CLAIM_FIELDS, *PROOF_FIELDS)},
                        **({SAME_AS: _TEXT, MEDIA: _TEXT,
                            ABOUT: {"type": "string", "enum": ["change", "recording"]}} if media else {}),
                        "kind": {"type": "string", "enum": list(kinds)},
                        "severity": {"type": "string", "enum": list(SEVERITIES)},
                    },
                },
            },
            NOT_READ: {"type": "array", "items": _TEXT},
        },
    }


CLAIMS_SCHEMA = claims_schema()
WATCH_SCHEMA = claims_schema(("defect",), media=True)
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


def _key(claim_id: str) -> str:
    """The claim's id as a property of a job's answer; the vendors take no slash in one."""
    return claim_id.replace("/", ".")


def verdicts_schema(claims: list[dict[str, Any]]) -> dict[str, Any]:
    """The answer of one verifier: a whole verdict for each claim it got, by the claim's id."""
    keys = [_key(claim["id"]) for claim in claims]
    return {"type": "object", "additionalProperties": False, "required": keys,
            "properties": {key: VERDICT_SCHEMA for key in keys}}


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
        optional = {key: claim[key].strip() for key in (SAME_AS, MEDIA, ABOUT)
                    if isinstance(claim.get(key), str) and claim[key].strip()}
        proof = {key: str(claim.get(key) or "").strip() or (UNSTATED if claim["kind"] == "defect" else "")
                 for key in PROOF_FIELDS}
        checked.append({name: claim[name].strip() for name in CLAIM_FIELDS} | proof | optional)
    return checked


def not_read_of(value: Any) -> list[str] | None:
    """What a job says it left unread for lack of context room, or None when the answer lacks a valid field."""
    if not isinstance(value, dict) or NOT_READ not in value:
        return None
    raw = value[NOT_READ]
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        return None
    return [item.strip() for item in raw if item.strip()]


def unproven(claims: list[dict[str, str]]) -> list[str]:
    """The titles of the defects that do not say what was run or how the base behaves."""
    return [claim["title"] for claim in claims
            if claim["kind"] == "defect" and UNSTATED in (claim.get(key) for key in PROOF_FIELDS)]


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def _facts(text: str) -> set[str]:
    """The words of a proof that can carry a fact: numbers and all but the shortest words."""
    return {word for word in _words(text) if len(word) > 3 or any(char.isdigit() for char in word)}


def _files(claim: dict[str, str]) -> set[str]:
    return {match.group(1).removeprefix("./") for match in PLACE.finditer(claim["where"])}


def _likeness(saved: dict[str, str], final: dict[str, str]) -> float:
    """How alike two claims of one job tell what happens, or 0 when they are not the same claim. Of 37 claims that
    real jobs saved and then repeated in other words, 31 kept their title, all of these a file too, and 9 of them named
    other lines, so the lines do not count. A claim with a new title stays apart: a second check costs less than a
    lost failure."""
    if saved["kind"] != final["kind"] or _words(saved["title"]) != _words(final["title"]):
        return 0.0
    here, there = _files(saved), _files(final)
    if here != there and not here & there:
        return 0.0
    told = SequenceMatcher(None, _words(saved["what_happens"]), _words(final["what_happens"]), autojunk=False).ratio()
    return told if told >= SAME_TOLD else 0.0


def _with_saved_proof(final: dict[str, str], saved: dict[str, str]) -> dict[str, str]:
    """The claim in its final words, with what the saved one says was run or seen on the base and the final does not."""
    claim = {**saved, **final}
    for key in PROOF_FIELDS:
        before, after = saved[key], final[key]
        if after in ("", UNSTATED):
            claim[key] = before or after
        elif before != UNSTATED and _facts(before) - _facts(after):
            claim[key] = f"{after} Noted earlier in the review: {before}"
    return claim


def add_saved(claims: list[dict[str, str]], saved: list[dict[str, str]]) -> list[dict[str, str]]:
    """A job's final claims together with those it saved while it worked. A saved claim that the job repeated is one
    with it; each final claim takes at most one, so two failures that share a title and a place both stay."""
    left = [claim for number, claim in enumerate(saved) if claim not in claims and claim not in saved[:number]]
    free = {number for number, claim in enumerate(claims) if claim not in saved}
    pairs = sorted(((_likeness(claim, claims[number]), -number, -place) for place, claim in enumerate(left)
                    for number in free), reverse=True)
    merged, taken = list(claims), set()
    for likeness, number, place in pairs:
        if likeness and -number in free and -place not in taken:
            free.remove(-number)
            taken.add(-place)
            merged[-number] = _with_saved_proof(claims[-number], left[-place])
    return merged + [claim for place, claim in enumerate(left) if place not in taken]


def add_claims(findings: dict[str, Any], claims: list[dict[str, str]], source: str) -> list[dict[str, Any]]:
    """Give each claim the next free id and add it; return the added claims."""
    taken = [int(claim["id"][1:]) for claim in findings["claims"]]
    start = max(taken, default=0) + 1
    added = [{"id": f"F{start + offset}", "source": source, **claim} for offset, claim in enumerate(claims)]
    findings["claims"].extend(added)
    return added


def of_recording(claim: dict[str, Any]) -> bool:
    """A claim that the recording is incomplete: nothing in the code is wrong by it."""
    return claim.get(ABOUT) == "recording"


def recording_gaps(findings: dict[str, Any]) -> list[dict[str, Any]]:
    return [claim for claim in findings["claims"] if of_recording(claim) and _verdict(claim) == "confirmed"]


def verifier_packet(claim: dict[str, Any], seen: list[dict[str, Any]] | None = None) -> str:
    """The claim as the verifier sees it: no severity and no fix, only what to check. `seen` are the claims
    of the recording that repeat it."""
    shown = {key: value for key, value in claim.items()
             if key in CLAIM_FIELDS and key not in HIDDEN_FROM_VERIFIER}
    return "\n".join([
        f"## Claim {claim['id']}: {shown['title']}",
        *(["- Kind: the change can be smaller; apply the cut in your copy and run the tests"]
          if shown["kind"] == "simpler" else []),
        *(["- Kind: a test is missing or weak; when How to check names a change that would break the code, make it "
           "in your copy and run the tests, and set `regression_missed` to true only when they all still pass"]
          if shown["kind"] == "test" else []),
        *(["- Kind: about the recording, not the code: a case it lacks, a reason that does not hold, or a file that shows "
           "something else than it is named for. Check it against the request or the Scope, evidence.yaml and the media, "
           "and answer `confirmed` when the recording does fall short so, whatever the code does"]
          if of_recording(claim) else []),
        f"- Where: {shown['where'] or 'no line named'}",
        *([f"- Seen in the recording: {claim[MEDIA]}"] if claim.get(MEDIA) else []),
        f"- What happens: {shown['what_happens']}",
        f"- What it would break: {shown['why_it_matters']}",
        f"- How to check: {shown['how_to_check']}",
        *([f"- What the reviewer says it ran: {claim['check_run']}"] if claim.get("check_run") else []),
        *([f"- What the reviewer says about the base revision: {claim['base_behaviour']}"]
          if claim.get("base_behaviour") else []),
        *(f"- The recording shows the same failure, {item.get(MEDIA) or 'no moment named'}: {item['what_happens']}"
          + (f" What its watcher says it opened: {item['check_run']}" if item.get("check_run") else "")
          for item in seen or []),
    ]) + "\n"


def _area(claim: dict[str, Any]) -> tuple[str, ...]:
    """The first file the claim names, as the parts of its path."""
    found = PLACE.search(claim.get("where") or "")
    return tuple(found.group(1).removeprefix("./").split("/")) if found else ()


def _nearness(first: list[dict[str, Any]], second: list[dict[str, Any]]) -> int:
    """How many leading parts of a path two groups have in common at their nearest claims."""
    def common_parts(one: tuple[str, ...], two: tuple[str, ...]) -> int:
        return next((number for number, (a, b) in enumerate(zip(one, two)) if a != b), min(len(one), len(two)))

    return max(common_parts(_area(one), _area(two)) for one in first for two in second)


def verifier_groups(claims: list[dict[str, Any]], size: int = GROUP_SIZE) -> list[list[dict[str, Any]]]:
    """The claims in a few groups by the area of the code they touch, one verifier each: about `size` claims in a group
    and at most MAX_GROUPS groups. The claims about one file stay together, then the nearest files and folders."""
    if not claims:
        return []
    count = min(MAX_GROUPS, -(-len(claims) // size))
    most = max(size, -(-len(claims) // count)) + (1 if count > 1 and size > 1 else 0)
    by_id = {claim["id"]: claim for claim in claims}
    files: dict[Any, list[dict[str, Any]]] = {}
    for claim in claims:
        # A claim that repeats another one is checked beside it.
        lead = by_id.get(claim.get(SAME_AS) or "", claim)
        files.setdefault(_area(lead) or lead["id"], []).append(claim)
    groups = [group[start:start + most] for group in files.values() for start in range(0, len(group), most)]
    while len(groups) > count:
        pairs = [(first, second) for first in range(len(groups)) for second in range(first + 1, len(groups))]
        fitting = [pair for pair in pairs if len(groups[pair[0]]) + len(groups[pair[1]]) <= most]

        def rank(pair: tuple[int, int]) -> tuple[int, int]:
            one, two = groups[pair[0]], groups[pair[1]]
            together = len(one) + len(two)
            return (-_nearness(one, two), together) if fitting else (together, -_nearness(one, two))

        first, second = min(fitting or pairs, key=rank)
        groups[first] += groups.pop(second)
    order = {claim["id"]: number for number, claim in enumerate(claims)}
    return sorted((sorted(group, key=lambda claim: order[claim["id"]]) for group in groups),
                  key=lambda group: order[group[0]["id"]])


def read_verdicts(claims: list[dict[str, Any]], output: Any) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """The usable verdicts of one verifier by claim id, and why the other claims have none. One evidence given for two
    claims shows that they were not checked one by one, unless both name one place."""
    good: dict[str, dict[str, Any]] = {}
    bad: dict[str, str] = {}
    given = output if isinstance(output, dict) else {}
    for claim in claims:
        value = given.get(_key(claim["id"]))
        try:
            check_verdict(claim["id"], value)
        except FindingsError as error:
            bad[claim["id"]] = str(error)
        else:
            good[claim["id"]] = value
    for claim in claims:
        same = [other["id"] for other in claims if other is not claim and {claim["id"], other["id"]} <= set(good)
                and _words(good[claim["id"]]["evidence"]) == _words(good[other["id"]]["evidence"])
                and not _twins(claim, other) and not _twins(other, claim)]
        if same:
            bad[claim["id"]] = f"{claim['id']}: its evidence is word for word that of {', '.join(same)}"
    return {claim_id: value for claim_id, value in good.items() if claim_id not in bad}, bad


def check_verdict(claim_id: str, value: Any) -> None:
    """Refuses an answer of a verifier that is not a verdict with its evidence."""
    if not isinstance(value, dict) or value.get("verdict") not in VERDICTS:
        raise FindingsError(f"{claim_id}: verdict must be one of {', '.join(VERDICTS)}")
    if not isinstance(value.get("evidence"), str) or not value["evidence"].strip():
        raise FindingsError(f"{claim_id}: a verdict needs its evidence")


def record_verdict(findings: dict[str, Any], claim_id: str, value: Any) -> None:
    claim = next((item for item in findings["claims"] if item["id"] == claim_id), None)
    if claim is None:
        raise FindingsError(f"no claim {claim_id}")
    check_verdict(claim_id, value)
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


def repeats(findings: dict[str, Any]) -> dict[str, str]:
    """The claims of the recording that repeat a claim of their kind, each with the id of that claim. Such a claim
    is not checked alone: the verifier of the claim it repeats gets it, and one verdict holds for both."""
    kinds = {claim["id"]: claim["kind"] for claim in findings["claims"]}
    return {claim["id"]: claim[SAME_AS] for claim in findings["claims"]
            if claim.get("source") == "watch" and not of_recording(claim) and kinds.get(claim.get(SAME_AS)) == claim["kind"]}


def share_verdicts(findings: dict[str, Any]) -> None:
    """Each repeat takes the verdict of the claim it repeats, once a verifier gave one."""
    by_id = {claim["id"]: claim for claim in findings["claims"]}
    for claim_id, lead in repeats(findings).items():
        if "result" in by_id[lead]:
            by_id[claim_id]["result"] = {key: by_id[lead]["result"][key]
                                         for key in ("verdict", "evidence", "on_base", "check")}


def require_complete(findings: dict[str, Any]) -> None:
    missing = unverified(findings)
    if missing:
        raise FindingsError(f"no verdict yet for {', '.join(missing)}; the report waits for every claim")


def _verdict(claim: dict[str, Any]) -> str:
    return claim["result"]["verdict"]


def _new_defects(findings: dict[str, Any]) -> list[dict[str, Any]]:
    return [claim for claim in findings["claims"] if claim["kind"] == "defect" and not of_recording(claim)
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
    if not first["where"].strip() or not second["where"].strip():
        return False
    if " ".join(first["where"].lower().split()) == " ".join(second["where"].lower().split()):
        return True
    one, two = _place(first["where"]), _place(second["where"])
    return bool(one and two and one[0] == two[0] and one[1] <= two[2] and two[1] <= one[2])


def _twins(claim: dict[str, Any], other: dict[str, Any]) -> bool:
    return other.get(SAME_AS) == claim["id"] if other.get(SAME_AS) else same_place(claim, other)


def defect_groups(findings: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """The confirmed new defects, one card each, and the higher severity leads. A claim that names another one
    shares its card; so do claims of different sources at one place, at most one per source."""
    defects = _new_defects(findings)
    groups: list[list[dict[str, Any]]] = []
    for claim in sorted(defects, key=lambda item: (item.get("source") not in (None, "review"), not item.get(SAME_AS))):
        home = next((group for group in groups if any(_twins(member, claim) for member in group) and (
            claim.get(SAME_AS) or all(member.get("source") != claim.get("source") for member in group))), None)
        if home is None:
            groups.append([claim])
        else:
            home.append(claim)
    groups.sort(key=lambda group: min(defects.index(member) for member in group))
    return [sorted(group, key=lambda item: SEVERITIES.index(item["severity"])) for group in groups]


def _found_by(group: list[dict[str, Any]]) -> str:
    order = ("review", "approach", "watch")
    sources = sorted({item.get("source") or "review" for item in group},
                     key=lambda source: order.index(source) if source in order else len(order))
    return "found by " + (" and ".join(sources) if len(sources) < 3 else ", ".join(sources[:-1]) + " and " + sources[-1])


def heading(claim: dict[str, Any]) -> str:
    return f"#### {claim['severity']} [{claim['id']}] — {claim['title']}"


def _confirmation(claim: dict[str, Any]) -> str:
    result = claim["result"]
    return result["evidence"] + (f" (`{result['check']}`)" if result["check"] else "")


def _since(group: list[dict[str, Any]]) -> str:
    where = next((item["where"] for item in group if item["where"].strip()), "no line found")
    parts = [where, *(["new in this change"] if any(item.get("source") != "watch" for item in group) else [])]
    parts += [f"seen in the recording at {item[MEDIA]}" if item.get(MEDIA) else "seen in the recording"
              for item in group if item.get("source") == "watch"]
    return "; ".join(parts)


def _card(group: list[dict[str, Any]]) -> str:
    claim, others = group[0], group[1:]
    primary = _confirmation(claim)
    confirmations = [primary, *(f"[{item['id']}]: {_confirmation(item)}" for item in others if _confirmation(item) != primary)]
    return "\n".join([
        heading(claim),
        "",
        *([f"- **Also found by** — " + ", ".join(f"the {item['source']} as [{item['id']}] {item['severity']} `{item['title']}`"
                                              for item in others) + f"; {_found_by(group)}"]
          if others else []),
        f"- **What happens** — {claim['what_happens']}",
        f"- **Why it matters** — {claim['why_it_matters']}",
        f"- **Where and since when** — {_since(group)}",
        f"- **How it was confirmed** — " + "; ".join(confirmations),
        f"- **Fix direction** — {claim['fix_direction']}",
    ])


def _same(claim: dict[str, Any]) -> str:
    return f" (same as [{claim[SAME_AS]}])" if claim.get(SAME_AS) else ""


def _line(claim: dict[str, Any]) -> str:
    seen = f" (seen in the recording at {claim[MEDIA]})" if claim.get(MEDIA) else ""
    return f"- [{claim['id']}] {claim['severity']} {claim['title']}{_same(claim)}{seen}: {claim['result']['evidence']}"


def _cut_line(claim: dict[str, Any]) -> str:
    return (f"- [{claim['id']}] {claim['where']}: {claim['title']}{_same(claim)}. {claim['fix_direction']} "
            f"({claim['result']['evidence']})")


def _test_line(claim: dict[str, Any]) -> str:
    lowered = (f"; asked as {claim['claimed_severity']}, the verifier did not show the regression slip through"
               if claim.get("claimed_severity") else "")
    return (f"- [{claim['id']}] {claim['severity']} {claim['where']}: {claim['title']}{_same(claim)}. "
            f"{claim['fix_direction']} ({claim['result']['evidence']}{lowered})")


def ready_word(findings: dict[str, Any], *, partial: bool = False) -> str:
    severities = {claim["severity"] for claim in _new_defects(findings) + _missed_regressions(findings)}
    if severities & {"P0", "P1"}:
        return "not ready"
    if "P2" in severities:
        return "ready after fixes"
    return "cannot tell" if partial else "ready"


def render(findings: dict[str, Any], *, partial: bool = False) -> str:
    """The blocks of the report that Python owns, for the chat to place as they are."""
    require_complete(findings)
    claims = findings["claims"]

    def where(verdict: str, *, on_base: bool | None = None) -> list[dict[str, Any]]:
        return [claim for claim in claims if _verdict(claim) == verdict
                and not ((claim["kind"] != "defect" or of_recording(claim)) and verdict == "confirmed")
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
        "### For Not checked (could_not_check)",
        "\n".join(_line(claim) for claim in [*where("could_not_check"), *recording_gaps(findings)]) or "none",
        "### For Details, Older problems (confirmed, already on the base)",
        "\n".join(_line(claim) for claim in where("confirmed", on_base=True)) or "none",
        "### For Details, Dropped claims (did_not_hold_up)",
        "\n".join(_line(claim) for claim in where("did_not_hold_up")) or "none",
        f"Verdict from the verified claims: {ready_word(findings, partial=partial or bool(recording_gaps(findings)))}",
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
    if of_recording(claim) and _verdict(claim) == "confirmed":
        return "Not checked"
    if claim["kind"] != "defect" and _verdict(claim) == "confirmed":
        return "Simpler code and tests"
    if _verdict(claim) == "confirmed":
        return "Details"
    return SECTION_OF[_verdict(claim)]


def check_report(findings: dict[str, Any], report: str, *, partial: bool = False) -> None:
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
                    else f"are one confirmed new defect {_found_by(group)}")
            problems.append(f"{ids} {what}; its card `#### {lead['severity']} [{lead['id']}] — …` is missing under ### Findings")
        elif card[0] != lead["severity"]:
            problems.append(f"the card of [{lead['id']}] says {card[0]}; the verified claim is {lead['severity']}")
        missing = [item["id"] for item in group[1:] if not _names(findings_block, item["id"])]
        if card is not None and missing:
            problems.append(f"the card of [{lead['id']}] does not name {', '.join(missing)}, {_found_by(group)}")
    for claim in findings["claims"]:
        if claim in defects:
            continue
        home = _home(claim)
        if home == "Not checked" and not re.search(r"^###\s+Not checked\s*$", report, re.M):
            # A report written before the section was renamed keeps its old heading.
            home = "Checked and not checked" if re.search(r"^###\s+Checked and not checked\s*$", report, re.M) else home
        if not _names(_section(report, home), claim["id"]):
            problems.append(f"[{claim['id']}] ({_verdict(claim)}) is missing under ### {home}: `{claim['title']}`")
    written = _written_verdict(report)
    expected = ready_word(findings)
    if written is None:
        problems.append(f"### Verdict must start with one of: {', '.join(READY_WORDS)}")
    elif written != "cannot tell" and READY_WORDS.index(written) < READY_WORDS.index(expected):
        problems.append(f"### Verdict says `{written}`, milder than `{expected}` that the verified claims give")
    elif partial and written == "ready":
        problems.append("### Verdict cannot be `ready` on a partial review; use `cannot tell`, `ready after fixes`, or `not ready`")
    elif written == "ready" and recording_gaps(findings):
        problems.append("### Verdict cannot be `ready` while the recording lacks a case; use `cannot tell`, `ready after "
                        "fixes`, or `not ready`")
    if problems:
        raise FindingsError("; ".join(problems))
