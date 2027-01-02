"""The final check of a develop-task run: what is asked of the pushed change while the repository's checks run on it.

One round is: the place where the pushed head runs, the check of the last fix, the chat's walk of the scenarios with its
recording judged by a job, and the repository's checks. All that a round finds goes into one fix, which is pushed and
gets the same round again. A round holds the chat between the jobs and starts again after a fix, so it is one Python
step that hands the chat its parts with `scheme.ask_chat`; steps of the scheme cannot go back. A head that goes to a fix
anyway is neither walked nor waited for, and a head the run did not push gets a round of its own.
"""

from __future__ import annotations

import re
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
    FIXED_SEVERITIES, RECORDING, REVIEW_DIRS, UNDECIDED, change_base, check_again, confirmed, fix_text, fix_turn,
    last_walk_defects, leave_open, needs_review, not_fixed, recheck_left, review_dirs, review_fix, start_review,
)
from develop_work import (
    CONTRACT_FILE, SCOPE_FILE, _path_owned, commit_owned, contract_of, git, head_of, is_ancestor, merge_owed, read, state_of,
    target_ref, verify_until_green, worktree,
)

# The first push and two rounds of fixes.
MAX_PUSHES = 3
# How often a walk is made again because its recording lacks a case, before the developer is asked.
RECORDING_REPEATS = 2
WARNINGS_FILE = "review-warnings.md"
FIXES = ("The final check of this change found what its author was then asked to fix. The first fix, when there was one, "
         "answers the reviews of the change; the later ones answer what was open on the pushed head.")
# A line the chat writes under the developer's answer (SKILL.md).
NEXT_LINE = r"(?m)^next: *(.+?)\s*$"


def _later_fixes(run: scheme.Run) -> int:
    return len([name for name in (state_of(run).get("final") or {}).get("turns") or [] if name != "fix"])


def may_push(run: scheme.Run, *, names_limit: bool = True) -> bool:
    """Whether the run may push code once more. An answer the developer gave after the limit was named allows one push.
    A fix that changed nothing counts too, or a finding its author denies would be asked about for ever.
    `names_limit`: whether the developer is told of a refusal, so that their next answer is one of those."""
    state, told = state_of(run), common.developer_answer_count(run.data)
    used = max(state.get("pushes", 0), 1 + _later_fixes(run))
    if used < state.get("push_limit", MAX_PUSHES):
        return True
    if told > state.get("limit_told", told):
        state["push_limit"] = used + 1
        state.pop("limit_told")
        run.save()
        return True
    if names_limit:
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


def _has_fix(record: dict[str, Any], current: dict[str, Any]) -> bool:
    """Whether there is something to check: a fix, a head the run did not push, or what an earlier round's review of one
    found."""
    return bool(record["turns"] or current.get("by_hand") or any(past["reviews"] for past in record["rounds"]))


def _check_fix(run: scheme.Run, record: dict[str, Any], current: dict[str, Any], prefix: str, place_file: Path) -> list[dict[str, Any]]:
    """Each claim's own check and the reviews of the fix, at once; the claims and verdicts go into the round."""
    if not _has_fix(record, current):
        # Syncs alone can use up the pushes: there is no fix to check.
        return []
    work, jobs, verdicts = worktree(run), [], current["verdicts"]
    given = confirmed(run, [name for name in review_dirs(run) if name in REVIEW_DIRS])[0]
    earlier = confirmed(run, [name for past in record["rounds"][:-1] for name in past["reviews"]])[0]
    # A round that is checked once more asks again what the review of its fix found. What the developer left stays closed.
    gone = {claim["id"] for claim in record.get("left") or []}
    asked = [*given, *earlier, *(claim for claim in confirmed(run, current["reviews"])[0] if claim["id"] in verdicts)]
    asked = [claim for claim in asked if claim["id"] not in gone]
    current.setdefault("since", _without_target(work, target_ref(run), state_of(run)["reviewed_head"]))
    run.save()
    # A head the run did not push is reviewed whatever it changed; a merge by hand or an empty commit changes nothing.
    by_hand = current.get("by_hand") and git(work, "diff", "--name-only", current["since"], "HEAD").strip()
    review = not current["reviews"] and bool(by_hand or needs_review(work, current["since"]))

    def again() -> None:
        jobs.extend(check_again(run, prefix, asked, verdicts, record["turns"], place_file))

    def reviewed() -> None:
        folders = review_fix(run, prefix, current["since"], FIXES, record["turns"], None, place_file)
        with run.lock:
            current["reviews"] = folders
            run.save()

    common.dispatch_many([again, *([reviewed] if review else [])])
    for claim in confirmed(run, current["reviews"])[0]:
        verdict = {"verdict": "confirmed", "evidence": "new in the review of the fix"}
        # A later review may report what the developer left under a new id: it stays closed under that one too.
        if claim["id"] not in verdicts and any(F.likeness(closed, claim) for closed in record.get("left") or []):
            record["left"].append(claim)
            verdict = {"verdict": "did_not_hold_up", "evidence": "the developer answered to leave it"}
        verdicts.setdefault(claim["id"], verdict)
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


