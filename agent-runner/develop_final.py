"""The final check of a develop-task run: what is asked of the pushed change while the repository's checks run on it.

One round is: the place where the pushed head runs, the check of the last fix, the chat's walk of the scenarios with its
recording judged by a job, and the repository's checks. All that a round finds goes into one fix, which is pushed and
gets the same round again. A round holds the chat between the jobs and starts again after a fix, so it is one Python
step that hands the chat its parts with `scheme.ask_chat`; steps of the scheme cannot go back.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Callable

import evidence
import findings as F
import scheme
import stand_place
import steps_common as common
import steps_review
import workflow_context as wctx
from develop_fix import (
    FIXED_SEVERITIES, REVIEW_DIRS, UNDECIDED, change_base, check_again, confirmed, fix_text, fix_turn, leave_open,
    needs_review, not_fixed, recheck_left, review_dirs, review_fix, start_review,
)
from develop_work import CONTRACT_FILE, SCOPE_FILE, git, head_of, is_ancestor, read, state_of, target_ref, worktree

# The first push and two rounds of fixes.
MAX_PUSHES = 3
RECORDING = "-recording"
# How often a walk is made again because its recording lacks a case, before the developer is asked.
RECORDING_REPEATS = 2
WARNINGS_FILE = "review-warnings.md"
FIXES = ("The final check of this change found what its author was then asked to fix. The first fix, when there was one, "
         "answers the reviews of the change; the later ones answer what was open on the pushed head.")


def _later_fixes(run: scheme.Run) -> int:
    return len([name for name in (state_of(run).get("final") or {}).get("turns") or [] if name != "fix"])


def may_push(run: scheme.Run) -> bool:
    """Whether the run may push code once more. An answer the developer gave after the limit was named allows one push.
    A fix that changed nothing counts too, or a finding its author denies would be asked about for ever."""
    state, told = state_of(run), common.developer_answer_count(run.data)
    used = max(state.get("pushes", 0), 1 + _later_fixes(run))
    if used < state.get("push_limit", MAX_PUSHES):
        return True
    if told > state.get("limit_told", told):
        state["push_limit"] = used + 1
        state.pop("limit_told")
        run.save()
        return True
    state["limit_told"] = told
    run.save()
    return False


def stopped(run: scheme.Run) -> None:
    """The run's stands went with it, so a round that goes on looks for its place again."""
    for current in (state_of(run).get("final") or {}).get("rounds", [])[-1:]:
        if not current.get("place_done"):
            stand_place.forget(_folder(run, current) / stand_place.STAND_FILE)


def _folder(run: scheme.Run, current: dict[str, Any]) -> Path:
    return run.dir / current.get("folder", f"final-{len(state_of(run)['final']['rounds'])}")


def _place(run: scheme.Run, current: dict[str, Any], folder: Path) -> list[dict[str, Any]]:
    """The chat finds where the pushed head runs; a place that is there and answers costs nothing. The run can do without
    one, so nothing here stops it."""
    current["asked"] = "place"
    run.save()
    file, head, work = folder / stand_place.STAND_FILE, head_of(worktree(run)), worktree(run)
    try:
        return scheme.ask_chat(
            run, run.scheme.root / "steps" / "stand.md", file,
            [run.dir / "ticket.md", run.dir / SCOPE_FILE, run.dir / CONTRACT_FILE, run.dir / scheme.RUN_FILE],
            lambda path: stand_place.check(path, head, checkout=work, pull_request=True), scheme.OPTIONAL_TIMEOUT_MINUTES)
    except (common.Stop, common.StepFailed) as error:
        common.release_stands([str(work)])
        wctx.save_yaml_atomic(file, {"status": "none", "reason": str(error)})
        question = run.dir / scheme.QUESTION_FILE
        if question.is_file():
            question.rename(common.unique_path(run.dir, "question-stand"))
        return []


def _without_target(work: Path, target: str, since: str) -> str:
    """`since` with the target branch as it was merged after it, so that a diff from it to HEAD holds the run's own work.
    When git cannot merge the two by itself, the target: the whole change is then the diff."""
    merged = git(work, "merge-base", target, "HEAD").strip()
    if is_ancestor(work, merged, since):
        return since
    tree = subprocess.run(["git", "-C", str(work), "merge-tree", "--write-tree", since, merged],
                          capture_output=True, text=True, check=False)
    if tree.returncode != 0:
        return merged
    return git(work, "commit-tree", tree.stdout.split()[0], "-p", since, "-p", merged, "-m", "the change before its fix").strip()


