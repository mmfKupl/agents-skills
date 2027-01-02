"""The reviews of a develop-task run, what of their findings goes to the worker, and the check of a fix.

`nested_launches` starts the reviews of the change and `fix` gives the worker the findings worth a fix. The checks of
that fix, `check_again` and `review_fix`, run after its push, in the rounds of `develop_final`. `settle` holds a merge
of the target branch that the worker took part in, which is checked before its push.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

import yaml

import evidence
import findings as F
import scheme
import stand_place
import steps_common as common
import steps_review
import vendor_routing
import verification
import verified_checks
import workflow_context as wctx
from develop_work import (
    CONTRACT_FILE, JOBS_DIR, NOT_REPRODUCED, REMARKS_RULE, SCOPE_FILE, TICKET_TEXT_FILE, answer_path, commit_owned, contract_of, git, has_scope,
    head_of, is_ancestor, read, run_verify, state_of, target_ref, verify_until_green, worker_turn, worktree,
)

REQUEST_FILE = "request.md"
CHECKS_FILE = "checks.yaml"
NOTES_FILE = "author-notes.md"
DECISIONS_FILE = "decisions.md"
NOT_FIXED_FILE = "not-fixed.yaml"
FINAL_REVIEW_FILE = "final-review.md"
# The review of the recording in the walk folder `<walk>` is the folder `<walk>-recording`.
RECORDING = "-recording"
KIND_WORDS = (("defect", "defect"), ("simpler", "cut"), ("test", "test"))
REVIEW_DIRS = ("review", "review-2", "review-3")
FIX_ROUNDS = 2
# A small run whose diff has this many added and removed lines is reviewed as a standard one.
STANDARD_REVIEW_LINES = 600
TEST_RECHECK_LINES = 100
FIXED_SEVERITIES = ("P0", "P1", "P2")
UNDECIDED = ("could_not_check", "needs_a_decision")


# The reviews of the change.

def review_dirs(run: scheme.Run) -> list[str]:
    """Every review of this run so far, those of the fixes too, in the order they started."""
    return list(state_of(run).get("reviews") or [])


def _seats(run: scheme.Run, label: str, count: int, size: str, lead: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """The vendors of one set of reviews of `size`; chosen once, so that a continued run goes on with the same."""
    with run.lock:
        known = state_of(run).setdefault("seats", {})
    if label not in known:
        reviewer = next(step for step in scheme.load("review-task").steps if step.name == "review").tier(size)
        chosen = run.review_seats(count, tier=reviewer["tier"], effort=reviewer["effort"], lead=lead)
        for number, seat in enumerate(chosen, 1):
            if seat.moved:
                run.mark(f"Review {number} of {'the change' if label == 'review' else label} {'ran ' if seat.vendor else ''}"
                         f"{vendor_routing.seat_note(seat, run.vendor())}")
        seats = [{"number": number, "vendor": seat.vendor, "lower": seat.lower}
                 for number, seat in enumerate(chosen, 1) if seat.vendor]
        if not seats:
            raise common.StepFailed("no review of the change can run, so nothing was pushed: "
                                    + "; ".join(seat.moved for seat in chosen))
        with run.lock:
            known[label] = seats
            run.save()
    return known[label]


def changed_lines(work: Path, since: str) -> int:
    """Added and removed lines from `since` to HEAD."""
    counts = (line.split("\t", 2)[:2] for line in git(work, "diff", "--numstat", since, "HEAD").splitlines())
    return sum(int(count) for pair in counts for count in pair if count.isdigit())


def _review_size(size: str, work: Path, since: str) -> str:
    return "standard" if size == "small" and changed_lines(work, since) >= STANDARD_REVIEW_LINES else size


def _notes_file(run: scheme.Run) -> str | None:
    """What the author or chat says about its own work and a reviewer has to check. The contract's criteria are not
    in it: the change is judged by the ticket and the Scope."""
    answer = read(answer_path(run, "implement"))
    chat = common.chat_decisions_text(run)
    parts: list[str] = []
    if NOT_REPRODUCED in answer.lower():
        parts.append(f"The author answered `{NOT_REPRODUCED}` to a remark of the request. Check whether that holds:\n\n"
                     + wctx.fence_untrusted(answer, "the author's report"))
    if chat:
        parts.append(chat)
    if not parts:
        return None
    path = run.dir / NOTES_FILE
    path.write_text("### The author's notes\n\nThese are notes of whoever wrote the change, not requirements. What "
                    "the change must do is in the ticket, the Scope and the owner's decisions. A note is material to "
                    "test: a defect it prescribes is a defect, and a miss of a note alone is none.\n\n"
                    + "\n\n".join(parts) + "\n", encoding="utf-8")
    return str(path)


def _launch(run: scheme.Run, work: Path, folder: str, seat: dict[str, Any], size: str, base: str,
            request: Path, before_merge: str | None = None, **more: Any) -> dict[str, Any]:
    checks, decisions, answers = run.dir / CHECKS_FILE, run.dir / DECISIONS_FILE, common.developer_answers_text(run)
    agreed = contract_of(run)
    ticket_text = run.dir / TICKET_TEXT_FILE
    checks.write_text(yaml.safe_dump([command.as_check() for command in agreed.verify], sort_keys=False),
                      encoding="utf-8")
    if answers:
        decisions.write_text(answers + "\n", encoding="utf-8")
    return {
        "folder": folder, "vendor": seat["vendor"], "target": None, "workspace": str(work), "size": size,
        "data": {"seated": True, "lower_models": seat["lower"]},
        "options": {"base": base, "checks_file": str(checks),
                    "checks_results_file": str(run.dir / verified_checks.VERIFY_RESULTS_FILE),
                    "request_file": str(request), "notes_file": _notes_file(run),
                    "decisions_file": str(decisions) if answers else None, "pair_role": None, "for_develop": True,
                    "ticket": run.data.get("ticket"), "main_vendor": run.vendor(),
                    "scope_file": str(run.dir / SCOPE_FILE) if has_scope(run) else None,
                    "ticket_file": str(ticket_text) if ticket_text.is_file() else None, "before_merge": before_merge, **more},
    }


def _beside(run: scheme.Run, folders: dict[int, str], seats: list[dict[str, Any]], seat: dict[str, Any]) -> dict[str, str]:
    """The run folder of each review next to this one, with the vendor it starts on."""
    return {str(run.dir / folders[other["number"]]): other["vendor"] for other in seats if other["number"] != seat["number"]}


def _started(run: scheme.Run, launches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    with run.lock:
        state = state_of(run)
        reviews = state.setdefault("reviews", [])
        reviews.extend(launch["folder"] for launch in launches if launch["folder"] not in reviews)
        # How many commits each review saw: a later one may have closed what it left.
        for launch in launches:
            state.setdefault("review_commits", {}).setdefault(launch["folder"], len(state.get("commits") or []))
        run.save()
    return launches


def change_base(run: scheme.Run, work: Path) -> tuple[str, Path]:
    """Where the change of this run begins, and its request. The base holds the target branch as it was merged in, so that
    the diff is this change alone: a run on an open pull request is reviewed from where it began."""
    state = state_of(run)
    base = git(work, "merge-base", target_ref(run), "HEAD").strip()
    start, request = state.get("start_head"), run.dir / REQUEST_FILE
    if start and start != head_of(work) and is_ancestor(work, start, "HEAD") and is_ancestor(work, base, start):
        base, request = start, run.dir / "review-request.md"
        pr = (state.get("began") or {}).get("pr")
        request.write_text(
            read(run.dir / REQUEST_FILE)
            + f"\n\nThis run updates an existing pull request{f' {pr}' if pr else ''} from its prior head {start} "
            f"(it goes to {target_ref(run)}). Review only this run's changes ({start}..HEAD) and their callers; "
            f"ticket requirements already implemented at {start} are already in the branch.\n", encoding="utf-8")
    if state.get("merge_note"):
        request = run.dir / "review-request.md"
        request.write_text(f"{read(run.dir / REQUEST_FILE)}\n\n{state['merge_note']}\n", encoding="utf-8")
    return base, request


def start_review(run: scheme.Run, work: Path, folder: str, label: str, base: str, request: Path, **more: Any) -> dict[str, Any]:
    """One nested run on the vendor of the first review."""
    first = (state_of(run).get("seats") or {}).get("review") or []
    seat = _seats(run, label, 1, run.size, tuple(seat["vendor"] for seat in first[:1]))[0]
    launch = _started(run, [_launch(run, work, folder, seat, run.size, base, request, **more)])[0]
    return scheme.nested(run, "review-task", launch["size"], launch)


def nested_launches(run: scheme.Run, step: scheme.Step) -> list[dict[str, Any]]:
    """The reviews of the change."""
    state, work = state_of(run), worktree(run)
    base, request = change_base(run, work)
    size = _review_size(step.tier(run.size)["size"], work, base)
    seats = _seats(run, "review", 3 if run.size == "hard" else 2, size)
    folders = {seat["number"]: REVIEW_DIRS[seat["number"] - 1] for seat in seats}
    return _started(run, [_launch(run, work, folders[seat["number"]], seat, size, base, request,
                                  state.get("merge_before"), beside=_beside(run, folders, seats, seat))
                          for seat in seats])


# Which findings go to the worker.

def _why_not_fixed(claim: dict[str, Any]) -> str | None:
    """Why a confirmed finding stays for the developer, or None when the worker fixes it."""
    source = claim["id"].split("/")[0]
    # The recording shows the whole change, as its reviews do.
    of_the_change = source in REVIEW_DIRS or source.startswith("final-")
    if (claim.get("result") or {}).get("on_base"):
        return ("older than this change: the code before it has the same problem" if of_the_change
                else "found in the review of a fix, and the code before that fix has the same problem")
    if claim["kind"] == "test":
        return "a remark about tests is not fixed without the developer's word"
    if claim["kind"] == "defect" and claim["severity"] not in FIXED_SEVERITIES:
        return f"{claim['severity']} is not fixed without the developer's word"
    return None


def _claims(run: scheme.Run, folder: str) -> list[dict[str, Any]]:
    """The confirmed findings of one review, as its file has them."""
    path = run.dir / folder / steps_review.FINDINGS_FILE
    # What the recording lacks is recorded again, never given to the code's author.
    return [claim for claim in (F.load(path)["claims"] if path.is_file() else [])
            if (claim.get("result") or {}).get("verdict") == "confirmed" and not F.of_recording(claim)]


def _said_again(run: scheme.Run) -> set[str]:
    """The claims of a recording that a later recording of the same head says again: each is counted once, as the later
    one says it."""
    gone: set[str] = set()
    for past in (state_of(run).get("final") or {}).get("rounds") or []:
        kept: list[dict[str, Any]] = []
        for folder in past.get("recordings") or []:
            claims = [{**claim, "id": f"{folder}/{claim['id']}"} for claim in _claims(run, folder)]
            unsaid = F.add_saved(claims, kept)[len(claims):]
            gone |= {claim["id"] for claim in kept if claim not in unsaid}
            kept = [*claims, *unsaid]
    return gone


def confirmed(run: scheme.Run, folders: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The confirmed findings of the reviews in `folders`: those to fix, claims about one thing under
    one lead, and those left for the developer."""
    to_fix: list[dict[str, Any]] = []
    left: list[dict[str, Any]] = []
    gone = _said_again(run)
    for folder in folders:
        groups: dict[str, list[dict[str, Any]]] = {}
        for claim in _claims(run, folder):
            if f"{folder}/{claim['id']}" not in gone:
                groups.setdefault(claim.get(F.SAME_AS) or claim["id"], []).append({**claim, "id": f"{folder}/{claim['id']}"})
        for group in groups.values():
            fixable = [claim for claim in group if _why_not_fixed(claim) is None]
            if not fixable:
                left += group
                continue
            lead = min(fixable, key=lambda claim: (claim["kind"] != "defect", F.SEVERITIES.index(claim["severity"])))
            also = [claim["id"] for claim in group if claim is not lead]
            to_fix.append({**lead, **({"also_ids": also} if also else {})})
    return to_fix, left