def _check_walk(folder: Path, walked: list[str]) -> None:
    # A walk may say that none is wanted only while nothing was ever walked, so nothing is missing either.
    evidence.check_recording(folder, may_be_needless=not walked)
    # What an earlier walk showed stays to be recorded.
    if evidence.recording(folder).get("status") == "done":
        evidence.check_keeps(folder, walked)


def _walk_answered(run: scheme.Run, record: dict[str, Any], current: dict[str, Any], folder: Path) -> bool:
    """Whether the chat already wrote a walk that holds, or a question of the walk. Neither needs the place any more."""
    if current.get("asked") == "walk" and (run.dir / scheme.QUESTION_FILE).is_file():
        return True
    return scheme._artifact_problem(folder / evidence.EVIDENCE_FILE,
                                    lambda _path: _check_walk(folder, _walked(run, record))) is None


def _walked(run: scheme.Run, record: dict[str, Any]) -> list[str]:
    return evidence.names(run.dir / record["walk"]) if record.get("walk") else []


def _walk_again(current: dict[str, Any], folder: str) -> None:
    """The round walks once more, in `folder`. What its walks showed stays."""
    current.pop("walk", None)
    current.pop("judged", None)
    current.update(asked=None, place_done=False, folder=folder)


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
        lambda path: _check_walk(path.parent, walked))
    status = evidence.recording(folder).get("status")
    current["walk"] = folder.name
    # The walk an answer asked for replaces what the walks before it showed.
    replaces = current.pop("rewalk", False)
    if replaces and status == "skipped" and "limit_told" in state_of(run):
        # The walk an answer asked for was not made, so that answer buys no push for what the old one showed.
        state_of(run)["limit_told"] = common.developer_answer_count(run.data)
    # A walk nobody made shows nothing: the next one keeps what the one before it had, and so does what is listed as open.
    if status == "done":
        current["walks"] = [*([] if replaces else current.get("walks", [])), folder.name]
        record["walk"] = folder.name
    run.save()
    return turns


def _judge_recording(run: scheme.Run, record: dict[str, Any], current: dict[str, Any]) -> None:
    """What is missing changes only here: by a recording somebody watched, or by a walk that is not wanted."""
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
        record.pop("missing", None)
    current["judged"] = True
    run.save()


def _of_reviews(run: scheme.Run, record: dict[str, Any]) -> list[dict[str, Any]]:
    """The claims a fix is made for, of the reviews of the change and of its fixes."""
    names = [name for name in review_dirs(run) if name in REVIEW_DIRS] + [name for item in record["rounds"] for name in item["reviews"]]
    return confirmed(run, names)[0]