def _check_fix(run: scheme.Run, record: dict[str, Any], current: dict[str, Any], prefix: str, place_file: Path) -> list[dict[str, Any]]:
    """Each claim's own check and the reviews of the fix, at once; the claims and verdicts go into the round."""
    work, jobs = worktree(run), []
    given = confirmed(run, [name for name in review_dirs(run) if name in REVIEW_DIRS])[0]
    earlier = confirmed(run, [name for past in record["rounds"][:-1] for name in past["reviews"]])[0]
    verdicts, asked = current["verdicts"], [*given, *earlier]
    if not record["turns"]:
        return []
    current.setdefault("since", _without_target(work, target_ref(run), state_of(run)["reviewed_head"]))
    run.save()
    review = not current["reviews"] and needs_review(work, current["since"])

    def again() -> None:
        jobs.extend(check_again(run, prefix, asked, verdicts, record["turns"], place_file))

    def reviewed() -> None:
        folders = review_fix(run, prefix, current["since"], FIXES, record["turns"], None, place_file)
        with run.lock:
            current["reviews"] = folders
            run.save()

    common.dispatch_many([again, *([reviewed] if review else [])])
    fresh = confirmed(run, current["reviews"])[0]
    if current.get("answered"):
        jobs += check_again(run, prefix, fresh, verdicts, record["turns"], place_file)
    for claim in fresh:
        verdicts.setdefault(claim["id"], {"verdict": "confirmed", "evidence": "new in the review of the fix"})
    run.save()
    return jobs


