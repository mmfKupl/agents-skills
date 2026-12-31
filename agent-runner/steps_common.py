"""What the steps of every skill share: models by tier, agent jobs, reserve, ticket and stands."""

from __future__ import annotations

import concurrent.futures
import contextlib
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

import yaml

import agent_models
import agent_projects as projects
import agent_vendors
import closed_folders
import project_stands
import run_dispatch
import usage_limits
import vendor_routing
import workflow_context as wctx

TIERS = {"T1": 1, "T2": 2, "T3": 3, "T4": 4}
SIZE_PROFILES = {"small": "fast", "standard": "standard", "hard": "deep", "draft": "fast"}
STOP_STATUSES = ("blocked", "needs_approval", "interrupted", "context_exhausted")
ANSWER_BY_DEVELOPER = "developer"
ANSWER_BY_CHAT = "chat"
DECIDED_WITHOUT_YOU = "Decided without you"
RUNS_FOLDER = "scheme-runs"
VIDEO_SUFFIXES = (".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v")
MAX_FRAMES = 24
FRAME_WIDTH = 1280
# A frame at each scene change, and at least one every this many seconds, so that a still video gives frames too.
FRAME_FLOOR_SECONDS = 2
FRAME_TIMEOUT_SECONDS = 300
# The second of a frame as each showinfo filter logs it: the first sees every frame, the last the chosen ones.
FRAME_TIME = re.compile(r"\[Parsed_showinfo_(\d+) @ [^\]]+\] n:\s*\d+\s+pts:\s*-?\d+\s+pts_time:(-?[0-9.]+)")
# The end state is often in the last second, after the last chosen frame; it gets a frame of its own.
FRAME_END_GAP_SECONDS = 0.5


class SchemeError(ValueError):
    """A scheme file that does not load; the message names the file and the step."""


class StepFailed(RuntimeError):
    """A step that cannot go on; the run ends as failed."""


class Stop(RuntimeError):
    """A step that needs the developer; the run ends with this question."""

    def __init__(self, question: str, status: str = "") -> None:
        super().__init__(question)
        self.question, self.status = question, status


class Waiting(RuntimeError):
    """A python step handed a decision to the interactive chat; `next` continues the step."""


@dataclass(frozen=True)
class Job:
    role: str
    vendor: str
    model: str
    effort: str
    profile: str
    text: Path
    tracker: bool = True
    # The tier and effort of the step, from which another vendor's model is found.
    tier: tuple[str, str] = ("T3", "high")


def other_vendor(vendor: str) -> str:
    return vendor_routing.other_vendors(vendor)[0]


def model_for(vendor: str, tier: str, effort: str, ceiling: str | None) -> tuple[str, str]:
    """The model of `vendor` for a scheme tier. A T4 ceiling lifts the strongest steps
    (T3 xhigh, and `T3+`, which runs at its own effort without that ceiling) to T4 xhigh;
    a lower ceiling caps every step under it."""
    rank = TIERS[tier.rstrip("+")]
    limit = TIERS.get((ceiling or "").upper())
    if limit == 4 and rank == 3 and (effort == "xhigh" or tier.endswith("+")):
        rank, effort = 4, "xhigh"
    if limit and rank > limit:
        rank = limit
    own = next(m for m in agent_models.vendor_models(vendor) if rank in m.serves)
    return own.id, agent_models.tier_effort(own.id, rank, effort)


def lower_model(model: str) -> str | None:
    """A different model of the same vendor, of the highest tier under `model`'s: the second
    review of a change that has to stay on the first one's vendor. A model that serves T1 only never judges."""
    own = agent_models.get(model)
    below = [other for other in agent_models.vendor_models(own.vendor)
             if max(other.serves, default=0) > 1 and other.tier < own.tier and other.id != model]
    return max(below, key=lambda other: other.tier).id if below else None


def lower_job_model(model: str, effort: str) -> tuple[str, str]:
    lowered = lower_model(model) or model
    return lowered, agent_models.effort_for(lowered, effort)


