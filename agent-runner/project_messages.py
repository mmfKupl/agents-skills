"""The texts that a project chat shows the developer as they are.

The scripts fill these and print them, so that a chat does not compose the same message
anew each time. The texts below are the English ones. A file `messages.yaml` replaces any
of them: the ready one next to the project-master skill, and over it one that the
developer saved in the projects folder of the machine.
"""

from __future__ import annotations

import os
import string
from pathlib import Path
from typing import Any

import agent_projects as projects
import installed
from agent_projects import ProjectsError

MESSAGES_VARIABLE = "AGENT_PROJECTS_MESSAGES"

DEFAULTS: dict[str, Any] = {
    # How a step is called in a message: by the skill it runs, or by the kind of its report.
    "steps": {},
    # That a step is ready, and that it has started, by the same names, where `step_ready` and `step_started` do not fit.
    "ready_steps": {},
    "started_steps": {},
    # How a step is called in a status line of the news, by its skill or the kind of its report.
    "status_steps": {"review-task": "review", "review": "review", "brainstorm-task": "brainstorm",
                     "brainstorm": "brainstorm", "develop-task": "develop", "develop-please": "develop",
                     "develop": "develop", "develop-draft": "draft", "draft": "draft", "note": "check",
                     "cross-review": "analysis", "analysis": "analysis"},
    # The section of a report that says how the step ended; the first one found is shown.
    "outcome_sections": ["Verdict"],

    # One ticket in one line. `{ticket}` is the number, as a link when the address is known.
    "ticket": '{ticket} "{title}": {where}',
    "ticket_untitled": "{ticket}: {where}",
    # The same line for a notification on the phone, which shows no markdown.
    "notify_ticket": "{ticket}: {where}",
    "step_unknown": "a run",
    # A step with the few words that say what this run of it does.
    "step_about": "{step} ({about})",
    "where_held": "{step} waits for your word to start",
    "where_waiting": "{step} is in the queue",
    "where_starting": "{step} is starting",
    "where_checking": "a comment is being sorted",
    "where_sorting": "a check decides what to start",
    "where_started": "{step} is going",
    "where_failed": "{step} failed",
    "where_ready": "{step} report is ready",
    # The same in a list of tickets, where the report can be opened from the line.
    "where_ready_link": "{step} [report]({link}) is ready",
    "where_question": "{step} stopped with a question",
    "where_no_report": "{step} ended without a report",
    "where_chat": "a chat works on it: {chats}",
    "where_nothing": "nothing started here",
    "where_open": "{where}, its chat is open: {chat}",

    # The date and time on top of every message: of what it tells, or of now for the
    # state of a project or of a ticket.
    "stamp": "{year}-{month}-{day} {time}",

    # The state of a project: `agent-projects board <project>`.
    "board_project": "Project {project}: {covers}.",
    "covers_linear": "the Linear project {name}",
    "covers_tickets": "the tickets {tickets}",
    "covers_assignee": "every ticket assigned to you",
    "covers_none": "no tickets named yet",
    "covers_and": " and ",
    "board_triggers": "Triggers:",
    # Only the triggers that are on are listed.
    "trigger_on": "- {trigger}: {about}",
    # A list of tickets: what stands over it, such as the head of a table, and one
    # ticket in it. `{line}` is the ticket's whole line; a table takes the parts.
    "list_head": "",
    "item": "- {line}",
    "board_unwatched": "No trigger is on, so nothing is watched.",
    # The tickets of a project that are in work, each once, laid out as in the news: those
    # whose last report asks the developer something that has no answer on record, those
    # under a trigger that is on, and any other with a run that is not over.
    "work_none": "No tickets in work.",
    "where_asks": "waits for your answer: {step}, {count} questions in the [report]({link})",
    "board_read": "The tracker was read at {time}; watching is {watching}.",
    # Tickets with open questions that are back with their authors: one line.
    "board_theirs": "With authors: {tickets}",
    "board_never": "The tracker has not been read yet; watching is {watching}.",
    "watching_running": "running",
    "watching_stopped": "not running",
    "watching_paused": "paused since {time}",

    # One ticket in full: `agent-projects board <project> <ticket>`, and the news of a report.
    # First line: the ticket, what happened, and whether the developer is needed.
    "card_head": "{ticket} · {where}",
    "card_head_needs": "{ticket} · {where} · waits for your answers: {count}",
    # Second line, when the ticket has a pull request; without one it is the title alone.
    "card_title_pr": "{title} · [PR #{number}]({url})",
    # What joins the parts of the last line: the report, its suggestions, how to open the chat.
    "card_join": " · ",
    "card_who": "**{who}**",
    "card_model": "model: {model}, {effort}",
    "card_outcome": "{text}",
    "card_needs": "Needs from you:",
    "card_no_needs": "Nothing is needed from you.",
    "card_report": "Report: [{name}]({link})",
    "card_suggestions": "suggestions: {count}",
    # The screenshots and videos that the report names, each as a link.
    "card_files": "Files of the report: {files}",
    "card_failed": "Reason: {note}",
    "card_again": 'Say "start {ticket} again" to run it once more.',
    "card_last": "Its last message: [{name}]({link})",
    "card_earlier": "Earlier report: [{name}]({link})",
    "card_open": 'say "open {ticket}" to talk to its agent',
    "card_none": "{ticket} has no record on this machine.",

    # News of a project: `agent-projects news <project>`.
    "news_none": "Nothing new.",
    # News that needs the developer is bold: the ticket and what they do about it, then the first words of the title,
    # and under it the reports. Any other news is `news_line`, with no bold.
    "news_needs": "**{ticket}{urgent} — {status}**",
    "news_titled": "{line} — _{title}_",
    "news_trigger": 'trigger "{trigger}": {started}',
    "news_started_by": "{started}: {who}",
    "news_and": " and ",
    "news_asks_one": "answer 1 question",
    "news_asks_few": "answer {count} questions",
    "news_asks_many": "answer {count} questions",
    "news_failed": "{step} failed: {note}",
    "news_question": "{step} waits for your answer",
    "news_held": 'Say "start {ticket}" or "drop {ticket}".',
    "news_one_report": "report",
    "news_report": "[{name}]({link})",
    "news_reports": "reports: {links}",
    "news_analysis": "analysis",
    "step_who_only": "{step} ({who})",
    # That a step is ready or has started, for a step with no words of its own in `ready_steps` and `started_steps`.
    "step_ready": "{step} is ready",
    "step_started": "{step} has started",
    # Reasons of a failed run that the developer can act on, in place of the script's own words.
    "reason_no_pr": "no open pull request found, send its link",
    "reason_many_prs": "several open pull requests match, say which one",
    # A ticket in the state of a project: its verdict, which opens the report, how many questions it asks, and the first
    # words of its title. Those with questions stand first, over `news_split`. `{status}` is the status texts below.
    "news_ask": "{ticket}{urgent} — {status} — {questions} — _{title}_",
    "news_line": "{ticket}{urgent} — {status} — _{title}_",
    "news_split": "---",
    "news_urgent": " _urgent_",
    "news_questions_one": "1 question",
    "news_questions": "{count} questions",
    # The two reviews of a pair: a line each, its verdict and its questions, the worse first.
    "pair_join": " · ",
    "news_ask_pair": "{ticket}{urgent} — _{title}_\n{reviews}",
    "news_pair": "{ticket}{urgent} — _{title}_\n{runs}",
    "news_review": "[{verdict}]({link}) — {questions}",
    "news_review_quiet": "[{verdict}]({link})",
    "news_review_going": "{verdict}",
    "step_who": "{step} {who} ({model}, {effort})",
    "step_model": "{step} ({model}, {effort})",
    "status_join": ", ",
    "status_step_unknown": "step",
    "status_held": "{step} waits for your word",
    "status_queued": "{step} queued",
    "status_running": "{step} running",
    "status_sorting": "check running",
    "status_checking": "comment check running",
    "status_failed": "{step} failed, {note}",
    "status_skipped": "{step} skipped",
    "status_dismissed": "{step} dismissed",
    "status_no_report": "{step} ended without a report",
    "status_asks": "{step} waits for your answer",
    "status_done": "{step} done",
    # A review's verdict: what it found, by priority, and what to do with the change.
    "verdict_line": "{step}: {verdict}",
    "verdict_count": "{count} {priority}",
    "verdict_found": "{found}, {advice}",
    "verdict_nothing": "nothing found",
    "verdict_ready": "can merge",
    "verdict_ready_after_fixes": "fix first",
    "verdict_not_ready": "do not merge",
    "verdict_cannot_tell": "no verdict",
    # A report that asks nothing: its verdict, or `status_done`, as a link to it.
    "status_report": "[{status}]({link})",
    "status_nothing": "nothing to start ({outcome})",
    "status_chat": "a chat works on it: {chats}",
    "status_idle": "nothing started here",
    "status_open": "{status}, its chat is open: {chat}",
    # The second review of a pair did not come, so the first is told alone: why.
    "second_limit": "no second review: the {vendor} limit is reached until {until}",
    "second_failed": "no second review: {vendor} failed, {note}",
    # A trigger's vendor order has no next vendor with the reserve left, or its limit cannot be read.
    "second_reserve": "no second review: less than {reserve}% of the limit is left on {vendors}, or it cannot be read",
    # Little is left of an agent's limit, so an event did not start by itself: what would have started, and why not.
    # `{window}` is one of the three texts below, and `{until}` is `reserve_until`, or nothing when the time is not known.
    "reserve_held": "{step} not started: {vendor} has {left}% of its {window} limit left{until}",
    "reserve_five_hour": "five-hour",
    "reserve_seven_day": "weekly",
    "reserve_model": "weekly {model}",
    "reserve_until": ", until {until}",
    # No vendor of a trigger's order has its limit readable.
    "reserve_unread": "{step} not started: the limits of {vendors} cannot be read",
    # A usage limit stopped the runs of a vendor: one line, not a failure per ticket.
    "limited": "The {vendor} usage limit is reached until {until}. Steps waiting: {count}; they start by themselves then.",
    "burst": "**{count} new events are in the queue, and at most {limit} runs go at once. Say which to drop, if any.**",
    # The daily summary starts with what it is and whether the developer is needed.
    "summary_cost": "_The runs of the day cost ${cost}._",

    # The line a command answers with under `say`.
    "asked": "{line}, on {model}, {effort}. The outcome will come here.",
    "asked_sorting": "{line}. What it starts will be said here.",
    "trigger_now_on": 'The trigger "{trigger}" is on.',
    "trigger_now_off": 'The trigger "{trigger}" is off.',
    "held_head": "These tickets match already and did not start by themselves:",
    "held_ask": "Which of them to run?",
    "paused": "Watching is paused. Runs that are going and will finish: {running}.",
    "resumed": "Watching is on again.",
    "not_paused": "Watching was not paused.",
    "opened": 'The chat is in the sidebar: "{chat}". Its first answer costs more than a usual one, '
              "because it reads the whole conversation again.",
    "opened_already": 'The chat is open already: "{chat}".',
    "attached": 'Run {event} ({vendor}, {model}): report and context are in {run_dir}.',
    "queued": "Queued: {tickets}.",
    "dismissed": "Dropped: {tickets}.",

    # The one line of a notification to the developer's phone. For a ticket it is the line `notify_ticket`.
    "notify_burst": "{count} new events are in the queue: drop any?",
    "notify_summary": "The daily summary for {project} is in the chat",
}