def _named_scenarios(run: scheme.Run) -> bool:
    """Collects what the reviews of the run warned of, for the chat; whether one named a scenario to run."""
    lines = []
    for name in review_dirs(run):
        file = run.dir / name / scheme.RUN_FILE
        if file.is_file():
            lines += [f"- {name}: {line}" for line in wctx.load_yaml_mapping(file).get("warnings") or []]
    if lines:
        (run.dir / WARNINGS_FILE).write_text("# What the reviews warned of\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return steps_review.names_scenario(lines)


def _check_walk(folder: Path, walked: list[str], missing: list[str] | None) -> None:
    # What a walk showed, or one lacked, stays to be recorded. Only the first walk after the developer's answer may say
    # that none is wanted.
    accepted = folder.name.rsplit("-", 1)[0].endswith("-answered")
    evidence.check_recording(folder, may_be_needless=accepted or not (walked or missing))
    if evidence.recording(folder).get("status") == "done":
        evidence.check_keeps(folder, walked)


def _walk_answered(run: scheme.Run, record: dict[str, Any], current: dict[str, Any], folder: Path) -> bool:
    """Whether the chat already wrote a walk that holds, or a question of the walk. Neither needs the place any more."""
    if current.get("asked") == "walk" and (run.dir / scheme.QUESTION_FILE).is_file():
        return True
    return scheme._artifact_problem(folder / evidence.EVIDENCE_FILE,
                                    lambda _path: _check_walk(folder, _walked(run, record), record.get("missing"))) is None


def _walked(run: scheme.Run, record: dict[str, Any]) -> list[str]:
    return evidence.names(run.dir / record["walk"]) if record.get("walk") else []


def _drop_walk(current: dict[str, Any], *, answered: bool = False) -> None:
    """The round walks again: what judged the walk it had no longer counts. Its recordings showed the same head, so what
    they showed of the change still counts. After the developer's answer it is to be shown anew."""
    if answered:
        current["shown_from"] = len(current.get("recordings") or [])
    for key in ("walk", "judged", "gaps"):
        current.pop(key, None)


def _walk(run: scheme.Run, record: dict[str, Any], current: dict[str, Any], folder: Path) -> list[dict[str, Any]]:
    """The chat walks the scenarios on the place and records them; a job judges the recording."""
    walked = _walked(run, record)
    if record.get("missing"):
        evidence.write_missing(folder, record["missing"])
    current["asked"] = "walk"
    run.save()
    skill = run.scheme.root.parent / "visual-evidence" / "SKILL.md"
    earlier = [run.dir / record["walk"] / evidence.EVIDENCE_FILE] if record.get("walk") else []
    turns = scheme.ask_chat(
        run, run.scheme.root / "steps" / "evidence.md", folder / evidence.EVIDENCE_FILE,
        [folder / stand_place.STAND_FILE, run.scheme.root / "steps" / "stand.md", run.dir / "ticket.md", run.dir / SCOPE_FILE,
         run.dir / CONTRACT_FILE, run.dir / WARNINGS_FILE, folder / evidence.MISSING_FILE, *earlier, run.dir / scheme.RUN_FILE, skill],
        lambda path: _check_walk(path.parent, walked, record.get("missing")))
    current["walk"] = folder.name
    # A walk nobody made leaves the earlier one as what the next walk keeps.
    if evidence.recording(folder).get("status") == "done":
        record["walk"] = folder.name
    run.save()
    return turns


def _judge_recording(run: scheme.Run, record: dict[str, Any], current: dict[str, Any]) -> None:
    folder = run.dir / current["walk"]
    if evidence.has_media(folder):
        work, name = worktree(run), f"{current['walk']}{RECORDING}"
        base, request = change_base(run, work)
        result = start_review(run, work, name, "the recording", base, request, exact_base=True, recording=str(folder),
                              stand_file=str(folder / stand_place.STAND_FILE))
        if result["code"] != scheme.EXIT_DONE:
            raise common.Stop(f"the recording was not judged: {result['question'] or result['error']}")
        current.setdefault("recordings", []).append(name)
        claims = [claim for claim in F.load(run.dir / name / steps_review.FINDINGS_FILE)["claims"] if F.of_recording(claim)]
        for claim in claims:
            if claim["result"]["verdict"] != "confirmed":
                run.mark(f"The watcher of {current['walk']} says its recording lacks something, and the check did not "
                         f"confirm it ({claim['result']['verdict']}): {claim['title']}")
        unwatched = wctx.load_yaml_mapping(run.dir / name / scheme.RUN_FILE).get("unwatched")
        if unwatched:
            run.mark(f"Nobody judged the recording in {current['walk']}: {unwatched}.")
        else:
            record["missing"] = evidence.gap_lines([claim for claim in claims if claim["result"]["verdict"] == "confirmed"])
    elif evidence.recording(folder).get("status") == "not_needed":
        # Nothing was ever walked, or the developer answered that no walk is wanted.
        record.pop("missing", None)
    # Only a watched recording shows that what an earlier one lacked is there now.
    current["gaps"] = record.get("missing") or []
    current["judged"] = True
    # A walk nobody made shows nothing, so what the one before it showed stays.
    if evidence.recording(folder).get("status") == "done":
        current["shown"] = _shown(run, current)
    run.save()


def _failed_scenarios(run: scheme.Run, walk: str) -> list[dict[str, Any]]:
    """The scenarios of a walk whose assertions failed because of the change, in the form of a confirmed defect."""
    found = []
    for number, item in enumerate(evidence.scenarios(run.dir / walk), 1):
        failed = [str(one["check"]) for one in item["assertions"] if one["result"] == "failed"]
        if failed and not str(item.get("not_this_change") or "").strip():
            found.append({
                "id": f"{walk}/S{number}", "kind": "defect", "severity": "P1", "title": f"The scenario fails: {item['name']}",
                "where": "", "what_happens": "This did not hold on the running change: " + "; ".join(failed),
                "why_it_matters": "It is a scenario of the request.", "how_to_check": "Expected: " + "; ".join(item["expected"]),
                "result": {"verdict": "confirmed", "evidence": f"the walk in {run.dir / walk / evidence.EVIDENCE_FILE}"}})
    return found


def _shown(run: scheme.Run, current: dict[str, Any]) -> list[dict[str, Any]]:
    """What the walks of the pushed head showed of the change: each failed scenario and each claim of their recordings."""
    failed = _failed_scenarios(run, current["walk"]) if current.get("walk") else []
    recordings = current.get("recordings", [])[current.get("shown_from", 0):]
    return [*failed, *confirmed(run, recordings)[0]]


def _open(run: scheme.Run, record: dict[str, Any], current: dict[str, Any]) -> list[dict[str, Any]]:
    """The claims that are open on the pushed head. What an earlier walk showed is judged by this one."""
    names = [name for name in review_dirs(run) if name in REVIEW_DIRS] + [name for item in record["rounds"] for name in item["reviews"]]
    verdicts = current["verdicts"]
    claims = [claim for claim in confirmed(run, names)[0] if verdicts.get(claim["id"], {}).get("verdict", "did_not_hold_up") != "did_not_hold_up"]
    shown = _shown(run, current)
    for claim in shown:
        verdicts[claim["id"]] = {"verdict": "confirmed", "evidence": "seen in the walk of the pushed head"}
    return [*claims, *shown]


def _ask_fix(run: scheme.Run, record: dict[str, Any], current: dict[str, Any], left: list[dict[str, Any]]) -> None:
    name = f"fix-{len(record['rounds']) + 1}"
    parts = [fix_text(left, current["verdicts"], again=True)] if left else ["# Fix what is red on the pull request\n"]
    if current.get("red"):
        parts.append("## The pull request's checks are red\n\nFind the cause in their logs (`gh run view --log-failed` reads them) "
                     f"and fix it.\n\n{current['red']}\n")
    (run.dir / f"{name}.md").write_text("\n".join(parts), encoding="utf-8")
    current["closed"], record["asking"] = True, name
    run.save()


def final_check(run: scheme.Run, *, visible: Callable[[scheme.Run], bool], wait: Callable[[scheme.Run], dict[str, Any]],
                push: Callable[[scheme.Run], None], finish_merge: Callable[[scheme.Run], list[dict[str, Any]]]) -> dict[str, Any]:
    """Goes on until nothing is open on the pushed head. What is undecided, or open when no push is left, is a question.
    `wait` returns what is `red` on the pull request."""
    state, work = state_of(run), worktree(run)
    record = state.setdefault("final", {"turns": [name for name in state.get("turns") or [] if name == "fix"], "asking": None, "rounds": []})
    jobs: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []
    while True:
        if record["asking"]:
            name = record["asking"]
            jobs += finish_merge(run)
            jobs += fix_turn(run, name, read(run.dir / f"{name}.md"))["jobs"]
            push(run)
            record["turns"].append(name)
            record["asking"] = None
            run.save()
        rounds, told = record["rounds"], common.developer_answer_count(run.data)
        chat_told = len(common.answers_by(run.data, common.ANSWER_BY_CHAT))
        if not rounds or rounds[-1].get("closed"):
            rounds.append({"verdicts": {}, "reviews": [], "told": told, "chat_told": chat_told, "pushes": state.get("pushes", 0)})
        current, number = rounds[-1], len(rounds)
        if current.get("open") and told > current["told"]:
            # The developer answered about what this round left open: ask about it again with the answer.
            for key in ("open", "open_claims", "open_p0_p2"):
                current.pop(key, None)
            current.update(told=told, chat_told=chat_told, answered=True, checked=False, asked=None, place_done=False,
                           folder=f"final-{number}-answered-{told}")
            current.pop("repeats", None)
            if current.pop("walk_open", False):
                _drop_walk(current, answered=True)
            if current.get("red"):
                current.pop("waited", None)
                record["red_answered"] = True
        elif current.get("open") and chat_told > current.get("chat_told", 0) and not current.get("open_p0_p2", current.get("open_claims")):
            # Open without P0-P2 defects: a chat decision repeats the poll, walk, or non-P0-P2 recheck without pushing.
            had_claims = bool(current.pop("open_claims", False))
            for key in ("open", "open_p0_p2"):
                current.pop(key, None)
            state.pop("limit_told", None)
            current["chat_told"] = chat_told
            if had_claims:
                current.update(checked=False, asked=None, place_done=False, folder=f"final-{number}-chat-{chat_told}")
            if current.pop("walk_open", False):
                current.update(asked=None, place_done=False, folder=f"final-{number}-chat-{chat_told}")
                current.pop("repeats", None)
                _drop_walk(current)
            if current.get("red"):
                current.pop("waited", None)
                current.pop("red", None)
        run.save()
        folder = _folder(run, current)
        folder.mkdir(exist_ok=True)
        place_file = folder / stand_place.STAND_FILE
        if not current.get("checked"):
            if record["turns"]:
                turns += _place(run, current, folder)
            jobs += _check_fix(run, record, current, f"fix-round-{number}", place_file)
            current["checked"] = True
            run.save()
        # A review of the fix may have named a scenario too.
        if not current.get("walk") and (_named_scenarios(run) or visible(run)):
            if not _walk_answered(run, record, current, folder):
                turns += _place(run, current, folder)
            turns += _walk(run, record, current, folder)
        if current.get("walk") and not current.get("judged"):
            _judge_recording(run, record, current)
        # Nothing after this needs the machine, and the wait is the longest part.
        stand_place.give_back(place_file)
        common.release_stands([str(work)])
        current["place_done"] = True
        run.save()
        if not current.get("waited"):
            outcome = wait(run)
            jobs += outcome.get("jobs") or []
            turns += outcome.get("turns") or []
            if state.get("pushes", 0) > current["pushes"]:
                # The author resolved a merge or fixed what it broke meanwhile: nobody has seen that head run.
                current["closed"] = True
                run.save()
                continue
            current.update(red=outcome.get("red"), waited=True)
            run.save()
        # The walks of an earlier round are judged by the walk after its fix.
        state["superseded"] = [name for past in rounds[:-1] for name in past.get("recordings", [])]
        not_fixed(run)
        left, skipped = _open(run, record, current), ""
        if current.get("walk"):
            made = evidence.recording(run.dir / current["walk"])
            skipped = str(made["reason"]) if made.get("status") == "skipped" else ""
        decided = current["red"] or any(current["verdicts"][claim["id"]]["verdict"] not in UNDECIDED for claim in left)
        fixable = bool(left or current["red"]) and (decided or current.get("answered"))
        if fixable and may_push(run):
            _ask_fix(run, record, current, left)
            continue
        gaps = current.get("gaps") or []
        # With a defect or a red check open the round stops anyway, and its walk is made after the fix.
        only_cuts = not current["red"] and all(claim["kind"] == "simpler" for claim in left)
        if gaps and only_cuts and not skipped and current.get("repeats", 0) < RECORDING_REPEATS:
            # Only the recording falls short: walked again, with no change to the code and no push.
            current["repeats"] = current.get("repeats", 0) + 1
            _drop_walk(current)
            # Named after the walk the repeats belong to: after an answer their count starts again.
            current.update(asked=None, place_done=False,
                           folder=f"{folder.name.split('-repeat-')[0]}-repeat-{current['repeats']}")
            run.save()
            continue
        limit = f"{state.get('push_limit', MAX_PUSHES)} pushes of code"
        # Nothing open, or only cuts, which stop no run: done.
        if not skipped and not current["red"] and not gaps and leave_open(run, left, current["verdicts"], limit):
            jobs += recheck_left(run)
            not_fixed(run)
            return {"rounds": number, "pushes": state.get("pushes", 0), "jobs": jobs, "turns": turns}
        p0_p2 = any(claim["kind"] == "defect" and claim["severity"] in FIXED_SEVERITIES for claim in left)
        current.update(
            open=True,
            open_claims=bool(left),
            open_p0_p2=p0_p2,
            # With a defect or a red check open the fix goes first, and its walk records what this one lacks.
            walk_open=bool(skipped or gaps and only_cuts) or any(claim["id"].startswith(f"final-{number}") for claim in left),
        )
        run.save()
        lines = [f"- {claim['id']} [{claim['severity']}] {claim['title']}: {current['verdicts'][claim['id']]['verdict']}" for claim in left]
        if skipped:
            lines.append(f"- The scenarios were not walked: {skipped}")
        repeated = f", after {current['repeats']} repeats" if current.get("repeats") else ""
        lines += [f"- The recording still lacks{repeated}: {line}" for line in gaps]
        if current["red"]:
            lines.append(f"- The pull request's checks are red:\n{current['red']}")
        raise common.Stop(f"the pushed change was not handed over. Open after {state.get('pushes', 0)} "
                          f"push{'es' if state.get('pushes', 0) != 1 else ''} of code and {_later_fixes(run)} "
                          f"fix{'es' if _later_fixes(run) != 1 else ''} after the first push:\n" + "\n".join(lines))