def below_reserve(vendor: str, model: str) -> dict[str, Any] | None:
    """What keeps a job of `model` off `vendor`: less than the reserve is `left` of its limit, or, with `left`
    None, the limit cannot be read, as when its CLI is signed out. None when nothing does."""
    reserve, window, readable = usage_limits.configured_reserve(), None, False
    if reserve <= 0:
        return None
    with contextlib.suppress(Exception):
        window, readable = usage_limits.vendor_limiting_window(vendor, model)
    if readable and (window is None or float(window["left"]) >= reserve):
        return None
    return {"vendor": vendor, "left": float(window["left"]) if window else None, "reserve": reserve}


def reserve_words(low: dict[str, Any]) -> str:
    name = agent_vendors.label(low["vendor"])
    if low["left"] is None:
        return f"the usage limits of {name} could not be read"
    return f"{name} had {low['left']:.0f}% of its usage limit left, under the reserve of {low['reserve']}%"


def make_run_dir(skill: str, slug: str, explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit).expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path
    name = f"{wctx.utc_now()[:10]}-{skill}-{wctx.safe_slug(slug, skill, 28)}-{secrets.token_hex(3)}"
    root = projects.home()
    if root.is_dir():
        path = (root / RUNS_FOLDER / name).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path
    return Path(tempfile.mkdtemp(prefix=f"{skill}-")).resolve()


def project_env() -> dict[str, str]:
    keys = (projects.EVENT_VARIABLE, projects.PAIR_VARIABLE, "AGENT_PROJECTS_PROJECT")
    return {key: os.environ[key] for key in keys if os.environ.get(key)}


def ticket_take(ticket: str | None, skill: str, project: str | None, cwd: str, chat_id: str) -> None:
    if ticket and projects.home().is_dir():
        with contextlib.suppress(Exception):
            projects.ticket_take(ticket, skill, project, None, cwd, chat_id)


def ticket_release(ticket: str | None, result: str, chat_id: str) -> None:
    if ticket and projects.home().is_dir():
        with contextlib.suppress(Exception):
            projects.ticket_release(ticket, result, None, chat_id)


def report_add(project: str | None, ticket: str | None, kind: str, path: Path, pr: int | None = None) -> None:
    project = project or os.environ.get("AGENT_PROJECTS_PROJECT")
    if project and ticket and path.is_file() and projects.home().is_dir():
        with contextlib.suppress(Exception):
            projects.report_add(project, ticket, kind, str(path), pr)


def unique_path(directory: Path, stem: str, suffix: str = ".md") -> Path:
    candidate, index = directory / f"{stem}{suffix}", 2
    while candidate.exists():
        candidate, index = directory / f"{stem}-{index}{suffix}", index + 1
    return candidate


def release_stands(folders: list[str]) -> None:
    """`stand done` for every folder the run worked in; a run never leaves a stand behind."""
    for folder in folders:
        if Path(folder).is_dir():
            with contextlib.suppress(Exception):
                project_stands.stand_done(False, folder)


def release_taken(run: str) -> None:
    """`stand done` for what the run's chats took for a folder the run does not know."""
    with contextlib.suppress(Exception):
        if taken := project_stands.taken_by(run):
            release_stands(taken)


def stands_of(folders: list[str], run: str) -> list[dict[str, Any]]:
    """The stands on record that the run holds for these folders, or that its chats took."""
    with contextlib.suppress(Exception):
        return project_stands.stands_of(folders, run)
    return []


def remove_checkout(repo: str, folder: Path) -> None:
    """Removes a disposable worktree; one whose stand another run still uses goes with that stand."""
    with contextlib.suppress(Exception):
        if project_stands.defer_ephemeral_worktree_removal(repo, str(folder), ""):
            return
    subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", str(folder)], capture_output=True, check=False)


_JOB_COLLECTOR = threading.local()