def _current(run: scheme.Run) -> list[str]:
    return [name for name in review_dirs(run) if name not in (state_of(run).get("superseded") or [])]


def _left(run: scheme.Run) -> list[dict[str, Any]]:
    """The confirmed findings that stay for the developer, each with why: those no worker is asked to fix and the cuts
    still open at a limit, without those a later fix turned out to have closed."""
    state = state_of(run)
    closed = {cid for cid, value in (state.get("left_checked") or {}).items() if value["verdict"] == "did_not_hold_up"}
    claims = [*({**claim, "why": _why_not_fixed(claim)} for claim in confirmed(run, _current(run))[1]),
              *(state.get("left_open") or {}).values()]
    return [claim for claim in claims if claim["id"] not in closed]


def _rows(claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"id": claim["id"], "kind": claim["kind"], "severity": claim["severity"], "title": claim["title"],
             "where": claim.get("where", ""), "why": claim["why"]} for claim in claims]


def entry(row: dict[str, Any]) -> str:
    return f"`{row['id']}` {row['severity']} {row['title']} ({row['where']}): {row['why']}"


def verdict_line(rows: list[dict[str, Any]]) -> str:
    """The verdict of the report: how many findings of each severity and kind are open."""
    parts = []
    for severity in F.SEVERITIES:
        kinds = [row["kind"] for row in rows if row["severity"] == severity]
        if kinds:
            named = ", ".join(f"{kinds.count(kind)} {word}{'s' if kinds.count(kind) > 1 else ''}"
                              for kind, word in KIND_WORDS if kind in kinds)
            parts.append(f"{len(kinds)} {severity} ({named})")
    if not parts:
        return "nothing open"
    serious = any(row["severity"] in FIXED_SEVERITIES for row in rows)
    return f"{'' if serious else 'no open P0-P2; '}open: {', '.join(parts)}"


