"""The steps of brainstorm-task: the request, the goal and the research by the chat, a
blind approach on the other vendor, the Scope, a challenge that tries to build from the
Scope alone, the decisions and the report.

The chat writes every artifact but `approaches.md` and the challenge; Python checks them
and files the Scope where develop-task and post-scope find it.
"""

from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path
from typing import Any

import yaml

import contract as C
import scheme
import steps_common as common
import steps_review
import workflow_context as wctx

PROG = "agent-brainstorm"
REPORT_KIND = "brainstorm"
JOBS_DIR = "jobs"
MODES = ("autopilot", "interactive")
SCOPE_FILE = "scope.md"
BASELINE_FILE = "baseline-scope.md"
GUESSES_FILE = "guesses.yaml"
CHALLENGE_DIR = "challenge"
CHALLENGE_CONTRACT = f"{CHALLENGE_DIR}/contract.yaml"
APPROVE_FILE = "approve.yaml"
# Challenge builds the contract from the Scope alone, without the tracker.
TRACKER_LINE = " Read the ticket and its comments in the tracker with your own tools."
# Nor does it save the ticket's media, so it is not told to, and the contract's form has no media for it.
MEDIA_TEXT = re.compile(r"\nWhen you read it, save its screenshots.*?(?=\n\n)|\nmedia:[^\n]*\n  - media/<file>", re.S)
VISUAL_CHOICE = re.compile(r"^\W*visual choice\W*:\W*(yes|no)\b", re.IGNORECASE | re.MULTILINE)
SCOPE_SECTIONS = ("Goal", "Requirements", "Validation", "Technical approach")
REPORT_SECTIONS = ("Verdict", "Problem and how it will work", "Why this way", "Needs from you", "Suggestions")
APPROACHES_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["approaches"],
    "properties": {"approaches": {"type": "string"}},
}
CHALLENGE_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["contract", "pr_body", "guesses"],
    "properties": {
        "contract": {"type": "string"},
        "pr_body": {"type": "string"},
        "guesses": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["what", "why"],
            "properties": {"what": {"type": "string"}, "why": {"type": "string"}},
        }},
    },
}
OPTIONS: list[tuple[str, dict[str, Any]]] = [
    ("--mode", {"choices": MODES, "default": "autopilot",
                "help": "autopilot decides and marks its decisions; interactive asks the developer"}),
    ("--request-file", {"help": "the developer's request, word for word"}),
    ("--notes-file", {"help": "notes from whoever started the run"}),
]


def _state(run: scheme.Run) -> dict[str, Any]:
    return run.data.setdefault("brainstorm", {})


def _read(path: str | Path | None) -> str:
    return Path(path).read_text(encoding="utf-8").strip() if path and Path(path).is_file() else ""


def _ticket_text(run: scheme.Run, ticket: str | None) -> str:
    parts = ["# The request"]
    for title, name in (("Request", "request_file"), ("Notes", "notes_file")):
        text = _read(run.option(name))
        if text:
            parts.append(f"## {title}\n\n{text}")
    if ticket:
        record = wctx.ticket_record_context(ticket)
        parts.append(f"## Ticket {ticket}\n\n{wctx.TICKET_READING}")
        if record.get("available") and record.get("content"):
            parts.append(wctx.fence_untrusted(str(record["content"]), "ticket record"))
    return "\n\n".join(parts) + "\n"


def _context_text(run: scheme.Run, snap: dict[str, Any], scope_path: Path, baseline: Path | None) -> str:
    return "\n".join([
        "# The run",
        "",
        f"- Mode: {run.option('mode', 'autopilot')}",
        f"- Repository: {snap['repo_root']}",
        f"- Base: {snap['base_ref']}, Base-SHA {snap['base_sha'] or 'unknown'}"
        + (f", the checkout is {snap['base_behind_count']} commits behind it" if snap.get("base_behind") else ""),
        f"- The Scope is filed at {scope_path} when the run ends.",
        f"- Earlier Scope of this ticket: {baseline}" if baseline else "- Earlier Scope of this ticket: none",
        "",
    ])