@contextlib.contextmanager
def collect_jobs(*, isolate: bool = False) -> Iterator[list[dict[str, Any]]]:
    prev = getattr(_JOB_COLLECTOR, "current", None)
    bucket: list[dict[str, Any]] = []
    _JOB_COLLECTOR.current = None if isolate else (bucket, threading.Lock())
    try:
        yield bucket
    finally:
        _JOB_COLLECTOR.current = prev


def _record_dispatched(summary: dict[str, Any]) -> None:
    holder = getattr(_JOB_COLLECTOR, "current", None)
    if holder is not None:
        bucket, lock = holder
        with lock:
            bucket.append(job_record(summary))


def command_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    chrome = agent_vendors.default_chrome_bin(env)
    if chrome:
        env["CHROME_BIN"] = chrome
    return env


def closed_around(run_dir: Path) -> list[str]:
    """The folder that the jobs of this run may not read: the run or the pair that a review is a part of."""
    run_file = run_dir / closed_folders.RUN_FILE
    if not run_file.is_file() or wctx.load_yaml_mapping(run_file).get("skill") != "review-task":
        return []
    return closed_folders.around(run_dir)


def dispatch(
    jobs_dir: Path, job: Job, name: str, prompt: str, *, workspace: str, ephemeral_copy: bool = False,
    ref: str | None = None, output_schema: dict[str, Any] | None = None, read_dirs: list[str] | None = None,
    claims_dir: Path | None = None, read_hosts: list[str] | None = None, open_dirs: list[str] | None = None,
) -> dict[str, Any]:
    """One console job; returns the runner's summary with `code`. Never raises for a job
    that ran and failed: the caller reads `job_problem`. A job of a review inside another run
    does not read that run; `open_dirs` are what it needs there besides `read_dirs`."""
    jobs_dir.mkdir(parents=True, exist_ok=True)
    prompt_file = jobs_dir / f"{name}.md"
    prompt_file.write_text(prompt, encoding="utf-8")
    around = closed_around(jobs_dir.parent)
    try:
        code, output = run_dispatch.dispatch(
            role=job.role, profile=job.profile, prompt_file=str(prompt_file), workspace=workspace,
            vendor=job.vendor, model=job.model, effort=job.effort, reason="the scheme's tier for this step",
            ephemeral_copy=ephemeral_copy, ref=ref, output_schema=output_schema, read_dirs=read_dirs,
            tracker=job.tracker, claims_dir=str(claims_dir) if claims_dir else None, read_hosts=read_hosts,
            closed={"closed_dirs": around, "open_dirs": list(open_dirs or [])} if around else None,
            # In the machine's temporary folder the answer of this job would lie open to the other reviews.
            job_root=str(jobs_dir) if around else None,
        )
    except agent_models.RunnerError as error:
        summary = {"code": 2, "job": name, "role": job.role, "error": {"type": "dispatch", "message": str(error)}}
        _record_dispatched(summary)
        return summary
    summary = yaml.safe_load(output) or {}
    summary["code"] = code
    (jobs_dir / f"{name}.yaml").write_text(output, encoding="utf-8")
    _record_dispatched(summary)
    return summary


def dispatch_worker(jobs_dir: Path, job: Job, name: str, prompt: str, *, manifest: Path,
                    resume_job: str | None, read_dirs: list[str], session_task: str = "") -> dict[str, Any]:
    """The implementation worker in the run's manifest, so that its session persists and a
    later call with `resume_job` continues it. A session that starts fresh instead, at any point
    of the job, reads `session_task` before the prompt."""
    jobs_dir.mkdir(parents=True, exist_ok=True)
    prompt_file = jobs_dir / f"{name}.md"
    prompt_file.write_text(prompt, encoding="utf-8")
    try:
        code, output = run_dispatch.dispatch(
            role=job.role, profile=job.profile, prompt_file=str(prompt_file), run_manifest=str(manifest),
            contract_revision=1, vendor=job.vendor, model=job.model, effort=job.effort,
            reason="the scheme's tier for this step", resume_job=resume_job, read_dirs=read_dirs,
            session_task=session_task,
        )
    except agent_models.RunnerError as error:
        summary = {"code": 2, "job": name, "role": job.role, "error": {"type": "dispatch", "message": str(error)}}
        _record_dispatched(summary)
        return summary
    summary = yaml.safe_load(output) or {}
    summary["code"] = code
    (jobs_dir / f"{name}.yaml").write_text(output, encoding="utf-8")
    _record_dispatched(summary)
    return summary