def not_fixed(run: scheme.Run) -> list[dict[str, Any]]:
    """The findings that stay for the developer: in `not-fixed.yaml`, and with the verdict line in `final-review.md`,
    ready for the report."""
    rows = _rows(_left(run))
    (run.dir / NOT_FIXED_FILE).write_text(yaml.safe_dump(rows, sort_keys=False, allow_unicode=True), encoding="utf-8")
    listed = "".join(f"\n  - {entry(row)}" for row in rows) or " none"
    (run.dir / FINAL_REVIEW_FILE).write_text(f"- **Verdict:** {verdict_line(rows)}\n- **Not fixed:**{listed}\n",
                                             encoding="utf-8")
    return rows


def walk_defects(run: scheme.Run, past: dict[str, Any]) -> list[dict[str, Any]]:
    """What the walks of one pushed head showed of the change, in the form of confirmed defects: each scenario that failed,
    once, as the last walk in which it did has it, and each confirmed claim of their recordings. No later walk of that
    head takes one back."""
    failed: dict[str, dict[str, Any]] = {}
    for walk in past.get("walks") or []:
        for number, item in enumerate(evidence.scenarios(run.dir / walk), 1):
            checks = [str(one["check"]) for one in item["assertions"] if one["result"] == "failed"]
            if checks and not str(item.get("not_this_change") or "").strip():
                failed[item["name"]] = {
                    "id": f"{walk}/S{number}", "kind": "defect", "severity": "P1", "title": f"The scenario fails: {item['name']}",
                    "where": "", "what_happens": "This did not hold on the running change: " + "; ".join(checks),
                    "why_it_matters": "It is a scenario of the request.", "how_to_check": "Expected: " + "; ".join(item["expected"]),
                    "result": {"verdict": "confirmed", "evidence": f"the walk in {run.dir / walk / evidence.EVIDENCE_FILE}"}}
    return [*failed.values(), *confirmed(run, past.get("recordings") or [])[0]]


