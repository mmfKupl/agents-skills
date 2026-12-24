"""What every scheme shows its jobs about a task: the ticket, the Scope and the owner's decisions,
and the step in which an agent solves the task by itself before it sees anyone's solution."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import replacing
import scheme
import steps_common as common
import workflow_context as wctx

BLIND_TICKET_READING = (
    "Read the ticket in the tracker for the problem, goal, requirements, and any linked Scope/spec only. "
    "Ignore any `Solution` or implementation section, PR links, and earlier review findings; do not read "
    "ticket comments unless the description has no requirements or explicitly points to a requirement decision "
    "in comments."
)
YARDSTICK = """\
## What to judge the change by

What the change must do comes from the ticket, its comments and the Scope. The request, the Scope and the notes
are also material to test: when one of them asks for something that breaks a user, a caller or stored data, the
change that does it is wrong, and the claim says where it was asked for. The checks and criteria an author wrote
for the work, such as a contract or a plan, say how it was built, not what is required. A decision under
`Decisions already taken` is settled."""
SOLUTION_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["approach"],
    "properties": {"approach": {"type": "string"}},
}
SCOPE_SECTIONS = (
    "Goal", "Requirements", "Validation", "Technical approach", "Output contract", "Implementation constraints",
    "Delivery slices", "Out of scope", "Skipped by default", "Later work", "Open questions", "Assumptions",
    "UI mockups", "Changes from previous version", "Changed in its modules since this Scope was written", "Solution",
)
# The parts of a Scope that show somebody's solution.
SCOPE_SOLUTION = (
    "ui mockups", "changes from previous version", "changed in its modules since this scope was written", "solution",
)
REQUEST_SOLUTION = ("solution", "findings", "review findings")
# The five points of a technical approach say what changes and what comes with it; they stay. Its places in the code
# are hints where to start, under a label of their own such as `Key places in the code:` or `At most these places matter:`.
SCOPE_POINTS = re.compile(
    r"\W*(?:\d+[.)]\W*)?(?:parts that (?:do not )?change|not changed|data(?: and migrations?)?|configuration|contracts?|"
    r"rollout|rollback)[*_`]*\s*(?::|$)", re.I)
_COUNT, _WHERE = r"(?:at most |the |these |three |four |or )*", r"(?: in (?:the )?code(?:base)?| (?:that )?matter)"
CODE_PLACES = re.compile(
    rf"\s*(?P<lead>#+\s+|[-*+]\s+|\d+[.)]\s+)?[*_`]*(?:{_COUNT}(?:key |main |code )+(?:places|locations){_WHERE}*"
    rf"|{_COUNT}places{_WHERE}+|where to (?:start|look|begin){_WHERE}?)(?:\s*\([^)]*\))?[*_`]*\s*(?::|$)", re.I)
SCOPE_HEADING = re.compile(
    rf"^(?:(?P<marks>#{{1,6}})\s*(?P<title>.+)|(?:\*\*)?(?P<label>{'|'.join(map(re.escape, SCOPE_SECTIONS))})\b[^:\n]{{0,30}}:.*)$", re.I)
REQUEST_HEADING = re.compile(
    rf"^(?:(?P<marks>#{{1,6}})\s*(?P<title>.+)|(?:\*\*)?(?P<label>{'|'.join(map(re.escape, REQUEST_SOLUTION))})\b[^:\n]{{0,30}}:.*)$", re.I)
_LIST_ITEM = re.compile(r"^(?P<indent>\s*)(?:[-*+]|\d+[.)])\s+(?P<rest>.+)$")
_FILE_PATH = re.compile(
    r"^(?:(?:\.{0,2}/)?(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z][A-Za-z0-9]{0,7}"
    r"|[A-Za-z0-9_-]+\.(?:py|ts|tsx|js|jsx|mjs|cjs|java|kt|go|rs|rb|php|cs|c|h|cpp|hpp|swift|scala|sql|sh|yaml|yml|json|toml|xml|html|css|scss|md|vue|svelte))$"
)


def read(path: str | Path | None) -> str:
    return Path(path).read_text(encoding="utf-8").strip() if path and Path(path).is_file() else ""


def scope_text(workspace: str, ticket: str | None, scope_file: str | None = None) -> str:
    """The Scope whole: the file the run was given, else the newest local Scope of the ticket."""
    if scope_file:
        if not Path(scope_file).is_file():
            raise common.StepFailed(f"the Scope {scope_file} does not exist")
        return read(scope_file)
    return read(wctx.find_local_scope_file(workspace, ticket))


def _titles(line: str) -> tuple[int, str] | None:
    """The level and the lowercase title of a line that starts a section of a Scope."""
    match = SCOPE_HEADING.match(line)
    return (len(match.group("marks") or ""), (match.group("title") or match.group("label")).strip(" *`:").lower()) if match else None


def scope_sections(scope: str) -> set[str]:
    """Which of the known sections a text has, in lowercase."""
    found = {title for title in map(_titles, scope.splitlines()) if title}
    return {name.lower() for name in SCOPE_SECTIONS if any(title.startswith(name.lower()) for _level, title in found)}


def _starts_with_file_path(text: str) -> bool:
    stripped = text.lstrip(" *`_\"'([")
    if re.match(r"^https?://", stripped, re.I):
        return False
    token = re.split(r'[\s`*",;:()\[\]—–]+', stripped, maxsplit=1)[0].rstrip("*_`.")
    return bool(token and _FILE_PATH.fullmatch(token))


def _drop_path_lists(lines: list[str]) -> list[str]:
    """Drops any non-point label inside Technical approach whose list mostly starts with file paths."""
    if len(lines) <= 1:
        return lines
    out = [lines[0]]
    i = 1
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        is_bullet = bool(_LIST_ITEM.match(line))
        is_label = (bool(stripped) and not SCOPE_POINTS.match(line)
                    and (stripped.startswith("#") or stripped.rstrip(" *_`").endswith(":")))
        if not is_label:
            out.append(line)
            i += 1
            continue
        j = i + 1
        if j < len(lines) and not lines[j].strip():
            j += 1
        items, path_items, end = 0, 0, j
        label_indent = len(line) - len(line.lstrip())
        min_indent = label_indent + 1 if is_bullet else label_indent
        while end < len(lines):
            cur = lines[end]
            if not cur.strip():
                if end + 1 < len(lines):
                    nxt = _LIST_ITEM.match(lines[end + 1])
                    if nxt and len(nxt.group("indent")) >= min_indent:
                        end += 1
                        continue
                break
            match = _LIST_ITEM.match(cur)
            if match and len(match.group("indent")) >= min_indent:
                items += 1
                if _starts_with_file_path(match.group("rest")):
                    path_items += 1
                end += 1
            elif items and (len(cur) - len(cur.lstrip())) > min_indent and not cur.lstrip().startswith("#"):
                end += 1
            else:
                break
        if items and path_items * 2 > items:
            i = end
        else:
            out.append(line)
            i += 1
    return out


def without_code_places(approach: list[str]) -> list[str]:
    """The lines of a technical approach without the places in the code it names as hints."""
    kept: list[str] = []
    place: re.Match[str] | None = None
    blank = False
    for line in approach:
        indent, bullet = len(line) - len(line.lstrip()), re.match(r"\s*(?:[-*+]|\d+[.)])\s", line)
        found = CODE_PLACES.match(line)
        if found:
            place, start, lead, listed = found, indent, (found["lead"] or "").strip(), line.rstrip(" *_`").endswith(":")
        elif place and line.strip() and (
                line.startswith("#") and not (lead and line.startswith(f"{lead}#")) or SCOPE_POINTS.match(line)
                or not lead.startswith("#") and indent <= start and (
                    bullet and (lead or not listed) or not bullet and (blank or line.lstrip().startswith("**")))):
            place = None
        blank = not line.strip()
        if not place:
            kept.append(line)
    return _drop_path_lists(kept)


def without_solution(scope: str) -> str:
    """The Scope for an agent that has to solve the task itself: without somebody's solution, mockups and history, and
    without the places in the code. The points of the technical approach are part of the task and stay."""
    kept: list[str] = []
    approach: list[str] | None = None
    dropped_level: int | None = None
    approach_level = 0
    for line in scope.splitlines():
        level, title = _titles(line) or (0, "")
        known = title.startswith(tuple(map(str.lower, SCOPE_SECTIONS)))
        if title and dropped_level is not None and ((dropped_level == 0 and level > 0) or level <= dropped_level or known):
            dropped_level = None
        if title and approach is not None and (level and level <= approach_level or known):
            kept += without_code_places(approach)
            approach = None
        if title.startswith("technical approach"):
            approach, approach_level = [], level
        elif title.startswith(SCOPE_SOLUTION):
            dropped_level = level if dropped_level is None else min(dropped_level, level)
        if dropped_level is None:
            (kept if approach is None else approach).append(line)
    return "\n".join(kept + without_code_places(approach or [])).strip()


def _header_key(line: str) -> str:
    key, sep, _val = line.strip().partition(":")
    return key.strip(" *`#-").lower() if sep else ""


def without_base_sha(scope: str) -> str:
    """Removes `Base-SHA:` header lines so no job mistakes an old Scope SHA for the change base."""
    return "\n".join(line for idx, line in enumerate(scope.splitlines())
                     if not (idx < 40 and _header_key(line) == "base-sha")).strip()


def _without_request_sections(text: str) -> str:
    """Drops Solution and Findings sections from a request file while keeping requirement comments intact."""
    kept: list[str] = []
    dropped_level: int | None = None
    for line in text.splitlines():
        match = REQUEST_HEADING.match(line)
        level, title = ((len(match.group("marks") or ""), (match.group("title") or match.group("label")).strip(" *`:").lower())
                        if match else (0, ""))
        if title and dropped_level is not None and ((dropped_level == 0 and level > 0) or level <= dropped_level):
            dropped_level = None
        if title.startswith(REQUEST_SOLUTION):
            dropped_level = level if dropped_level is None else min(dropped_level, level)
        if dropped_level is None:
            kept.append(line)
    return "\n".join(kept).strip()


def scope_part(scope: str) -> str:
    return f"## The Scope of this task\n\n<scope>\n{without_base_sha(scope)}\n</scope>"


def saved_ticket_part(text: str) -> str:
    """The ticket as a chat saved it, for a job whose tools do not reach the tracker."""
    return f"## The ticket, word for word\n\n{wctx.fence_untrusted(text, 'ticket')}"


def request_text(*, ticket: str | None, request: str = "", scope: str = "", decisions: str = "", notes: str = "",
                 change: str = "", ticket_text: str = "", judging: bool = False, find_ticket: bool = False,
                 tracker: bool = True) -> str:
    """The task as a job reads it. A request file or a saved `ticket_text` never replaces the ticket: the job reads
    it in the tracker itself, unless `tracker` is off. `judging` adds what the change is judged by, `find_ticket`
    asks for the ticket when none was given, and `change` names the pull request or the branch."""
    parts = ["# The request"]
    parts += [f"## {title}\n\n{text}" for title, text in
              (("Request", request), ("Notes", notes), ("Decisions already taken", decisions)) if text]
    parts += [change] if change else []
    if ticket:
        parts.append(f"## Ticket {ticket}" + (f"\n\n{wctx.TICKET_READING}" if tracker else ""))
        if not judging:
            record = wctx.ticket_record_context(ticket)
            if record.get("available") and record.get("content"):
                parts.append(wctx.fence_untrusted(str(record["content"]), "ticket record"))
    elif judging or find_ticket:
        parts.append(wctx.TICKET_FINDING)
    parts += [saved_ticket_part(ticket_text)] if ticket_text else []
    parts += [scope_part(scope)] if scope else []
    parts += [YARDSTICK] if judging else []
    return "\n\n".join(parts) + "\n"


def blind_request_text(*, ticket: str | None, request: str = "", scope: str = "", change: str = "") -> str:
    """The task for an independent solution: what was asked and nothing that would steer it to somebody's shape,
    so no notes, decisions, ticket history or pull request description, and no code places or solution from the Scope."""
    request = _without_request_sections(request)
    parts = ["# The request", *([f"## Request\n\n{request}"] if request else []), *([change] if change else [])]
    parts.append(f"## Ticket {ticket}\n\n{BLIND_TICKET_READING}" if ticket else wctx.TICKET_FINDING)
    scope = without_solution(scope)
    parts += [scope_part(scope)] if scope else []
    return "\n\n".join(parts) + "\n"


def job_output(run: scheme.Run, summary: dict[str, Any]) -> Any:
    run.warn(common.warnings_of([summary]))
    problem = common.job_problem(summary)
    if problem and common.stops_run(summary):
        raise common.Stop(f"the {summary.get('job')} job stopped: {problem}")
    if problem:
        raise common.StepFailed(problem)
    return summary["output"]


def dispatch_solution(run: scheme.Run, job: common.Job, jobs_dir: Path, name: str, request: str, *, workspace: str,
                      extra: tuple[str, ...] = (), **copy: Any) -> dict[str, Any]:
    """One agent solves the task by itself, from the request and the repository without the change."""
    body = request if job.tracker else wctx.without_tracker(request).replace(BLIND_TICKET_READING, "")
    parts = [read(job.text), body.strip(), *extra, common.answers_text(run)]
    return replacing.dispatch(run, job, name, "The independent solution", lambda job, name: common.dispatch(
        jobs_dir, job, name, "\n\n".join(filter(None, parts)) + "\n", workspace=workspace, output_schema=SOLUTION_SCHEMA, **copy))


def solution_text(run: scheme.Run, summary: dict[str, Any]) -> str:
    return str(job_output(run, summary)["approach"]).strip() + "\n"