def dispatch_many(calls: list[Callable[[], dict[str, Any]]]) -> list[dict[str, Any]]:
    if len(calls) <= 1:
        return [call() for call in calls]
    inherited = getattr(_JOB_COLLECTOR, "current", None)

    def run_in_worker(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        prev = getattr(_JOB_COLLECTOR, "current", None)
        _JOB_COLLECTOR.current = inherited
        try:
            return call()
        finally:
            _JOB_COLLECTOR.current = prev

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(calls))) as pool:
        return list(pool.map(run_in_worker, calls))


def job_problem(summary: dict[str, Any]) -> str | None:
    """Why a job gave no usable output, or None when it did."""
    if summary.get("code") == 0 and summary.get("execution_status") == "completed" and "output" in summary:
        return None
    error = summary.get("error") or {}
    message = error.get("message") if isinstance(error, dict) else str(error)
    status = summary.get("execution_status") or "not run"
    return f"{summary.get('job')}: {status}" + (f": {message}" if message else "")


def stops_run(summary: dict[str, Any]) -> bool:
    return summary.get("execution_status") in STOP_STATUSES


def job_record(summary: dict[str, Any]) -> dict[str, Any]:
    keys = ("job", "role", "vendor", "model", "effort", "execution_status", "usage", "cost_usd", "result")
    return {key: summary[key] for key in keys if key in summary}


def warnings_of(summaries: list[dict[str, Any]]) -> list[str]:
    return [f"{summary.get('job')}: {text}" for summary in summaries for text in summary.get("warnings") or []]


_LINK_DEST = re.compile(
    r"\]\(\s*(?:<([^>\n]+)>|([^\s)]+))"
    r"|^[ \t]{0,3}\[[^\]]+\]:[ \t]*(?:<([^>\n]+)>|(\S+))"
    r"|<(file://[^>\s]+)>"
    r"|(file://[^\s<>)\]]+)",
    re.M,
)


def _strip_code(text: str) -> str:
    kept: list[str] = []
    fence: tuple[str, int] | None = None
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip(" \t")
        if fence is None:
            match = re.match(r"(`{3,}|~{3,})", stripped)
            if match and (match.group(1)[0] == "~" or "`" not in stripped[match.end():]):
                fence = (match.group(1)[0], len(match.group(1)))
                continue
            kept.append(line)
        else:
            char, length = fence
            if re.match(rf"{re.escape(char)}{{{length},}}[ \t]*\r?\n?$", stripped):
                fence = None
    return re.sub(r"(`+)(?!`).*?(?<!`)\1(?!`)", "", "".join(kept), flags=re.S)


def _link_targets(report: str) -> list[str]:
    return [next(group for group in match.groups() if group) for match in _LINK_DEST.finditer(_strip_code(report))]


def check_no_disposable_links(report: str, run_dir: Path, names: tuple[str, ...]) -> None:
    targets = _link_targets(report)
    for name in names:
        folder = run_dir / name
        needles = {f"{folder}/", f"{folder.resolve()}/", f"{run_dir.name}/{name}/"}
        for target in targets:
            candidates = (target, urllib.parse.unquote(target))
            if any(
                candidate.removeprefix("file://").removeprefix("./").startswith(f"{name}/")
                or any(needle in candidate for needle in needles)
                for candidate in candidates
            ):
                raise ValueError(
                    f"report links into {name}/, which is deleted on finish; "
                    "link PR files on GitHub at the reviewed/pushed commit SHA, or in the main repo for local diffs"
                )