def last_walk_defects(run: scheme.Run, rounds: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the walks of the last head that was walked showed: a head nobody walked leaves that open."""
    return next((walk_defects(run, past) for past in reversed(rounds) if past.get("walks")), [])


def open_at_stop(run: scheme.Run) -> list[dict[str, Any]]:
    """What is open when a run stops: what stays for the developer, and what was to be fixed and no check has closed."""
    state = state_of(run)
    final = (state.get("final") or {}).get("rounds") or []
    rounds = [*(past for merge in (state.get("settled") or {}).values() for past in merge["rounds"]), *final]
    # Each round asks a claim anew, so its last verdict counts.
    latest = {cid: value["verdict"] for past in rounds for cid, value in past["verdicts"].items()}
    # The `final-` reviews are the recordings.
    shown = last_walk_defects(run, final)
    reviews = [name for name in _current(run) if not name.startswith("final-")]
    left = _left(run)
    listed = {claim["id"] for claim in left}
    pending = [{**claim, "why": "it was to be fixed when the run stopped"}
               for claim in (*confirmed(run, reviews)[0], *shown)
               if claim["id"] not in listed and latest.get(claim["id"]) != "did_not_hold_up"]
    return _rows([*left, *pending])


def leave_open(run: scheme.Run, claims: list[dict[str, Any]], verdicts: dict[str, dict[str, Any]], limit: str) -> bool:
    """Whether only cuts are open. No run stops for those: they stay for the developer, each with why."""
    if any(claim["kind"] != "simpler" for claim in claims):
        return False
    for claim in claims:
        verdict = verdicts[claim["id"]]["verdict"]
        why = (f"a cut that its check could not decide ({verdict})" if verdict in UNDECIDED
               else f"a cut still open at the limit of {limit}")
        state = state_of(run)
        state.setdefault("left_open", {})[claim["id"]] = {**claim, "why": why, "commits": len(state.get("commits") or [])}
    run.save()
    return True


def recheck_left(run: scheme.Run) -> list[dict[str, Any]]:
    """Each finding left unfixed before a later fix is asked once more, so that one the fix closed is not listed."""
    state = state_of(run)
    seen, now = state.get("review_commits") or {}, len(state.get("commits") or [])
    # A cut left at a limit was checked then; any other finding was last looked at by its review.
    stale = [claim for claim in _left(run) if claim.get("commits", seen.get(claim["id"].split("/")[0], now)) < now]
    return check_again(run, "left", stale, state.setdefault("left_checked", {}), state.get("turns") or [], left=True)


def _card(claim: dict[str, Any], verdict: dict[str, Any] | None = None) -> str:
    result = claim.get("result") or {}
    also = f" (also {', '.join(claim['also_ids'])})" if claim.get("also_ids") else ""
    kind = "a cut: remove the code it names" if claim["kind"] == "simpler" else f"{claim['kind']} {claim['severity']}"
    rows = [("Where", claim.get("where")), ("What happens", claim.get("what_happens")),
            ("Why it matters", claim.get("why_it_matters")), ("How to check it", claim.get("how_to_check")),
            ("What the reviewer ran", claim.get("check_run")), ("The check that confirmed it", result.get("check")),
            ("Its evidence", result.get("evidence")),
            ("A possible direction, advice only", claim.get("fix_direction"))]
    if verdict:
        rows.append(("Checked again after the last fix", f"{verdict['verdict']}. {verdict.get('evidence') or ''}".strip()))
    return "\n".join([f"### {claim['id']}{also}: {claim['title']} ({kind})", "",
                      *(f"- {name}: {text}" for name, text in rows if text)])


def fix_text(claims: list[dict[str, Any]], verdicts: dict[str, dict[str, Any]], *, again: bool) -> str:
    lead = ("The findings below are still open after the last fix, or came with it. Look again at the cause: the last "
            "fix may have been the wrong one." if again else
            "The reviews of this change confirmed the findings below.")
    return "\n\n".join(["# Fix the confirmed findings", lead, REMARKS_RULE,
                        "A cut means removing the code or the test it names. Change nothing no finding asks for. In "
                        f"your report give one line to each id: fixed and how, or `{NOT_REPRODUCED}` and what you ran.",
                        *(_card(claim, verdicts.get(claim["id"])) for claim in claims)]) + "\n"


def fix_turn(run: scheme.Run, name: str, text: str) -> dict[str, Any]:
    """One turn of the worker, the contract's checks and the commit; a continued run does not ask the worker twice."""
    turns, jobs = state_of(run).setdefault("turns", []), []
    (run.dir / f"{name}.md").write_text(text, encoding="utf-8")
    if name not in turns:
        jobs.append(worker_turn(run, name, f"{text}\nThe contract is {run.dir / CONTRACT_FILE}.\n"))
        turns.append(name)
        run.save()
    jobs += verify_until_green(run, f"{name}-verify")
    committed = commit_owned(run, name)
    return {"jobs": jobs + committed["jobs"], "commit": committed["commit"]}


def fix(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    state = state_of(run)
    claims, left = confirmed(run, review_dirs(run))[0], not_fixed(run)
    state.setdefault("reviewed_head", head_of(worktree(run)))
    run.save()
    if not claims:
        return {"claims": 0, "not_fixed": len(left)}
    return {"claims": len(claims), "not_fixed": len(left), **fix_turn(run, "fix", fix_text(claims, {}, again=False))}


# The check of a fix.

# A path that a test runner or a build takes for a test and for nothing else. `test-connection.service.ts` and
# `openapi-spec.ts` are production code: a fix of a file that only sounds like a test is reviewed too.
TEST_FILE = re.compile(r"""
    ^(tests?|testdata)/ | (^|/)(__tests__|__mocks__|__snapshots__|src/test)/ | (^|/)conftest\.py$
    | \.(test|spec|e2e-spec|cy)\.[cm]?[jt]sx?$ | \.snap$
    | [^/]_test\.go$ | (^|/)tests?/(.+/)?(test_[^/]+|[^/]+_test)\.py$ | (^|/)(spec|test)/(.+/)?[^/]+_(spec|test)\.rb$""", re.X)


def is_production(path: str) -> bool:
    return not TEST_FILE.search(path)


def needs_review(work: Path, since: str, test_line_threshold: int = TEST_RECHECK_LINES) -> bool:
    test_added = 0
    for line in git(work, "diff", "--numstat", "--no-renames", since, "HEAD").splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 3:
            continue
        added, _removed, name = parts
        if is_production(name):
            return True
        if added.isdigit() and not name.endswith(".snap"):
            test_added += int(added)
    return test_added > test_line_threshold


def _answers(run: scheme.Run, turns: list[str]) -> str:
    said = [f"In the turn `{name}`:\n\n{read(answer_path(run, name))}" for name in turns if read(answer_path(run, name))]
    return wctx.fence_untrusted("\n\n".join(said), "the author's answers") if said else ""


def check_again(run: scheme.Run, prefix: str, claims: list[dict[str, Any]], verdicts: dict[str, dict[str, Any]],
                turns: list[str], place_file: Path | None = None, *, left: bool = False,
                unchanged: bool = False) -> list[dict[str, Any]]:
    """Each claim's own check on the change as it is now, into `verdicts`; one that passed is not asked again.
    With `left`, the claims no worker was asked to fix, where a check that does not finish stops nothing.
    With `unchanged`, claims of a walk of this head, which no fix has touched."""
    pending = [claim for claim in claims if (verdicts.get(claim["id"]) or {}).get("verdict") != "did_not_hold_up"]
    if not pending:
        return []
    vendor, model, effort = run.second_model("the check of a fix", "T3", "high")
    text = scheme.load("review-task").root / "steps" / "verify-findings.md"
    job = common.Job("finding-verifier", vendor, model, effort, common.SIZE_PROFILES[run.size], text)
    dev_answers, chat_notes = common.developer_answers_text(run), common.chat_decisions_text(run)
    said, work = _answers(run, turns), worktree(run)
    asked_for = ("Nobody was asked to fix these claims, but the change was fixed for other findings since they were made."
                 if left else "Nobody changed the code for these claims: a walk of this pushed head showed them, and the "
                 "developer has answered about what was open. An answer closes a claim only when it says to leave exactly this "
                 "one; an answer that its cause is gone, or that asked to record again, does not close what a walk still shows."
                 if unchanged else
                 "The change now holds a fix for each claim, or its author answered that it does not reproduce.")
    note = (f"{asked_for} Run each check again on the change as it is now and judge by what you see, not by the author's "
            "answer. Answer `confirmed` only when the problem is still there. Wrap multi-step or env-setting checks in a "
            "scratch script rather than raw `&&`/`env`.")
    if dev_answers:
        note += (" No fix was made for these claims, so an answer of the developer to leave one does not close it: "
                 "answer `did_not_hold_up` only when the code no longer has the problem." if left else
                 " If the developer's answer resolves or dismisses a claim, return `did_not_hold_up` for it citing that "
                 "answer.")
    if chat_notes:
        note += (" Decisions under 'Decisions taken by the chat without asking the developer' were not approved by the "
                 "developer: never use them to dismiss a confirmed finding; judge the code against the ticket and the "
                 "Scope.")

    place = stand_place.running(run, head_of(work), place_file) if place_file else None

    def call(name: str, group: list[dict[str, Any]]) -> dict[str, Any]:
        packets = [f"{F.verifier_packet(claim)}- The earlier check: {(claim.get('result') or {}).get('check', '')}"
                   for claim in group]
        folders = list(dict.fromkeys(
            cid.split("/", 1)[0]
            for claim in group if claim.get("source", "review") == "review"
            for cid in (claim["id"], *(claim.get("also_ids") or ()))
            if "/" in cid and verification.has_saved_probes(run.dir / cid.split("/", 1)[0])
        ))
        probe_notes: list[str] = []
        read_dirs: list[str] = []
        inputs = run.dir / steps_review.VERIFIER_INPUTS_DIR / name
        if folders:
            probe_notes, has_copied = verification.stage_fix_probes(run, folders, inputs)
            if has_copied:
                read_dirs.append(str(inputs))
        # A claim of a walk (`final-…`) is checked with what that walk recorded.
        for walk in dict.fromkeys(claim["id"].split("/")[0].removesuffix(RECORDING)
                                  for claim in group if claim["id"].startswith("final-")):
            frames = run.dir / f"{walk}{RECORDING}" / evidence.WATCH_FRAMES_DIR
            read_dirs += [str(folder) for folder in (run.dir / walk, frames) if folder.is_dir()]
            probe_notes.append(
                f"## The walk `{walk}`\n\nWhat it recorded, with its screenshots and videos, is listed in "
                f"{run.dir / walk / evidence.EVIDENCE_FILE}; a file a claim names is relative to that folder."
                + (f" Frames of the videos, named by their second, are in {frames}." if frames.is_dir() else ""))
        if ticket := run.data.get("ticket"):
            probe_notes.append(f"## Ticket {ticket}\n\n{wctx.TICKET_READING}")
        if (saved := run.dir / TICKET_TEXT_FILE).is_file():
            inputs.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(saved, inputs / TICKET_TEXT_FILE)
            read_dirs.append(str(inputs))
            probe_notes.append(f"The saved ticket text (description and comments) is {inputs / TICKET_TEXT_FILE}.")
        parts = [read(text), *packets, *probe_notes, *stand_place.note(place), dev_answers, chat_notes, said, note]
        return {"prompt": "\n\n".join(filter(None, parts)) + "\n", "workspace": str(work), "ref": "HEAD",
                "read_hosts": stand_place.hosts(place),
                **({"read_dirs": list(dict.fromkeys(read_dirs))} if read_dirs else {})}

    asked = verification.ask(run, job, run.dir / JOBS_DIR, f"{prefix}-check", pending, call)
    stand_place.warn_missed(run, place)
    with run.lock:
        for claim in pending:
            if value := asked.verdicts.get(claim["id"]):
                verdicts[claim["id"]] = {key: value[key] for key in ("verdict", "evidence")}
        run.save()
    if asked.stopped and not left:
        raise common.Stop("the check of the fix did not finish: " + "; ".join(asked.stopped))
    return asked.jobs


def review_fix(run: scheme.Run, prefix: str, since: str, about: str, turns: list[str],
               before_merge: str | None, place_file: Path | None = None) -> list[str]:
    """The fix reviewed by the vendors of the first two reviews; returns the folders."""
    work = worktree(run)
    before = git(work, "merge-base", target_ref(run), "HEAD").strip()
    asked = [read(run.dir / f"{name}.md") for name in turns if read(run.dir / f"{name}.md")]
    request = run.dir / f"{prefix}-request.md"
    request.write_text("\n\n".join(filter(None, [
        f"# Review a fix ({prefix})",
        f"{about}\n\nThe diff runs from {since}, the change before the fix, to HEAD. Review this fix and everyone who "
        "uses what it changed. List for yourself what behaves differently now, and compare it with the behaviour before "
        f"the fix ({since}) and before the pull request ({before}): what the fix changed for the worse is a defect of "
        "the fix, also when nobody asked about it. For a fix of tests alone, check that the tests can fail and do not "
        "repeat others.",
        "What the author of the fix was asked to do may itself be wrong: a fix that does what it says and breaks "
        "something else is a defect.",
        f"Say whether each finding below is closed and whether each `{NOT_REPRODUCED}` answer holds: one that is not "
        "closed, or an answer that does not hold, is a claim.",
        *asked, _answers(run, turns), "## The request the change was made for", read(run.dir / REQUEST_FILE),
    ])) + "\n", encoding="utf-8")
    first = (state_of(run).get("seats") or {}).get("review") or []
    lead = tuple(seat["vendor"] for seat in first if seat["number"] <= 2)
    size = _review_size("small", work, since)
    seats = _seats(run, f"the fix ({prefix})", 2, size, lead)
    folders = {seat["number"]: f"{prefix}-review-{seat['number']}" for seat in seats}
    launches = _started(run, [
        _launch(run, work, folders[seat["number"]], seat, size, since, request, before_merge, exact_base=True,
                beside=_beside(run, folders, seats, seat),
                **({"stand_file": str(place_file)} if place_file else {}))
        for seat in seats])
    results = common.dispatch_many([lambda launch=launch: scheme.nested(run, "review-task", launch["size"], launch)
                                    for launch in launches])
    for result in results:
        if result["code"] != scheme.EXIT_DONE:
            raise common.Stop(f"the review of the fix did not finish: {result['question'] or result['error']}")
    return [launch["folder"] for launch in launches]


def settle(run: scheme.Run, label: str, since: str, about: str, turns: list[str], *,
           before_merge: str | None = None) -> dict[str, Any]:
    """Closes the worker's part in a merge that is committed: `since` is the head before it, `turns` the worker's turns
    that made it, and `label` names it in the run folder.

    A round is the contract's checks, then at once each claim's own check and, when the fix changed production code,
    a review of the fix. With `before_merge`, the head before a merge the author resolved by hand, there is always a
    review, and it compares with that head too. A review of the fix starts from the head that was reviewed, so a
    finding left unfixed looks older to it and drops out: the claims are therefore followed by their own checks.
    Every round asks everything anew. What is open after the last round stops the run, and nothing is pushed, unless
    only cuts are open.
    """
    state, work, jobs = state_of(run), worktree(run), []
    record = state.setdefault("settled", {}).setdefault(label, {"fixes": 1, "limit": FIX_ROUNDS, "turns": list(turns),
                                                               "rounds": []})
    if not record.get("asking") and git(work, "status", "--porcelain", "--untracked-files=no").strip():
        jobs += commit_owned(run, label)["jobs"]
    while True:
        if record.get("asking"):
            name = record["asking"]
            jobs += fix_turn(run, name, read(run.dir / f"{name}.md") + "\n")["jobs"]
            record["turns"].append(name)
            record.update(fixes=record["fixes"] + 1, asking=None)
            run.save()
        head, rounds, told = head_of(work), record["rounds"], common.developer_answer_count(run.data)
        review = head != since and (bool(before_merge) or needs_review(work, since))
        if not (review or confirmed(run, [folder for past in rounds for folder in past["reviews"]])[0]):
            return {"jobs": jobs, "rounds": len(rounds)}
        if not rounds or (rounds[-1]["head"], rounds[-1]["fixes"]) != (head, record["fixes"]):
            rounds.append({"head": head, "fixes": record["fixes"], "verdicts": {}, "reviews": [], "told": told})
        current, prefix = rounds[-1], f"{label}-round-{len(rounds)}"
        answered = told > current["told"]
        if answered:
            # The developer answered about what this round left open: ask about it again, and let one more fix follow.
            current["asked_again"] = True
            current["told"] = told
            record["limit"] = max(record["limit"], record["fixes"] + 1)
        run.save()
        if not current.get("verified"):
            agreed = contract_of(run)
            reused = verified_checks.reuse_for_worktree(
                run.dir / verified_checks.VERIFY_RESULTS_FILE,
                work,
                [command.as_check() for command in agreed.verify],
            )
            if reused is not None:
                verified_checks.write_reused_verify_md(run.dir / f"{prefix}-verify.md", f"{prefix}-verify", reused)
            else:
                failed = run_verify(run, f"{prefix}-verify")
                if failed:
                    raise common.Stop(f"after the fix the contract's checks fail: {', '.join(failed)}; "
                                      f"see {run.dir / f'{prefix}-verify.md'}")
            current["verified"] = True
            run.save()
        earlier = confirmed(run, [folder for past in rounds[:-1] for folder in past["reviews"]])[0]
        verdicts, asked = current["verdicts"], earlier

        def again() -> None:
            jobs.extend(check_again(run, prefix, asked, verdicts, record["turns"]))

        def reviewed() -> None:
            folders = review_fix(run, prefix, since, about, record["turns"], before_merge)
            with run.lock:
                current["reviews"] = folders
                run.save()

        common.dispatch_many([again, *([reviewed] if review and not current["reviews"] else [])])
        fresh = confirmed(run, current["reviews"])[0]
        if current.get("asked_again"):
            jobs += check_again(run, prefix, fresh, verdicts, record["turns"])
        for claim in fresh:
            verdicts.setdefault(claim["id"], {"verdict": "confirmed", "evidence": "new in the review of the fix"})
        not_fixed(run)
        run.save()
        left = [claim for claim in [*asked, *fresh] if verdicts[claim["id"]]["verdict"] != "did_not_hold_up"]
        if not left:
            return {"jobs": jobs, "rounds": len(rounds)}
        undecided = not answered and all(verdicts[claim["id"]]["verdict"] in UNDECIDED for claim in left)
        if undecided or record["fixes"] >= record["limit"]:
            if leave_open(run, left, verdicts, f"{record['fixes']} rounds of fix and check before the push of a merge"):
                not_fixed(run)
                return {"jobs": jobs, "rounds": len(rounds)}
            raise common.Stop(f"open after {record['fixes']} round{'s' if record['fixes'] > 1 else ''} of fix and check, "
                              "so nothing was pushed:\n" + "\n".join(
                                  f"- {claim['id']} [{claim['severity']}] {claim['title']}: "
                                  f"{verdicts[claim['id']]['verdict']}" for claim in left))
        record["asking"] = f"{label}-{record['fixes'] + 1}"
        (run.dir / f"{record['asking']}.md").write_text(fix_text(left, verdicts, again=True), encoding="utf-8")
        run.save()


_FIX_P0_P2 = re.compile(r"^### .*\(defect P[012]\)\s*$", re.M)
_DISMISS_WORDS = re.compile(
    r"\b(dismiss\w*|waiv\w*|skip\w*|ignor\w*|not\s+fix(?:ed|ing)?|won'?t\s+fix|leave\b[^.\n]{0,40}\bunfixed|"
    r"out\s+of\s+scope|not\s+in\s+this\s+(?:change|pr)|follow[- ]?up|accept(?:ed|ing)?\s+(?:as\s+is|the\s+risk)|"
    r"keep\s+as\s+is|не\s+чин\w*|не\s+исправ\w*|пропуст\w*|остав\w*\s+без\s+исправлен\w*)",
    re.I,
)


def _fix_file_has_p0_p2(path: Path) -> bool:
    return path.is_file() and bool(_FIX_P0_P2.search(path.read_text(encoding="utf-8")))


def confirmed_p0_p2_ids(run: scheme.Run) -> set[str]:
    """Full and bare ids of confirmed P0-P2 defects across the run's reviews, including grouped duplicates."""
    ids: set[str] = set()
    for claim in confirmed(run, review_dirs(run))[0]:
        if claim["kind"] == "defect" and claim["severity"] in FIXED_SEVERITIES:
            for cid in (claim["id"], *(claim.get("also_ids") or ())):
                ids.add(cid)
                if "/" in cid:
                    ids.add(cid.split("/", 1)[1])
    return ids


def open_p0_p2_state(run: scheme.Run) -> str | None:
    """Whether an open confirmed P0-P2 defect blocks chat decisions: `'continues'` when plain `next` continues the step,
    `'needs_answer'` when plain `next` stops with the same question, or None."""
    state = state_of(run)
    fix_step = next(((i, s) for i, s in enumerate(run.scheme.steps) if s.name == "fix"), None)
    if fix_step and scheme.record_of(run, *fix_step).get("status") in ("needs_user_input", "failed", "stopped"):
        if _fix_file_has_p0_p2(run.dir / "fix.md") or bool(confirmed_p0_p2_ids(run)):
            return "continues"
    final = state.get("final") or {}
    asking = final.get("asking")
    if asking and _fix_file_has_p0_p2(run.dir / f"{asking}.md"):
        return "continues"
    rounds = final.get("rounds") or []
    if rounds and rounds[-1].get("open"):
        last = rounds[-1]
        if "open_p0_p2" in last:
            if last["open_p0_p2"]:
                return "needs_answer"
        else:
            p0_p2 = confirmed_p0_p2_ids(run)
            verdicts = last.get("verdicts") or {}
            if any(v.get("verdict") != "did_not_hold_up" and (cid in p0_p2 or "/S" in cid) for cid, v in verdicts.items()):
                return "needs_answer"
    for record in (state.get("settled") or {}).values():
        if record.get("asking") and _fix_file_has_p0_p2(run.dir / f"{record['asking']}.md"):
            return "continues"
        s_rounds = record.get("rounds") or []
        if s_rounds:
            last = s_rounds[-1]
            p0_p2 = confirmed_p0_p2_ids(run)
            verdicts = last.get("verdicts") or {}
            open_ids = [cid for cid, v in verdicts.items() if v.get("verdict") != "did_not_hold_up" and cid in p0_p2]
            if open_ids and (record.get("fixes", 0) >= record.get("limit", FIX_ROUNDS)
                             or all(verdicts[cid].get("verdict") in UNDECIDED for cid in open_ids)):
                fresh_ids = {claim["id"] for claim in confirmed(run, last.get("reviews") or ())[0]}
                return "continues" if last.get("asked_again") or not any(cid in fresh_ids for cid in open_ids) else "needs_answer"
    return None


def has_open_p0_p2(run: scheme.Run) -> bool:
    """Whether the run is stopped on open confirmed P0-P2 defects or a fix/final-check/settle stop holding one."""
    return open_p0_p2_state(run) is not None


def tries_to_dismiss_p0_p2(run: scheme.Run, text: str) -> bool:
    """Whether `text` tries to dismiss, waive, or skip a confirmed P0-P2 finding by its id."""
    if not _DISMISS_WORDS.search(text):
        return False
    return any(re.search(rf"(?<![\w/-]){re.escape(claim_id)}(?![\w-])", text) for claim_id in confirmed_p0_p2_ids(run))