def context(run: scheme.Run, step: scheme.Step) -> dict[str, Any]:
    try:
        target = wctx.parse_target(run.data.get("target"))
        snap = wctx.git_snapshot(run.workspace)
    except ValueError as error:
        raise common.StepFailed(str(error)) from error
    ticket = target.get("ticket")
    slug = ticket or wctx.safe_slug(str(run.data.get("target") or ""), "brainstorm")
    folder = wctx.ensure_reports_dir(snap["repo_root"], prefer_main_checkout=True)
    scope_path = folder / f"{wctx.utc_now()[:10]}-{wctx.safe_slug(slug, 'scope')}-scope.md"
    baseline = wctx.find_local_scope_file(run.workspace, ticket)
    if baseline:
        shutil.copyfile(baseline, run.dir / BASELINE_FILE)
    (run.dir / "ticket.md").write_text(_ticket_text(run, ticket), encoding="utf-8")
    (run.dir / "context.md").write_text(_context_text(run, snap, scope_path, baseline), encoding="utf-8")
    _state(run).update(repo=snap["repo_root"], base_ref=snap["base_ref"], base_sha=snap["base_sha"],
                       base_behind=bool(snap.get("base_behind")),
                       scope_path=str(scope_path), slug=str(slug).lower())
    run.data.update(ticket=ticket, chat_id=f"scheme-{run.dir.name}")
    run.save()
    common.ticket_take(ticket, "brainstorm", run.data.get("project"), snap["repo_root"], run.data["chat_id"])
    return {"base": snap["base_ref"], "base_sha": snap["base_sha"], "baseline": str(baseline) if baseline else None}


def _visual_choice(run: scheme.Run) -> bool:
    found = VISUAL_CHOICE.search(_read(run.dir / "research.md"))
    return bool(found) and found.group(1).lower() == "yes"


def _check_research(run: scheme.Run) -> None:
    if not VISUAL_CHOICE.search(_read(run.dir / "research.md")):
        raise ValueError("research.md has no line `Visual choice: yes` or `Visual choice: no`")


def _reader_copy(run: scheme.Run) -> dict[str, Any]:
    state = _state(run)
    if state.get("base_behind") and state.get("base_sha"):
        return {"ephemeral_copy": True, "ref": state["base_sha"]}
    return {}