def answers_by(data: dict[str, Any], who: str | None = None) -> list[dict[str, Any]]:
    """Recorded answers/decisions from `run.yaml`; a missing `by` means the developer."""
    items = list(data.get("answers") or [])
    if who is None:
        return items
    return [item for item in items if (item.get("by") or ANSWER_BY_DEVELOPER) == who]


def developer_answer_count(data: dict[str, Any]) -> int:
    return sum(1 for item in answers_by(data, ANSWER_BY_DEVELOPER) if not item.get("scope_question"))


_DECIDED_LINE = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?decided without you\b[:* ]*(\S.*)$", re.I | re.M)
_DECIDED_SECTION = re.compile(r"^###\s+decided without you\b[^\n]*\n", re.I | re.M)


def chat_decision_marks(data: dict[str, Any]) -> list[str]:
    marks: list[str] = []
    for item in answers_by(data, ANSWER_BY_CHAT):
        first = " ".join(str(item.get("answer") or "").split())
        if first:
            marks.append(f"{DECIDED_WITHOUT_YOU}: {first}")
    return marks


def check_report_chat_decisions(data: dict[str, Any], report: str) -> None:
    expected = list(dict.fromkeys(mark.lower() for mark in chat_decision_marks(data)))
    if not expected:
        return
    needs = report.partition("### Needs from you")[2].partition("\n### ")[0]
    found = len({match.group(1).strip().lower() for match in _DECIDED_LINE.finditer(needs)})
    section = _DECIDED_SECTION.search(report)
    if section:
        body = report[section.end():].partition("\n### ")[0]
        items = {
            line.strip().lower() for line in body.splitlines()
            if line.strip() and line.strip() != "---" and line.strip().lower() != "none" and not line[:1].isspace()
        }
        found = max(found, len(items))
    if found < len(expected):
        raise ValueError(
            f"report.md lists {found} of {len(expected)} chat decisions; list each under ### Needs from you "
            "starting with 'Decided without you:' (or one item per decision in a ### Decided without you section)"
        )


def answer(run: Any, text: str, *, by: str = ANSWER_BY_DEVELOPER) -> None:
    """Keeps the developer's answer or a chat decision to the run's question; every later agent and chat turn reads it."""
    text = text.strip()
    if not text:
        raise SchemeError("the answer is empty")
    if by == ANSWER_BY_CHAT:
        check = getattr(run.module, "check_chat_decision", None)
        if check:
            check(run, text)
    entry: dict[str, Any] = {"question": run.data.get("question") or "", "answer": text}
    if by != ANSWER_BY_DEVELOPER:
        entry["by"] = by
    run.data.setdefault("answers", []).append(entry)
    if by == ANSWER_BY_CHAT:
        marks = chat_decision_marks(run.data)
        if marks:
            run.mark(marks[-1])
    else:
        hook = getattr(run.module, "on_developer_answer", None)
        if hook:
            hook(run, text)
    run.save()


def format_answers(data: dict[str, Any], *, who: str | None = None) -> str:
    sections: list[str] = []
    if who in (None, ANSWER_BY_DEVELOPER):
        dev = answers_by(data, ANSWER_BY_DEVELOPER)
        if dev:
            lines = ["## The developer's answers", "They decide over the ticket and the earlier plan where the two differ."]
            for item in dev:
                if item.get("question"):
                    lines.append(f"Question: {item['question']}")
                lines.append(f"Answer: {item['answer']}")
            sections.append("\n\n".join(lines))
    if who in (None, ANSWER_BY_CHAT):
        chat = answers_by(data, ANSWER_BY_CHAT)
        if chat:
            lines = [
                "## Decisions taken by the chat without asking the developer",
                "The chat chose these to keep every written requirement without stopping. They do NOT override the ticket, "
                "the Scope, or the developer's answers, and they NEVER dismiss a confirmed finding.",
            ]
            for item in chat:
                if item.get("question"):
                    lines.append(f"Question: {item['question']}")
                lines.append(f"Decision: {item['answer']}")
            sections.append("\n\n".join(lines))
    return "\n\n".join(sections)