def _still_open(claims: list[dict[str, Any]], verdicts: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [claim for claim in claims if verdicts.get(claim["id"], {}).get("verdict", "did_not_hold_up") != "did_not_hold_up"]


def _open(run: scheme.Run, record: dict[str, Any], current: dict[str, Any]) -> list[dict[str, Any]]:
    """The claims that are open on the pushed head: those of the reviews, and what the walks of the last head that was
    walked showed, until a check says that it does not hold."""
    verdicts, shown = current["verdicts"], last_walk_defects(run, record["rounds"])
    for claim in shown:
        verdicts.setdefault(claim["id"], {"verdict": "confirmed", "evidence": "seen in the walk of the pushed head"})
    return _still_open([*_of_reviews(run, record), *shown], verdicts)


def check_next_lines(run: scheme.Run, text: str) -> None:
    """Refuses an answer to the stopped final check with a `next:` line it would not follow, before the answer counts."""
    record = state_of(run).get("final") or {}
    current = (record.get("rounds") or [{}])[-1]
    if not current.get("open"):
        return
    claims, walk = _open(run, record, current), current.get("walk")
    forms = ["next: record", "next: skip walk", "next: fix", *(f"next: leave {claim['id']}" for claim in claims)]
    named = "; ".join(form for form in forms if walk or form != "next: record")
    rest = "\n".join(line for line in text.split("\n") if line.rstrip() not in forms)
    # A line that starts with `next:`, and a directive anywhere, as after a `\n` that reached the answer as two characters.
    if stray := re.search(r"(?im)^(?:[^\w\n]*next *:|.*?next *: *(?:fix|record|skip|leave)\b).*$", rest):
        raise scheme.SchemeError(f"nothing would follow the line \"{stray[0].strip()}\": write each such line alone, from the "
                                 "start of the line, as one of: " + named)
    then = set(re.findall(NEXT_LINE, text))
    if "record" in then and not walk:
        raise scheme.SchemeError("nothing would follow `next: record`: this change was never walked")
    if "record" in then and any(line.startswith("leave ") for line in then):
        raise scheme.SchemeError("`next: record` and `next: leave <id>` do not go together: answer with one of them")
    kept = [claim for claim in claims if f"leave {claim['id']}" not in then
            and not ("skip walk" in then and claim["id"].startswith("final-"))]
    if "fix" in then and not (kept or current.get("red")):
        raise scheme.SchemeError("nothing would follow `next: fix`: this answer leaves no finding and no red check to fix")
    walk_open = (record.get("missing") or walk and evidence.skipped_reason(run.dir / walk)
                 or any(claim["id"].startswith("final-") for claim in claims))
    if "skip walk" in then and ("record" in then or not walk_open):
        raise scheme.SchemeError("nothing would follow `next: skip walk`: it is only for an open walk, without `next: record`")


def _ask_fix(run: scheme.Run, record: dict[str, Any], current: dict[str, Any], left: list[dict[str, Any]]) -> None:
    name = f"fix-{len(record['rounds']) + 1}"
    parts = [fix_text(left, current["verdicts"], again=True)] if left else ["# Fix what is red on the pull request\n"]
    if current.get("red"):
        place = stand_place.read(_folder(run, current) / stand_place.STAND_FILE)
        rerun = (f" Run a red e2e test against {place['url']} before you finish when your job can reach it, and say so when "
                 "you could not; the place still serves the head before your fix, so this proves a change of the test, not of "
                 "the product." if place.get("status") == "ready" else "")
        parts.append("## The pull request's checks are red\n\nFind the cause in their logs (`gh run view --log-failed` reads them) "
                     f"and fix it.{rerun}\n\n{current['red']}\n")
    (run.dir / f"{name}.md").write_text("\n".join(parts), encoding="utf-8")
    current["closed"], record["asking"] = True, name
    run.save()


def _give_back(run: scheme.Run, current: dict[str, Any], place_file: Path) -> None:
    """Nothing later in the round needs the machine."""
    stand_place.give_back(place_file)
    common.release_stands([str(worktree(run))])
    current["place_done"] = True
    run.save()


def _moved(run: scheme.Run) -> bool:
    """Whether the worktree holds a head the run did not push, while no merge of the run is under way."""
    work = worktree(run)
    return head_of(work) != state_of(run)["pushed"] and not merge_owed(run, work)


def _take_head(run: scheme.Run, push: Callable[[scheme.Run], None], label: str) -> list[dict[str, Any]]:
    """Runs the contract's checks on a head the run did not push, as after a merge, and pushes it."""
    state, work = state_of(run), worktree(run)
    # The commits of the target branch, which a merge brings, are not the change's.
    log = git(work, "log", "--format=%H %h %s", f"{state['pushed']}..HEAD", f"^{target_ref(run)}").splitlines()
    hand = {sha: line for sha, _, line in (item.partition(" ") for item in log) if sha not in (state.get("commits") or [])}
    jobs = verify_until_green(run, f"{label}-verify") + commit_owned(run, label)["jobs"]
    push(run)
    # A wait the chat has not judged yet read the old head's checks: the new head gets a wait of its own.
    state["wait_exits"] = state.get("wait_exits", 0) + 1
    if hand:
        files = git(work, "show", "--format=", "--name-only", "-z", *hand).strip("\n").split("\0")
        outside = [path for path in dict.fromkeys(filter(None, files)) if not _path_owned(path, contract_of(run).owned_paths)]
        run.mark(f"The run did not make these commits; it checked and pushed them for a new round: {'; '.join(hand.values())}."
                 + (f" Outside owned_paths: {', '.join(outside)}." if outside else ""))
    return jobs


def final_check(run: scheme.Run, *, visible: Callable[[scheme.Run], bool], wait: Callable[[scheme.Run], dict[str, Any]],
                red_now: Callable[[scheme.Run], str], push: Callable[[scheme.Run], None],
                finish_merge: Callable[[scheme.Run], list[dict[str, Any]]]) -> dict[str, Any]:
    """Goes on until nothing is open on the pushed head. What is undecided, or open when no push is left, is a question.
    `wait` returns what is `red` on the pull request, and `red_now` what is red there already."""
    state = state_of(run)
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
            rounds.append({"verdicts": {}, "reviews": [], "told": told, "chat_told": chat_told, "pushes": state.get("pushes", 0),
                           **({"by_hand": True} if record.pop("by_hand", False) else {})})
        current, number = rounds[-1], len(rounds)
        if current.get("open") and told > current["told"]:
            # The `next:` lines the chat adds under the developer's answer (SKILL.md) say what follows.
            said = next(item["answer"] for item in reversed(common.answers_by(run.data, common.ANSWER_BY_DEVELOPER))
                        if not item.get("scope_question"))
            then = set(re.findall(NEXT_LINE, said))
            current.update(told=told, chat_told=chat_told, open=False)
            if current.get("red"):
                current.pop("waited", None)
                record["red_answered"] = True
            for claim in _open(run, record, current):
                if f"leave {claim['id']}" in then:
                    record.setdefault("left", []).append(claim)
                elif "skip walk" in then and claim["id"].startswith("final-"):
                    state.setdefault("left_open", {})[claim["id"]] = {
                        **claim, "why": "not checked on this head: the developer answered to go on without the walk",
                        "commits": len(state.get("commits") or [])}
                else:
                    continue
                current["verdicts"][claim["id"]] = {"verdict": "did_not_hold_up", "evidence": "closed by the developer's answer"}
            answered = f"final-{number}-answered-{told}"
            if "skip walk" in then:
                wctx.save_yaml_atomic(run.dir / answered / evidence.EVIDENCE_FILE, {"status": "not_needed", "reason": said})
                current.update(walk=answered, judged=True)
                record.pop("missing", None)
            left, walk = _open(run, record, current), current.get("walk")
            if "fix" in then and (left or current.get("red")):
                # On a head the run did not push, the next round says what is left to fix.
                if not _moved(run):
                    # The answer asks for this push, and uses up the one that an answer gives after a named limit.
                    may_push(run)
                    _ask_fix(run, record, current, left)
                    continue
            elif "record" in then or not then:
                current["checked"] = all(claim["id"].startswith("final-") for claim in left)
                if walk and ("record" in then or evidence.skipped_reason(run.dir / walk) or record.get("missing")
                             or any(claim["id"].startswith("final-") for claim in left)):
                    _walk_again(current, answered)
                    current.update(rewalk=True, repeats=0)
            elif "limit_told" in state:
                # Only an answer to fix or to record lets the run push once more.
                state["limit_told"] = told
        elif current.get("open") and chat_told > current.get("chat_told", 0) and not current.get("open_p0_p2"):
            # Open without P0-P2 defects: a chat decision repeats the poll, walk, or non-P0-P2 recheck without pushing.
            state.pop("limit_told", None)
            current.update(chat_told=chat_told, open=False)
            if _open(run, record, current):
                current.update(checked=False, asked=None, place_done=False, folder=f"final-{number}-chat-{chat_told}")
            if (walk := current.get("walk")) and (record.get("missing") or evidence.skipped_reason(run.dir / walk)):
                current.pop("repeats", None)
                _walk_again(current, f"final-{number}-chat-{chat_told}")
            if current.get("red"):
                current.pop("waited", None)
                current.pop("red", None)
        if _moved(run):
            # Neither the checks of the new head nor a worker they call needs the machine.
            common.release_stands([str(worktree(run))])
            jobs += _take_head(run, push, f"by-hand-{number}")
            current["closed"], record["by_hand"] = True, True
            run.save()
            # Written down only now: a stop inside the take-over leaves the round open, and it then looks for its place again.
            _give_back(run, current, _folder(run, current) / stand_place.STAND_FILE)
            continue
        run.save()
        folder = _folder(run, current)
        folder.mkdir(exist_ok=True)
        place_file = folder / stand_place.STAND_FILE
        # A walk that an answer asked for comes before any check. A check after an answer gets the round's earlier place.
        if not current.get("checked") and not current.get("rewalk"):
            if _has_fix(record, current) and not current.get("place_done"):
                turns += _place(run, current, folder)
            jobs += _check_fix(run, record, current, f"fix-round-{number}", place_file)
            # Before the look at the head: what the check found stands when a commit made meanwhile is dropped.
            current.update(checked=True, told=told)
            run.save()
            if _moved(run):
                continue
        # A head that goes to a fix anyway is neither walked nor waited for; the next one is. An answer the developer gave
        # after the check, such as to push a merge, is for the rest of the round.
        found = _still_open(_of_reviews(run, record), current["verdicts"])
        if (told == current["told"] and "open" not in current
                and any(current["verdicts"][claim["id"]]["verdict"] not in UNDECIDED for claim in found)
                and may_push(run, names_limit=False)):
            current["red"] = red_now(run)
            run.mark(f"The pushed head {state['pushed'][:12]} was not walked and its checks were not waited for: the "
                     "check of its fix left findings, so the next fix started at once.")
            _give_back(run, current, place_file)
            _ask_fix(run, record, current, found)
            continue
        # A review of the fix may have named a scenario too.
        if not current.get("walk") and (current.get("rewalk") or _named_scenarios(run) or visible(run)):
            if not _walk_answered(run, record, current, folder):
                turns += _place(run, current, folder)
            turns += _walk(run, record, current, folder)
        if current.get("walk") and not current.get("judged"):
            _judge_recording(run, record, current)
        if not current.get("checked"):
            continue
        if not current.get("walks"):
            # What the walk of an earlier head showed, when this head was not walked.
            unasked = [claim for claim in last_walk_defects(run, rounds) if claim["id"] not in current["verdicts"]]
            jobs += check_again(run, f"fix-round-{number}", unasked, current["verdicts"], record["turns"], place_file)
        # The wait is the longest part.
        _give_back(run, current, place_file)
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
        if _moved(run):
            continue
        # Only the walks that still count are judged: not those of an earlier head once a later one was walked, nor replaced ones.
        shown = next((past["walks"] for past in reversed(rounds) if past.get("walks")), [])
        state["superseded"] = [name for past in rounds for name in past.get("recordings", [])
                               if name.removesuffix(RECORDING) not in shown]
        not_fixed(run)
        left, walk, gaps = _open(run, record, current), current.get("walk"), record.get("missing") or []
        skipped = evidence.skipped_reason(run.dir / walk) if walk else ""
        decided = current["red"] or any(current["verdicts"][claim["id"]]["verdict"] not in UNDECIDED for claim in left)
        if decided and may_push(run):
            _ask_fix(run, record, current, left)
            continue
        # With a defect or a red check open the round stops anyway, and its walk is made after the fix.
        only_cuts = not current["red"] and all(claim["kind"] == "simpler" for claim in left)
        if walk and only_cuts and gaps and not skipped and current.get("repeats", 0) < RECORDING_REPEATS:
            # Only the recording falls short: walked again, with no change to the code and no push.
            current["repeats"] = current.get("repeats", 0) + 1
            # Named after the walk the repeats belong to: a walk that an answer asked for starts their count again.
            _walk_again(current, f"{walk.split('-repeat-')[0]}-repeat-{current['repeats']}")
            run.save()
            continue
        # Nothing open, or only cuts, which stop no run: done.
        if not skipped and not current["red"] and not gaps and leave_open(
                run, left, current["verdicts"], f"{state.get('push_limit', MAX_PUSHES)} pushes of code"):
            jobs += recheck_left(run)
            not_fixed(run)
            return {"rounds": number, "pushes": state.get("pushes", 0), "jobs": jobs, "turns": turns}
        current.update(open=True, open_p0_p2=any(claim["kind"] == "defect" and claim["severity"] in FIXED_SEVERITIES for claim in left))
        run.save()
        lines = [f"- {claim['id']} [{claim['severity']}] {claim['title']}: {current['verdicts'][claim['id']]['verdict']}" for claim in left]
        if skipped:
            lines.append(f"- The scenarios were not walked: {skipped}")
        repeated = f", after {current['repeats']} repeats" if current.get("repeats") else ""
        lines += [f"- The recording still lacks{repeated}: {line}" for line in gaps]
        if current["red"]:
            lines.append(f"- The pull request's checks are red:\n{current['red']}")
        fix = "`next: fix` (the run makes one more fix and pushes it), " if left or current["red"] else ""
        skip = "`next: skip walk`, " if skipped or gaps or any(claim["id"].startswith("final-") for claim in left) else ""
        again = ", `next: record` (walk again)" if walk else ""
        lines.append(f"What follows the answer is said by lines under it: {fix}{skip}`next: leave <id>`{again}.")
        raise common.Stop(f"the pushed change was not handed over. Open after {state.get('pushes', 0)} "
                          f"push{'es' if state.get('pushes', 0) != 1 else ''} of code and {_later_fixes(run)} "
                          f"fix{'es' if _later_fixes(run) != 1 else ''} after the first push:\n" + "\n".join(lines))