def approaches(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    ticket = _read(run.dir / "ticket.md")
    parts = [job.text.read_text(encoding="utf-8").strip(), ticket if job.tracker else wctx.without_tracker(ticket),
             _read(run.dir / "goal.md"),
             scheme.answers_text(run)]
    summary = common.dispatch(run.dir / JOBS_DIR, job, "approaches", "\n\n".join(filter(None, parts)) + "\n",
                              workspace=_state(run)["repo"], output_schema=APPROACHES_SCHEMA, **_reader_copy(run))
    output = steps_review._output(run, summary)
    (run.dir / "approaches.md").write_text(str(output["approaches"]).strip() + "\n", encoding="utf-8")
    _state(run)["fresh_plan"] = True
    run.save()
    return {"jobs": [common.job_record(summary)]}


def _has_section(text: str, name: str) -> bool:
    return bool(re.search(rf"^\W*{re.escape(name)}\b", text, re.IGNORECASE | re.MULTILINE))


def _check_scope(run: scheme.Run) -> None:
    state, text = _state(run), _read(run.dir / SCOPE_FILE)
    header = wctx.parse_scope_header(text)
    problems = [f"no {name} section" for name in SCOPE_SECTIONS if not _has_section(text, name)]
    if state.get("base_sha") and header["base_sha"] != state["base_sha"]:
        problems.append(f"the header needs `Base-SHA: {state['base_sha']}`")
    if not header["owning_modules"]:
        problems.append("the header needs `Owning-modules:` with the paths of the modules that change")
    expected = "yes" if state.get("fresh_plan") else "no"
    if header["fresh_plan_checked"] != (expected == "yes"):
        problems.append(f"the header needs `Fresh-plan-checked: {expected}`")
    if problems:
        raise ValueError("scope.md: " + "; ".join(problems))


def _contract_problem(run: scheme.Run, text: str, body: str) -> str | None:
    path = run.dir / CHALLENGE_CONTRACT
    path.parent.mkdir(exist_ok=True)
    path.write_text(text.strip() + "\n", encoding="utf-8")
    (path.parent / "pr-body.md").write_text(body.strip() + "\n", encoding="utf-8")
    try:
        C.load(path, Path(_state(run)["repo"]))
    except C.ContractError as error:
        return str(error)
    return None


def challenge(run: scheme.Run, step: scheme.Step, job: common.Job) -> dict[str, Any]:
    form = MEDIA_TEXT.sub("", _read(scheme.load("develop-task").root / "steps" / "contract.md").replace(TRACKER_LINE, ""))
    parts = [job.text.read_text(encoding="utf-8").strip(), "# How develop-task asks for the contract",
             form, "# The Scope", _read(run.dir / SCOPE_FILE), scheme.answers_text(run)]
    summary = common.dispatch(run.dir / JOBS_DIR, job, "challenge", "\n\n".join(filter(None, parts)) + "\n",
                              workspace=_state(run)["repo"], output_schema=CHALLENGE_SCHEMA, **_reader_copy(run))
    output = steps_review._output(run, summary)
    guesses = [{"id": f"G{index}", "what": item["what"].strip(), "why": item["why"].strip()}
               for index, item in enumerate(output["guesses"], 1)]
    problem = _contract_problem(run, str(output["contract"]), str(output["pr_body"]))
    if problem:
        guesses.append({"id": f"G{len(guesses) + 1}", "what": "a contract that develop-task accepts",
                        "why": f"the contract written from the Scope alone was refused: {problem}"})
    (run.dir / GUESSES_FILE).write_text(yaml.safe_dump({"guesses": guesses}, sort_keys=False, allow_unicode=True),
                                        encoding="utf-8")
    return {"jobs": [common.job_record(summary)], "guesses": len(guesses)}


def _guess_ids(run: scheme.Run) -> list[str]:
    path = run.dir / GUESSES_FILE
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    return [str(item["id"]) for item in (data or {}).get("guesses") or []]


def _approve_data(run: scheme.Run) -> dict[str, Any]:
    try:
        data = yaml.safe_load((run.dir / APPROVE_FILE).read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"{APPROVE_FILE} is not YAML: {error}") from error
    if not isinstance(data, dict):
        raise ValueError(f"{APPROVE_FILE} must be a mapping with holes, decisions and questions")
    return data


def _unanswered(data: dict[str, Any]) -> list[str]:
    questions = data.get("questions") or []
    if not isinstance(questions, list) or not all(isinstance(item, dict) and item.get("question") for item in questions):
        raise ValueError("questions must be a list of {question, answer}")
    return [str(item["question"]).strip() for item in questions if not str(item.get("answer") or "").strip()]


def _check_approve(run: scheme.Run) -> None:
    _check_scope(run)
    data = _approve_data(run)
    holes = data.get("holes") or {}
    if not isinstance(holes, dict):
        raise ValueError("holes must map each guess id to how the Scope closes it")
    missing = [ident for ident in _guess_ids(run) if not str(holes.get(ident) or "").strip()]
    if missing:
        raise ValueError(f"holes has no answer for {', '.join(missing)}; close each in scope.md or say why it stays open")
    if not isinstance(data.get("decisions") or [], list):
        raise ValueError("decisions must be a list")
    open_questions = _unanswered(data)
    if open_questions and run.option("mode") == "interactive":
        text = "\n\n".join(f"{index}. {question}" for index, question in enumerate(open_questions, 1))
        (run.dir / scheme.QUESTION_FILE).write_text(text + "\n", encoding="utf-8")
        raise common.Stop(text)


def _check_report(run: scheme.Run) -> None:
    report = _read(run.dir / scheme.REPORT_FILE)
    missing = [name for name in REPORT_SECTIONS if f"### {name}" not in report]
    if missing:
        raise ValueError(f"the report has no section {', '.join(missing)}; keep every section, `none` when empty")


def _criteria_files() -> list[Path]:
    root = scheme.load("review-task").root / "criteria"
    return [root / name for name in steps_review.CRITERIA]


def _references(run: scheme.Run, *names: str) -> list[Path]:
    return [run.scheme.root / "references" / name for name in names]


def _interactive(run: scheme.Run) -> list[Path]:
    return _references(run, "interactive.md", "explaining.md") if run.option("mode") == "interactive" else []


CONDITIONS = {"visual_choice": _visual_choice}
STEPS = {"context": context}
AGENTS = {"approaches": approaches, "challenge": challenge}
VALIDATORS = {"research": _check_research, "scope": _check_scope, "approve": _check_approve,
              "report": _check_report}
CHAT_FILES = {
    "goal": lambda run: [run.dir / "context.md", run.dir / "ticket.md", run.dir / BASELINE_FILE,
                         *_interactive(run)],
    "research": lambda run: [run.dir / "context.md", run.dir / "ticket.md", run.dir / "goal.md", *_criteria_files()],
    "mockup": lambda run: [run.dir / "goal.md", run.dir / "research.md", run.dir / "approaches.md",
                           run.scheme.root.parent / "ui-mockup" / "SKILL.md"],
    "scope": lambda run: [run.dir / "context.md", run.dir / "ticket.md", run.dir / "goal.md", run.dir / "research.md",
                          run.dir / "approaches.md", run.dir / "mockup.md", run.dir / BASELINE_FILE,
                          *_criteria_files(), *_references(run, "report-and-scope.md", "revision-and-slices.md")],
    "approve": lambda run: [run.dir / "context.md", run.dir / SCOPE_FILE, run.dir / GUESSES_FILE,
                            run.dir / CHALLENGE_CONTRACT, *_interactive(run)],
    "report": lambda run: [run.dir / "context.md", run.dir / "ticket.md", run.dir / "goal.md", run.dir / "research.md",
                           run.dir / "approaches.md", run.dir / "mockup.md", run.dir / SCOPE_FILE,
                           run.dir / APPROVE_FILE, run.dir / scheme.RUN_FILE, run.scheme.root / "SKILL.md",
                           *_references(run, "report-and-scope.md", "explaining.md")],
}


def stop_report(run: scheme.Run, status: str, text: str) -> str:
    question = text if status == "needs_user_input" else "none"
    scope = _state(run).get("scope_path") if (run.dir / SCOPE_FILE).is_file() else None
    sections = {
        "Verdict": f"cannot tell: the run ended as {status} before its report"
                   + ("" if question != "none" or not text.strip() else f": {text.strip().splitlines()[0]}")
                   + (f"; the Scope so far is {scope}" if scope else "") + ".",
        "Problem and how it will work": "none",
        "Why this way": "none",
        "Needs from you": question,
        "Suggestions": "none",
    }
    return "\n".join(f"### {name}\n\n{body}\n" for name, body in sections.items())


def _file(run: scheme.Run) -> None:
    """The Scope goes to the repository's report folder, where develop-task and post-scope
    look for it, and the report next to it."""
    state = _state(run)
    scope = run.dir / SCOPE_FILE
    if scope.is_file() and state.get("scope_path"):
        target = Path(state["scope_path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(scope, target)
        run.data["scope_path"] = str(target)
    report = Path(run.data.get("report_path") or "")
    if report.is_file() and state.get("scope_path"):
        folder = Path(state["scope_path"]).parent
        copy = common.unique_path(folder, f"{wctx.utc_now()[:10]}-{wctx.safe_slug(state['slug'], 'brainstorm')}-brainstorm")
        shutil.copyfile(report, copy)
        state["report_copy"] = str(copy)
        run.data["report_copy"] = str(copy)


def finish(run: scheme.Run, status: str) -> None:
    common.ticket_release(run.data.get("ticket"), f"brainstorm {status}", run.data.get("chat_id") or "")
    if status != "completed":
        return
    try:
        _file(run)
    except OSError as error:
        run.warn([f"the Scope or the report was not filed: {error}"])


def launch(args: argparse.Namespace) -> int | None:
    for name in ("request_file", "notes_file"):
        value = getattr(args, name, None)
        if value:
            setattr(args, name, str(Path(value).expanduser().resolve()))
    return None