def answers_text(run: Any, *, who: str | None = None) -> str:
    return format_answers(run.data, who=who)


def developer_answers_text(run: Any) -> str:
    return format_answers(run.data, who=ANSWER_BY_DEVELOPER)


def chat_decisions_text(run: Any) -> str:
    return format_answers(run.data, who=ANSWER_BY_CHAT)


def split_section(report: str, name: str) -> tuple[str, str | None, str]:
    """The report before the heading line `### name`, the text of that section, and the headings after it;
    the text is None without such a line. A line that only quotes the heading is not one."""
    found = re.search(rf"^### {re.escape(name)}[ \t]*$", report, re.MULTILINE)
    if not found:
        return report, None, ""
    body, separator, tail = report[found.end():].partition("\n### ")
    return report[:found.start()], body, separator + tail


def add_to_section(report: str, name: str, lines: list[str]) -> str:
    heading = f"### {name}"
    head, body, after = split_section(report, name)
    if body is None:
        return report.rstrip() + f"\n\n{heading}\n\n" + "\n".join(lines) + "\n"
    kept = [line for line in body.strip().splitlines() if line.strip().lower() != "none"]
    # A rule that closes the section stays below the added lines.
    rule = bool(kept) and kept[-1].strip() == "---"
    merged = "\n".join(part for part in ("\n".join(kept[:-1] if rule else kept).strip(), *lines) if part)
    return f"{head}{heading}\n\n{merged}\n" + ("\n---\n" if rule else "") + after


def video_frames(video: Path, out_dir: Path) -> tuple[list[tuple[Path, float]], str]:
    """The frames of a video an agent can look at: at each scene change and at least every few seconds,
    at most MAX_FRAMES, no wider than FRAME_WIDTH, named by their second (`frame-004.5s.png`). With no
    frames, the list is empty and the text says why."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return [], "ffmpeg is not installed"
    out_dir.mkdir(parents=True, exist_ok=True)
    for path in out_dir.glob("*.png"):
        path.unlink()
    select = f"select='isnan(prev_selected_t)+gt(scene,0.1)+gte(t-prev_selected_t,{FRAME_FLOOR_SECONDS})'"
    scale = f"scale='min({FRAME_WIDTH},iw)':-2"
    argv = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(video),
            "-vf", f"showinfo,{select},{scale},showinfo", "-vsync", "vfr", str(out_dir / "raw-%04d.png")]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=FRAME_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return [], f"ffmpeg failed: {error}"
    raw = sorted(out_dir.glob("raw-*.png"))
    logged = [(int(instance), float(value)) for instance, value in FRAME_TIME.findall(done.stderr)]
    times = [value for instance, value in logged if instance > 0]
    if done.returncode != 0 or not raw or len(times) != len(raw):
        for path in raw:
            path.unlink()
        return [], f"ffmpeg gave no frames (exit {done.returncode}): {done.stderr.strip()[-300:]}"
    end = max((value for instance, value in logged if instance == 0), default=times[-1])
    if end - times[-1] >= FRAME_END_GAP_SECONDS:
        last = out_dir / "raw-end.png"
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-y", "-ss", f"{max(0.0, end - 1):.3f}", "-i", str(video),
                            "-vf", scale, "-update", "1", str(last)],
                           capture_output=True, timeout=FRAME_TIMEOUT_SECONDS, check=False)
        if last.is_file():
            raw.append(last)
            times.append(end)
    kept = (set(range(len(raw))) if len(raw) <= MAX_FRAMES
            else {round(index * (len(raw) - 1) / (MAX_FRAMES - 1)) for index in range(MAX_FRAMES)})
    frames: list[tuple[Path, float]] = []
    for index, (path, seconds) in enumerate(zip(raw, times)):
        target = out_dir / f"frame-{seconds:05.1f}s.png"
        if index in kept and not target.exists():
            path.rename(target)
            frames.append((target, seconds))
        else:
            path.unlink()
    return frames, ""