# Slots that a text may use although the English one does not.
MORE_SLOTS = {"item": {"ticket", "title", "where"}}

_cache: dict[str, Any] = {}


def files() -> list[Path]:
    """The files that replace texts, the weakest first."""
    configured = os.environ.get(MESSAGES_VARIABLE)
    if configured is not None:
        return [Path(item).expanduser() for item in configured.split(os.pathsep) if item]
    codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    gemini = Path(os.environ.get("GEMINI_CONFIG_DIR") or Path.home() / ".gemini" / "config")
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    # Claude Code's skills are links into the repository, so they are never older than copies. An installed
    # version reads its own file.
    own = installed.version()
    return [*(base / "skills" / "project-master" / "messages.yaml" for base in ([own] if own else (codex, gemini, claude))),
            projects.home() / "messages.yaml"]


def _slots(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name is not None}


def load() -> tuple[dict[str, Any], list[str]]:
    """The texts in use, and what was wrong with the files. A text that names a slot the
    script does not fill is left out, so that a typo never breaks a message."""
    texts: dict[str, Any] = {**DEFAULTS, "steps": {}, "ready_steps": {}, "started_steps": {}, "status_steps": dict(DEFAULTS["status_steps"]),
                             "outcome_sections": list(DEFAULTS["outcome_sections"])}
    problems = []
    for path in files():
        if not path.is_file():
            continue
        try:
            document = projects._load_mapping(path)
        except ProjectsError as error:
            problems.append(str(error))
            continue
        for key, value in document.items():
            default = DEFAULTS.get(key)
            if key in ("steps", "ready_steps", "started_steps", "status_steps") and isinstance(value, dict):
                texts[key].update({str(name): str(words) for name, words in value.items()})
            elif key == "outcome_sections" and isinstance(value, list) and all(isinstance(item, str) for item in value):
                texts[key] = value
            elif not isinstance(default, str) or not isinstance(value, str):
                problems.append(f"{path}: `{key}` is not a text that the scripts use")
            else:
                allowed = _slots(default) | MORE_SLOTS.get(key, set())
                try:
                    extra = sorted(_slots(value) - allowed)
                except ValueError:
                    extra = ["a brace that opens or closes nothing"]
                if extra:
                    problems.append(f"{path}: `{key}` has {extra[0]}, which the scripts do not fill; "
                                    f"it may use {', '.join(sorted(allowed)) or 'no slots'}")
                else:
                    texts[key] = value
    return texts, problems


def _loaded() -> tuple[dict[str, Any], list[str]]:
    key = [(str(path), path.stat().st_mtime_ns if path.is_file() else None) for path in files()]
    if _cache.get("key") != key:
        _cache.update(key=key, value=load())
    return _cache["value"]


def texts() -> dict[str, Any]:
    return _loaded()[0]


def problems() -> list[str]:
    return _loaded()[1]


def say(key: str, **slots: Any) -> str:
    return texts()[key].format(**slots)
