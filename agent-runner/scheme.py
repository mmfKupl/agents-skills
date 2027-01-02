"""The interpreter of skill schemes: `skills/<skill>/scheme.yaml` read as an ordered list of
steps, run step by step into a run folder, with a chat for the decisions.

`start` makes the run folder, `next` runs every python, agent and nested step up to the
next chat step, a stop or the end, `status` prints where the run stands, and `promote`
turns a finished draft into a full size. In the
interactive mode a chat called the command and gets the packet of the chat steps; in the
headless mode the interpreter keeps a chat of its own for them (`scheme_chat`).
See SCHEMES.md.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Sequence

import yaml

import agent_models
import agent_vendors
import compaction
import installed
import run_chat
import run_dispatch
import scheme_chat
import steps_common as common
import vendor_routing
import workflow_context as wctx

SCHEME_FILE = "scheme.yaml"
RUN_FILE = "run.yaml"
STEPS_DIR = "steps"
CHAT_DIR = scheme_chat.CHAT_DIR
REPORT_FILE = "report.md"
QUESTION_FILE = "question.md"
RUN_KIND = "scheme-run"
REGISTRY = {"review-task": "steps_review", "develop-task": "steps_develop", "brainstorm-task": "steps_brainstorm"}
TOP_KEYS = ("skill", "sizes", "steps")
STEP_KEYS = ("name", "agent", "vendor", "sizes", "when", "unless", "parallel_with", "parallel_when", "chat", "artifact", "run",
             "tracker", "text", "optional")
SCHEME_TIERS = ("T1", "T2", "T3", "T3+")
EXIT_DONE, EXIT_FAILED, EXIT_STOP = 0, 1, 3
CHAT_TURNS = 3
CHAT_TIMEOUT_MINUTES = 90.0
# A step the run can do without holds the steps after it no longer than this.
OPTIONAL_TIMEOUT_MINUTES = 120.0
SKILLS_ENV = "AGENT_SCHEME_SKILLS"
VERSION_KEY = "runner_version"  # in run.yaml: the installed version that started the run
# In run.yaml until the first packet for an interactive chat, which carries the advice about that chat's model.
HINT_DUE = "chat_model_hint_due"


SchemeError = common.SchemeError


class _Stopped(BaseException):
    """Raised when a termination signal or process stop is requested."""


_CAPTURING = False
_STOP_REASON: str | None = None


def _check_stopping() -> None:
    stopped = run_chat._stop_signal()
    if stopped or run_dispatch.is_stopping():
        raise _Stopped(_STOP_REASON or f"stopped by {stopped or 'signal'}")


def _is_nested_stop() -> bool:
    return _CAPTURING or threading.current_thread() is not threading.main_thread()


def _reset_stop_for_tests() -> None:
    global _STOP_REASON
    _STOP_REASON = None
    run_dispatch._STOPPING.clear()
    run_chat._STOP_SIGNAL = None


@dataclass(frozen=True)
class Step:
    name: str
    kind: str
    spec: dict[str, Any]

    def runs_on(self, size: str) -> bool:
        sizes = self.spec.get("sizes")
        return sizes is None or size in sizes

    def tier(self, size: str) -> dict[str, Any]:
        return dict((self.spec.get("sizes") or {}).get(size) or {})


@dataclass(frozen=True)
class Scheme:
    skill: str
    sizes: tuple[str, ...]
    steps: tuple[Step, ...]
    root: Path

    def text(self, step: Step) -> Path:
        return step_text(self.root, step)


def step_text(root: Path, step: Step) -> Path:
    """The step's own text, or with `text` the one another skill has for the same step: `<skill>/steps/<name>.md`."""
    shared = step.spec.get("text")
    return root.parent / str(shared) if shared else root / "steps" / f"{step.name}.md"


@dataclass
class Run:
    dir: Path
    data: dict[str, Any]
    scheme: Scheme
    module: ModuleType = field(repr=False)
    # Steps that run at once share this object: what changes `data` in one of them holds the lock.
    lock: Any = field(default_factory=threading.RLock, repr=False, compare=False)

    def save(self) -> None:
        with self.lock:
            wctx.save_yaml_atomic(self.dir / RUN_FILE, self.data)

    def path(self, name: str) -> Path:
        return self.dir / name

    def option(self, name: str, default: Any = None) -> Any:
        return (self.data.get("options") or {}).get(name, default)

    def mark(self, text: str) -> None:
        with self.lock:
            marks = self.data.setdefault("marks", [])
            if text not in marks:
                marks.append(text)
            self.save()

    def warn(self, lines: list[str]) -> None:
        with self.lock:
            known = self.data.setdefault("warnings", [])
            known.extend(line for line in lines if line not in known)
            self.save()

    def update(self, **values: Any) -> None:
        with self.lock:
            self.data.update(values)
            self.save()

    @property
    def size(self) -> str:
        return self.data["size"]

    @property
    def workspace(self) -> str:
        return self.data["workspace"]

    def vendor(self, which: str = "main") -> str:
        main = self.data["vendor"]
        return main if which == "main" else common.other_vendor(main)

    @property
    def holds_chat(self) -> bool:
        """Whether the run starts a chat of its own: a headless one does, but for a review inside develop-task."""
        return self.data.get("mode") == "headless" and not self.option("for_develop")

    def chat_gap(self, vendor: str) -> str | None:
        return chat_gap(self.data["skill"], vendor)

    def second_model(self, label: str, tier: str, effort: str, *, own: str | None = None,
                     lead: Sequence[str] = (), used: Sequence[str] = ()) -> tuple[str, str, str]:
        """The vendor, model and effort of one job that judges what `own` (default: the run's own vendor) wrote."""
        own = own or self.vendor()
        seat = self.review_seats(1, own=own, tier=tier, effort=effort, lead=lead, used=used)[0]
        if seat.moved:
            self.mark(f"{label} ran {vendor_routing.seat_note(seat, own)}")
        vendor = seat.vendor or own
        return vendor, *common.model_for(vendor, tier, effort, self.data.get("ceiling"))

    def review_seats(self, count: int, *, own: str | None = None, tier: str = "T3", effort: str = "high",
                     lead: Sequence[str] = (), used: Sequence[str] = (),
                     gap: Callable[[str], str | None] | None = None) -> list[vendor_routing.Seat]:
        """Where `count` reviews of what `own` wrote run, under the reserve of each vendor's model."""
        def model(vendor: str) -> str:
            return common.model_for(vendor, tier, effort, self.data.get("ceiling"))[0]

        def low(vendor: str) -> str | None:
            found = common.below_reserve(vendor, model(vendor))
            return common.reserve_words(found) if found else None

        return vendor_routing.review_seats(own or self.vendor(), count, low,
                                           lambda vendor: common.lower_model(model(vendor)) is not None,
                                           lead=lead, used=used, gap=gap)

    def job(self, step: Step) -> common.Job:
        tier = step.tier(self.size)
        if step.spec.get("vendor", "main") == "second":
            vendor, model, effort = self.second_model(step.name, tier["tier"], tier["effort"])
        else:
            vendor = self.vendor("main")
            model, effort = common.model_for(vendor, tier["tier"], tier["effort"], self.data.get("ceiling"))
        if self.data.get("lower_models") and vendor == self.vendor("main"):
            model, effort = common.lower_job_model(model, tier["effort"])
        profile = common.SIZE_PROFILES.get(self.size, "standard")
        return common.Job(step.spec["agent"], vendor, model, effort, profile, self.scheme.text(step),
                          step.spec.get("tracker", True), (tier["tier"], tier["effort"]))


def skills_root() -> list[Path]:
    roots = [os.environ.get(SKILLS_ENV), Path(__file__).resolve().parent.parent / "skills",
             Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "skills", Path.home() / ".claude" / "skills"]
    return [Path(root) for root in roots if root]


def module_of(skill: str) -> ModuleType:
    if skill not in REGISTRY:
        raise SchemeError(f"no steps are registered for {skill}")
    return importlib.import_module(REGISTRY[skill])


def chat_access(skill: str) -> str:
    """What a chat of a run of `skill` may do."""
    return getattr(module_of(skill), "CHAT_ACCESS", "no_writes")


def chat_gap(skill: str, vendor: str) -> str | None:
    """Why `vendor` cannot run the chat steps of a headless run of `skill`, or None when it can."""
    access = chat_access(skill)
    if access in agent_vendors.get(vendor).CHAT_ACCESS:
        return None
    return f"{agent_vendors.label(vendor)} cannot hold the chat of this run to `{access}`"


def chat_vendor(skill: str, vendor: str, ceiling: str | None = None, *, settled: str | None = None) -> tuple[str, str | None]:
    """Where a headless run of `skill` meant for `vendor` runs, and the mark when it is another vendor: `settled`
    when the pair it belongs to chose one already, else the first that can hold its chat, is installed and has its
    limit. The limit of the chat's own vendor is not asked."""
    problem = chat_gap(skill, vendor)
    if not problem:
        return vendor, None
    reasons, able = [problem], settled
    for name in dict.fromkeys([*vendor_routing.normalize_order(), *agent_vendors.NAMES]) if not able else ():
        reason = chat_gap(skill, name)
        if not reason and not vendor_routing.is_vendor_installed(name):
            reason = f"{agent_vendors.label(name)} is not installed"
        if not reason and name != agent_vendors.session_vendor():
            low = common.below_reserve(name, common.model_for(name, "T3", "high", ceiling)[0])
            reason = common.reserve_words(low) if low else None
        if not reason:
            able = name
            break
        reasons.append(reason)
    if able is None:
        raise SchemeError(f"{skill} cannot run headless: {'; '.join(dict.fromkeys(reasons))}")
    return able, (f"The run was meant for {agent_vendors.label(vendor)} and ran on {agent_vendors.label(able)}: "
                  f"{'; '.join(dict.fromkeys(reasons))}.")


def load(skill: str, root: Path | None = None) -> Scheme:
    folder = root or next((base / skill for base in skills_root() if (base / skill / SCHEME_FILE).is_file()), None)
    if folder is None:
        raise SchemeError(f"{skill}: no {SCHEME_FILE} under {', '.join(map(str, skills_root()))}")
    return validate(folder / SCHEME_FILE, module_of(skill))


def _step_kind(file: Path, spec: dict[str, Any]) -> str:
    kinds = [kind for kind, key in (("agent", "agent"), ("chat", "chat"), ("run", "run")) if spec.get(key)]
    if len(kinds) > 1:
        raise SchemeError(f"{file}: step {spec['name']}: one of agent, chat or run, not {', '.join(kinds)}")
    return kinds[0] if kinds else "python"


def _check_sizes(file: Path, step: Step, sizes: tuple[str, ...]) -> None:
    where = f"{file}: step {step.name}"
    value = step.spec.get("sizes")
    if value is None:
        if step.kind in ("agent", "run"):
            raise SchemeError(f"{where}: an {step.kind} step needs sizes")
        return
    if step.kind in ("agent", "run") and not isinstance(value, dict):
        raise SchemeError(f"{where}: sizes must map each size to its settings")
    if step.kind in ("python", "chat") and not isinstance(value, list):
        raise SchemeError(f"{where}: sizes must be a list of sizes")
    unknown = [size for size in value if size not in sizes]
    if unknown:
        raise SchemeError(f"{where}: unknown size {', '.join(map(str, unknown))}")
    for size, setting in (value.items() if isinstance(value, dict) else ()):
        if step.kind == "run":
            if not isinstance(setting, dict) or set(setting) != {"size"}:
                raise SchemeError(f"{where}: size {size} of a nested run takes only `size`")
            continue
        if not isinstance(setting, dict) or set(setting) != {"tier", "effort"}:
            raise SchemeError(f"{where}: size {size} needs exactly tier and effort")
        if setting["tier"] not in SCHEME_TIERS or (setting["tier"] == "T1" and step.spec.get("agent") != "reader"):
            raise SchemeError(f"{where}: tier {setting['tier']} is not one of {', '.join(SCHEME_TIERS)}; "
                              "a stronger tier comes from --tier-ceiling, never from a scheme, and T1 is for a reader that judges no finding")
        if setting["effort"] not in agent_models.EFFORTS:
            raise SchemeError(f"{where}: effort {setting['effort']} is not one of {', '.join(agent_models.EFFORTS)}")


def _check_step(file: Path, step: Step, module: ModuleType, names: list[str], sizes: tuple[str, ...]) -> None:
    where = f"{file}: step {step.name}"
    unknown = sorted(set(step.spec) - set(STEP_KEYS))
    if unknown:
        raise SchemeError(f"{where}: unknown key {', '.join(unknown)}")
    _check_sizes(file, step, sizes)
    for key in ("when", "unless", "parallel_when"):
        if key in step.spec and step.spec[key] not in getattr(module, "CONDITIONS", {}):
            raise SchemeError(f"{where}: unknown condition {step.spec[key]}")
    if step.spec.get("vendor", "main") not in ("main", "second"):
        raise SchemeError(f"{where}: vendor is main or second")
    partner = step.spec.get("parallel_with")
    if partner is not None:
        index = names.index(step.name)
        if partner not in names or abs(names.index(partner) - index) != 1:
            raise SchemeError(f"{where}: parallel_with must name a neighbouring step, not {partner}")
    if step.kind == "python" and step.name not in getattr(module, "STEPS", {}):
        raise SchemeError(f"{where}: no python step function {step.name} in {module.__name__}")
    if step.kind == "agent":
        if step.spec["agent"] not in run_dispatch.ROLES:
            raise SchemeError(f"{where}: unknown role {step.spec['agent']}")
        if step.name not in getattr(module, "AGENTS", {}):
            raise SchemeError(f"{where}: no agent step function {step.name} in {module.__name__}")
    if "tracker" in step.spec and (step.spec["tracker"] is not False or step.spec.get("agent") != "reader"):
        raise SchemeError(f"{where}: tracker: false goes only on a reader step")
    if step.kind == "chat" and not isinstance(step.spec.get("artifact"), str):
        raise SchemeError(f"{where}: a chat step needs its artifact")
    if "optional" in step.spec and (step.spec["optional"] is not True or step.kind != "chat"
                                    or step.name not in getattr(module, "WITHOUT", {})):
        raise SchemeError(f"{where}: optional: true goes only on a chat step whose module says how the run goes on without it")
    if step.kind == "run" and step.spec["run"] not in REGISTRY:
        raise SchemeError(f"{where}: no scheme {step.spec['run']}")
    if step.kind in ("agent", "chat") and not step_text(file.parent, step).is_file():
        raise SchemeError(f"{where}: no text {step.spec.get('text') or f'steps/{step.name}.md'}")


def validate(file: Path, module: ModuleType) -> Scheme:
    try:
        data = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as error:
        raise SchemeError(f"{file}: {error}") from error
    if not isinstance(data, dict):
        raise SchemeError(f"{file}: not a mapping")
    unknown = sorted(set(data) - set(TOP_KEYS))
    if unknown:
        raise SchemeError(f"{file}: unknown key {', '.join(unknown)}")
    sizes, raw = data.get("sizes"), data.get("steps")
    if not isinstance(sizes, list) or not sizes or not isinstance(raw, list) or not raw:
        raise SchemeError(f"{file}: needs a list of sizes and a list of steps")
    specs = [spec for spec in raw if isinstance(spec, dict) and isinstance(spec.get("name"), str)]
    if len(specs) != len(raw):
        raise SchemeError(f"{file}: every step is a mapping with a name")
    names = [spec["name"] for spec in specs]
    if len(set(names)) != len(names):
        raise SchemeError(f"{file}: step names repeat")
    steps = tuple(Step(spec["name"], _step_kind(file, spec), spec) for spec in specs)
    for step in steps:
        _check_step(file, step, module, names, tuple(sizes))
    return Scheme(str(data.get("skill") or file.parent.name), tuple(sizes), steps, file.parent)


def _record_path(run: Run, index: int, step: Step) -> Path:
    folder = run.dir / STEPS_DIR
    if folder.is_dir():
        for path in sorted(folder.glob(f"*-{step.name}.yaml")):
            prefix, _, name = path.stem.partition("-")
            if prefix.isdigit() and name == step.name:
                return path
    return folder / f"{index + 1:02d}-{step.name}.yaml"


def record_of(run: Run, index: int, step: Step) -> dict[str, Any]:
    path = _record_path(run, index, step)
    return wctx.load_yaml_mapping(path) if path.is_file() else {}


def forget(run: Run, name: str, *, unless_done: str) -> bool:
    """Makes `next` do the step `name` again, because what it made is gone, unless the run is past `unless_done`."""
    steps = {step.name: (index, step) for index, step in enumerate(run.scheme.steps)}
    if record_of(run, *steps[unless_done]).get("status") != "done" and record_of(run, *steps[name]).get("status") == "done":
        _record_path(run, *steps[name]).unlink()
        return True
    return False


def _write_record(run: Run, index: int, step: Step, record: dict[str, Any]) -> None:
    path = _record_path(run, index, step)
    path.parent.mkdir(parents=True, exist_ok=True)
    wctx.save_yaml_atomic(path, record)
    if record["status"] not in ("skipped", "waiting"):
        _log(f"{path.stem.replace('-', ' ', 1)}: {record['status']}{_took(record)}")


def _log(line: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {line}", flush=True)


def _took(record: dict[str, Any]) -> str:
    if not record.get("started") or not record.get("finished"):
        return ""
    seconds = int((datetime.fromisoformat(str(record["finished"]).replace("Z", "+00:00"))
                   - datetime.fromisoformat(str(record["started"]).replace("Z", "+00:00"))).total_seconds())
    return f" in {seconds // 60}m{seconds % 60:02d}s" if seconds >= 60 else f" in {seconds}s"


def _head_sha(workspace: str) -> str:
    done = subprocess.run(["git", "-C", workspace, "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return done.stdout.strip() if done.returncode == 0 else ""


def _step_head(run: Run) -> str:
    hook = getattr(run.module, "head_sha", None)
    if hook:
        return str(hook(run) or "")
    work = getattr(run.module, "work_dir", None)
    return _head_sha(str(work(run)) if work else run.workspace)


def _active(run: Run, step: Step) -> bool:
    if not step.runs_on(run.size):
        return False
    conditions = getattr(run.module, "CONDITIONS", {})
    if "when" in step.spec and not conditions[step.spec["when"]](run):
        return False
    return not ("unless" in step.spec and conditions[step.spec["unless"]](run))


def _run_one(run: Run, step: Step) -> dict[str, Any]:
    if step.kind == "python":
        return run.module.STEPS[step.name](run, step) or {}
    if step.kind == "agent":
        return run.module.AGENTS[step.name](run, step, run.job(step)) or {}
    return _run_nested(run, step)


def _launches(run: Run, step: Step) -> list[dict[str, Any]]:
    hook = getattr(run.module, "nested_launches", None)
    if hook:
        return hook(run, step)
    return [{"folder": step.name, "vendor": run.vendor(step.spec.get("vendor", "main")),
             "target": run.data.get("target"), "workspace": run.workspace, "options": {}}]


def nested(run: Run, skill: str, size: str, launch: dict[str, Any]) -> dict[str, Any]:
    """One run of `skill` in a folder of this run; created on the first call, continued after."""
    child_dir = run.dir / launch["folder"]
    if not (child_dir / RUN_FILE).is_file():
        create(skill, target=launch.get("target"), workspace=launch["workspace"], size=size, vendor=launch["vendor"],
               ceiling=run.data.get("ceiling"), headless=True, run_dir=str(child_dir),
               project=run.data.get("project"), options=launch.get("options") or {}, extra=launch.get("data"))
    with common.collect_jobs(isolate=True):
        code = drive(open_run(child_dir))
    child = wctx.load_yaml_mapping(child_dir / RUN_FILE)
    return {"code": code, "child": str(child_dir), "report": child.get("report_path"),
            "question": child.get("question"), "error": child.get("error")}


def _run_nested(run: Run, step: Step) -> dict[str, Any]:
    skill, size = step.spec["run"], step.tier(run.size)["size"]
    results = common.dispatch_many([lambda launch=launch: nested(run, skill, launch.get("size", size), launch)
                                    for launch in _launches(run, step)])
    for result in results:
        if result["code"] == EXIT_STOP:
            raise common.Stop(result["question"] or f"the nested {skill} run stopped")
    for result in results:
        if result["code"] != EXIT_DONE:
            raise common.StepFailed(result["error"] or f"the nested {skill} run failed")
    return {"children": [{"child": result["child"], "report": result["report"]} for result in results]}


def _chat_errors(run: Run, steps: list[Step]) -> dict[str, str]:
    errors: dict[str, str] = {}
    validators: dict[str, Callable[[Run], None]] = getattr(run.module, "VALIDATORS", {})
    for step in steps:
        artifact = run.dir / step.spec["artifact"]
        if not artifact.is_file():
            errors[step.name] = f"{artifact} is not written yet"
            continue
        try:
            if step.name in validators:
                validators[step.name](run)
            if step.spec.get("artifact") == REPORT_FILE:
                common.check_report_chat_decisions(run.data, artifact.read_text(encoding="utf-8"))
        except ValueError as error:
            errors[step.name] = str(error)
    return errors


def _continue_command(run: Run) -> str:
    prog = getattr(run.module, "PROG", "agent-scheme")
    called = Path(sys.argv[0])
    return f"{called if called.name == prog else prog} next {run.dir}"


def _optional(steps: list[Step]) -> bool:
    return bool(steps[0].spec.get("optional"))


def chat_model_hint(run: Run) -> str | None:
    """One line for the developer when the interactive chat that started the run is on an unsuitable model."""
    skill, writes_scope = run.scheme.skill, getattr(run.module, "chat_writes_scope", None)
    with contextlib.suppress(Exception):
        check = vendor_routing.check_main_model_for_skill(
            skill, depth="architectural" if skill == "brainstorm-task" and run.size == "hard" else None,
            has_scope=not writes_scope(run) if writes_scope else None)
        if check.get("fit") not in ("ok", "unknown") and check.get("message"):
            return str(check["message"])
    return None


def _first_packet_hint(run: Run) -> list[str]:
    """The model advice, once in a run: a chat that runs `start` in the background reads its packet, not the lines before it."""
    if not run.data.pop(HINT_DUE, None):
        return []
    run.save()
    hint = chat_model_hint(run)
    return ["Unless the developer already answered this in this chat, show them this line, ask whether to go on with this "
            f"model or to wait while they switch it, and stop until they answer:\n> {hint}"] if hint else []


def packet(run: Run, steps: list[Step], errors: dict[str, str], headless: bool) -> str:
    files: dict[str, Callable[[Run], list[Path]]] = getattr(run.module, "CHAT_FILES", {})
    parts = [f"# {run.scheme.skill}: {', '.join(step.name for step in steps)}",
             *([] if headless else _first_packet_hint(run)),
             f"Run folder: {run.dir}. Write the artifacts there."]
    if common.answers_text(run):
        parts.append(common.answers_text(run))
    for step in steps:
        parts.append(f"## Step {step.name}\n\n{run.scheme.text(step).read_text(encoding='utf-8').strip()}")
        if step.spec.get("artifact") == REPORT_FILE and run.data.get("marks"):
            parts.append("The run puts these lines above the report:\n" + "\n".join(f"> {mark}" for mark in run.data["marks"]))
        if step.spec.get("artifact") == REPORT_FILE and common.answers_by(run.data, common.ANSWER_BY_CHAT):
            parts.append("The chat took decisions without asking the developer (put each under `### Needs from you` "
                         "starting with `Decided without you:` in both report.md and the chat reply):\n"
                         + "\n".join(f"- {mark}" for mark in common.chat_decision_marks(run.data)))
        if step.spec.get("artifact") == REPORT_FILE and run.data.get("warnings"):
            parts.append("The run recorded these warnings (put unverified risks in `### Not checked` "
                         "and tooling friction in `### Suggestions`):\n"
                         + "\n".join(f"- {line}" + (" (under `### Details` only)" if compaction.COUNT in line else "")
                                     for line in run.data["warnings"]))
        readable = [str(path) for path in files.get(step.name, lambda _run: [])(run) if path.exists()]
        if readable:
            parts.append("Read:\n" + "\n".join(f"- {path}" for path in readable))
        parts.append(f"Write: {run.dir / step.spec['artifact']}")
        if step.name in errors and (run.dir / step.spec["artifact"]).is_file():
            parts.append(f"The last attempt was refused: {errors[step.name]}")
    ending = "End your turn when the artifacts are written." if headless else (
        f"When the artifacts are written, run `{_continue_command(run)}`.")
    parts.append(ending if _optional(steps) else f"If the run cannot go on without the developer, write the question to "
                 f"{run.dir / QUESTION_FILE} instead and stop. {ending}")
    return "\n\n".join(parts) + "\n"


def _question(run: Run) -> str | None:
    path = run.dir / QUESTION_FILE
    text = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    return text or None


def ask_chat(run: Run, text: Path, artifact: Path, files: list[Path], check: Callable[[Path], None],
             timeout: float = CHAT_TIMEOUT_MINUTES) -> list[dict[str, Any]]:
    """A decision a python step hands to the chat. Returns the chat's turns once `artifact`
    passes `check`; in the interactive mode prints the packet and raises `Waiting`."""
    headless = run.data.get("mode") == "headless"
    turns: list[dict[str, Any]] = []
    problem = _artifact_problem(artifact, check)
    while problem:
        _check_stopping()
        question = _question(run)
        if question:
            raise common.Stop(question)
        parts = [f"# {run.scheme.skill}: a decision", f"Run folder: {run.dir}.", text.read_text(encoding="utf-8").strip()]
        if common.answers_text(run):
            parts.append(common.answers_text(run))
        readable = [str(path) for path in files if path.exists()]
        if readable:
            parts.append("Read:\n" + "\n".join(f"- {path}" for path in readable))
        parts.append(f"Write: {artifact}")
        if artifact.is_file():
            parts.append(f"The last attempt was refused: {problem}")
        parts.append("End your turn when it is written." if headless else
                     f"When it is written, run `{_continue_command(run)}`.")
        if not headless:
            print("\n\n".join(parts) + "\n")
            raise common.Waiting()
        if len(_answered(turns)) >= CHAT_TURNS:
            raise common.StepFailed(f"{artifact.name}: {problem}")
        _chat_turn(run, "\n\n".join(parts) + "\n", turns, os.path.relpath(artifact, run.dir), timeout)
        problem = _artifact_problem(artifact, check)
    return turns


def _artifact_problem(artifact: Path, check: Callable[[Path], None]) -> str | None:
    if not artifact.is_file():
        return f"{artifact} is not written yet"
    try:
        check(artifact)
    except yaml.YAMLError as error:
        return f"not valid YAML, quote a value that holds ': ' or '#': {str(error).splitlines()[0]}"
    except ValueError as error:
        return str(error)
    return None


def _chat_turn(run: Run, text: str, turns: list[dict[str, Any]], asked: str, timeout: float = CHAT_TIMEOUT_MINUTES) -> None:
    """One turn of a headless run's chat, added to `turns`, the ones made for what it is `asked`. A chat whose context is
    full stops the run only the second time: after the first the caller looks at what it wrote, and asks a fresh one."""
    _check_stopping()
    try:
        summary = scheme_chat.turn(run, asked, text, access=chat_access(run.data["skill"]), timeout=timeout)
    except agent_models.RunnerError as error:
        _check_stopping()
        raise common.StepFailed(f"the chat did not start: {error}") from error
    status = summary.get("status")
    if status == "stopped":
        raise _Stopped(_STOP_REASON or str(summary.get("error") or "stopped by signal"))
    _check_stopping()
    full = status == scheme_chat.FULL
    if status == "timed_out" or (full and len(_answered(turns)) < len(turns)):
        raise common.Stop(f"the run's chat ended with {status}; continue the run with `next`")
    if status != "completed" and not full:
        raise common.StepFailed(f"the run's chat failed: {summary.get('error') or status}")
    turns.append({**{key: summary[key] for key in ("vendor", "model", "effort", "turn", "usage", "cost_usd") if key in summary},
                  **({"status": status} if full else {})})
    if full:
        run.warn([f"the run's chat filled its context while it worked on {asked}; the run went on without a stop"])


def _answered(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The turns the chat ended by itself."""
    return [turn for turn in turns if turn.get("status") != scheme_chat.FULL]


def _chat_group(run: Run, steps: list[Step], headless: bool) -> dict[str, Any] | None:
    """Returns the turns when the artifacts are valid; None when the interactive chat has work."""
    turns: list[dict[str, Any]] = []
    timeout = OPTIONAL_TIMEOUT_MINUTES if _optional(steps) else CHAT_TIMEOUT_MINUTES
    errors = _chat_errors(run, steps)
    while errors:
        _check_stopping()
        question = _question(run)
        if question:
            raise common.Stop(question)
        if not headless:
            print(packet(run, steps, errors, headless=False))
            return None
        if len(_answered(turns)) >= CHAT_TURNS:
            raise common.StepFailed("; ".join(f"{name}: {text}" for name, text in errors.items()))
        _chat_turn(run, packet(run, steps, errors, headless=True), turns, ", ".join(step.spec["artifact"] for step in steps), timeout)
        errors = _chat_errors(run, steps)
    return {"turns": turns}


def _without(run: Run, step: Step, headless: bool) -> dict[str, Any] | None:
    """An optional chat step: when the chat asks, fails or runs out of turns or time, the run goes on without it."""
    try:
        outcome = _chat_group(run, [step], headless)
    except (common.Stop, common.StepFailed) as error:
        run.module.WITHOUT[step.name](run, str(error))
        outcome = {"turns": [], "without": str(error)}
    if outcome is not None and _question(run):
        (run.dir / QUESTION_FILE).rename(common.unique_path(run.dir, f"question-{step.name}"))
    return outcome


def _group(run: Run, start: int) -> list[int]:
    step = run.scheme.steps[start]
    if step.kind == "chat":
        end = start
        while (not _optional([step]) and end + 1 < len(run.scheme.steps) and run.scheme.steps[end + 1].kind == "chat"
               and not _optional([run.scheme.steps[end + 1]])):
            end += 1
        return list(range(start, end + 1))
    end = start
    while end + 1 < len(run.scheme.steps) and _linked(run, run.scheme.steps[end], run.scheme.steps[end + 1]):
        end += 1
    return list(range(start, end + 1))


def _linked(run: Run, step: Step, following: Step) -> bool:
    """Neighbours run at once when one names the other, and the `parallel_when` of the one that names it holds."""
    return any(one.spec.get("parallel_with") == other.name
               and ("parallel_when" not in one.spec or run.module.CONDITIONS[one.spec["parallel_when"]](run))
               for one, other in ((step, following), (following, step)))


def _execute(run: Run, indexes: list[int], headless: bool) -> list[tuple[Any, list[dict[str, Any]]]] | None:
    """One `(outcome, collected_jobs)` per step."""
    steps = [run.scheme.steps[index] for index in indexes]
    if steps[0].kind == "chat":
        try:
            result = _without(run, steps[0], headless) if _optional(steps) else _chat_group(run, steps, headless)
        except Exception as error:
            return [(error, [])] * len(steps)
        return None if result is None else [(result, [])] * len(steps)
    return common.dispatch_many([lambda step=step: _guarded(run, step) for step in steps])


def _guarded(run: Run, step: Step) -> tuple[Any, list[dict[str, Any]]]:
    with common.collect_jobs() as collected:
        try:
            return _run_one(run, step), collected
        except Exception as error:
            return error, collected


def advance(run: Run, headless: bool) -> str:
    """Run steps from the first one not done; returns `waiting` or `completed`."""
    index = 0
    while index < len(run.scheme.steps):
        _check_stopping()
        group = _group(run, index)
        pending: list[int] = []
        for position in group:
            step = run.scheme.steps[position]
            record = record_of(run, position, step)
            if record.get("status") in ("done", "skipped"):
                continue
            if not _active(run, step):
                _write_record(run, position, step, {"status": "skipped", "finished": wctx.utc_now()})
                continue
            pending.append(position)
        if pending:
            before = getattr(run.module, "before_drive", None)
            if before:
                before(run)
            started = wctx.utc_now()
            prior_jobs = {
                position: list(record_of(run, position, run.scheme.steps[position]).get("jobs") or [])
                for position in pending
            }
            for position in pending:
                step = run.scheme.steps[position]
                _write_record(run, position, step, {
                    "status": "running", "started": started,
                    **({"jobs": prior_jobs[position]} if prior_jobs[position] else {}),
                })
            outcomes = _execute(run, pending, headless)
            _check_stopping()
            if outcomes is None:
                for position in pending:
                    _end_records(run, [position], started, "waiting", jobs=prior_jobs[position])
                return "waiting"
            # A step that ended with a result is done even when its parallel partner was not.
            errors: list[Exception] = []
            for position, (outcome, collected) in zip(pending, outcomes):
                _check_stopping()
                if isinstance(outcome, common.Stop):
                    _end_records(run, [position], started, "needs_user_input", question=outcome.question,
                                 jobs=[*prior_jobs[position], *collected])
                elif isinstance(outcome, common.Waiting):
                    _end_records(run, [position], started, "waiting", jobs=[*prior_jobs[position], *collected])
                elif isinstance(outcome, Exception):
                    _end_records(run, [position], started, "failed", error=str(outcome),
                                 jobs=[*prior_jobs[position], *collected])
                else:
                    step = run.scheme.steps[position]
                    step_jobs = list(outcome["jobs"]) if "jobs" in outcome else collected
                    merged_jobs = [*prior_jobs[position], *step_jobs]
                    merged_outcome = {**outcome, "jobs": merged_jobs} if (merged_jobs or "jobs" in outcome) else outcome
                    _write_record(run, position, step, {
                        "status": "done", "started": started, "finished": wctx.utc_now(),
                        "head_sha": _step_head(run), **merged_outcome,
                    })
                    continue
                errors.append(outcome)
            if errors:
                _check_stopping()
                worst = min(errors, key=lambda error: (isinstance(error, common.Waiting), isinstance(error, common.Stop)))
                if isinstance(worst, common.Waiting):
                    return "waiting"
                raise worst
        index = group[-1] + 1
    _check_stopping()
    return "completed"


def _end_records(run: Run, indexes: list[int], started: str, status: str, **extra: Any) -> None:
    for position in indexes:
        step = run.scheme.steps[position]
        _write_record(run, position, step, {"status": status, "started": started, "finished": wctx.utc_now(),
                                            **{key: value for key, value in extra.items() if value}})


def _complete_report(run: Run, status: str, text: str) -> Path:
    path = run.dir / REPORT_FILE
    if not path.is_file():
        writer = getattr(run.module, "stop_report", None)
        body = writer(run, status, text) if writer else f"## {run.scheme.skill}: {status}\n\n{text}\n"
        path.write_text(body, encoding="utf-8")
    report = path.read_text(encoding="utf-8")
    needs = common.split_section(report, "Needs from you")[1] or ""
    if run.data.get("question") and run.data["question"] not in needs:
        report = common.add_to_section(report, "Needs from you", [run.data["question"]])
    if status != "completed" and common.answers_by(run.data, common.ANSWER_BY_CHAT):
        needs = common.split_section(report, "Needs from you")[1] or ""
        missing_marks = [f"- {mark}" for mark in common.chat_decision_marks(run.data) if mark not in needs]
        if missing_marks and "### decided without you" not in report.lower():
            report = common.add_to_section(report, "Needs from you", missing_marks)
    warnings = [line for line in run.data.get("warnings") or [] if line not in report]
    if warnings:
        # A report with no Details section, such as brainstorm's, keeps them under Suggestions.
        home = "Details" if common.split_section(report, "Details")[1] is not None else "Suggestions"
        report = common.add_to_section(report, home, ["- The harness: " + line.replace("\n", "\n  ") for line in warnings])
    marks = [f"> {mark}" for mark in run.data.get("marks") or [] if f"> {mark}" not in report]
    if marks:
        report = "\n".join(marks) + "\n\n" + report
    path.write_text(report, encoding="utf-8")
    return path


def _pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _stop_steps(run: Run) -> None:
    folder = run.dir / STEPS_DIR
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("*.yaml")):
        record = wctx.load_yaml_mapping(path)
        if record.get("status") == "running":
            record.update(status="stopped", finished=wctx.utc_now())
            wctx.save_yaml_atomic(path, record)


def _stop_tree(run: Run, reason: str) -> None:
    for child_dir in run_tree(run.dir):
        if child_dir == run.dir:
            continue
        data = wctx.load_yaml_mapping(child_dir / RUN_FILE)
        if data.get("status") == "running":
            with contextlib.suppress(SchemeError, KeyError):
                child = Run(child_dir, data, load(data["skill"]), module_of(data["skill"]))
                _stop_steps(child)
                finish(child, "stopped", reason)
    _stop_steps(run)
    finish(run, "stopped", reason)


@contextlib.contextmanager
def _capture_signals() -> Any:
    global _CAPTURING
    if _CAPTURING or threading.current_thread() is not threading.main_thread() or not hasattr(signal, "SIGTERM"):
        yield
        return
    _CAPTURING = True
    installed: dict[signal.Signals, Any] = {}

    def handler(signum: int, _frame: Any) -> None:
        global _STOP_REASON
        if run_dispatch.is_stopping():
            return
        name = signal.Signals(signum).name
        _STOP_REASON = f"stopped by {name}"
        run_chat.request_stop(name)
        run_dispatch.terminate_active()
        raise _Stopped(_STOP_REASON)

    for sig_name in ("SIGINT", "SIGTERM", "SIGHUP"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            installed[sig] = signal.getsignal(sig)
            signal.signal(sig, handler)
    try:
        yield
    finally:
        for sig, old in installed.items():
            signal.signal(sig, old)
        _CAPTURING = False


def finish(run: Run, status: str, text: str = "") -> None:
    run.data["status"] = status
    run.data.pop("pid", None)
    if status != "waiting":
        run.data["finished"] = wctx.utc_now()
    if status == "stopped":
        if text:
            run.data["error"] = text
        run.save()
        common.release_stands(list(run.data.get("stand_dirs") or []))
        common.release_taken(str(run.dir))
        hook = getattr(run.module, "finish", None)
        if hook:
            hook(run, status)
    elif status in ("completed", "failed", "needs_user_input"):
        report = _complete_report(run, status, text)
        run.data["report_path"] = str(report)
        common.report_add(run.data.get("project"), run.data.get("ticket"), getattr(run.module, "REPORT_KIND", run.scheme.skill), report,
                          (run.data.get("review") or {}).get("pr"))
        common.release_stands(list(run.data.get("stand_dirs") or []))
        common.release_taken(str(run.dir))
        hook = getattr(run.module, "finish", None)
        if hook:
            hook(run, status)
    run.save()


def drive(run: Run) -> int:
    headless = run.data.get("mode") == "headless"
    nested_call = _is_nested_stop()
    with _capture_signals():
        try:
            _check_stopping()
            if run.data.get("status") == "needs_user_input" and (run.dir / QUESTION_FILE).is_file():
                answered = common.unique_path(run.dir, "question-answered")
                (run.dir / QUESTION_FILE).rename(answered)
            ended = run.data.get("status")
            if ended in ("needs_user_input", "failed", "stopped") and (run.dir / REPORT_FILE).is_file():
                # The report of the stop would pass for the report step's own artifact.
                (run.dir / REPORT_FILE).rename(common.unique_path(run.dir, f"report-{ended}"))
            run.data.update(status="running", pid=os.getpid(), finished=None, question=None, error=None,
                            report_path=None, report_copy=None)
            run.save()
            before = getattr(run.module, "before_drive", None)
            if before:
                before(run)
            state = advance(run, headless)
        except (_Stopped, KeyboardInterrupt) as stopped:
            reason = str(stopped) or "stopped by KeyboardInterrupt"
            run_dispatch.terminate_active()
            _stop_tree(run, reason)
            if nested_call:
                raise
            return EXIT_FAILED
        except common.Stop as stop:
            run.data["question"] = stop.question
            finish(run, "needs_user_input", stop.question)
            return EXIT_STOP
        except Exception as error:
            run.data["error"] = f"{type(error).__name__}: {error}" if not isinstance(error, common.StepFailed) else str(error)
            finish(run, "failed", run.data["error"])
            return EXIT_FAILED
    finish(run, state)
    if state == "completed" and not headless:
        print(f"{run.scheme.skill} finished: {run.data['report_path']}")
        if run.data.get("report_copy"):
            print(f"report copy: {run.data['report_copy']}")
    return EXIT_DONE


def promote(run: Run, size: str) -> None:
    """A finished draft becomes `size`: the steps before the module's re-entry step stay done,
    the rest run again on the new size."""
    draft, start = getattr(run.module, "PROMOTE", (None, None))
    if not start:
        raise SchemeError(f"{run.scheme.skill} runs cannot be promoted")
    if run.size != draft or size == draft or size not in run.scheme.sizes:
        raise SchemeError(f"promote turns a {draft} run into one of {', '.join(s for s in run.scheme.sizes if s != draft)}; "
                          f"this run is {run.size}")
    if run.data.get("status") == "running":
        raise SchemeError(f"{run.dir} is running")
    names = [step.name for step in run.scheme.steps]
    run.data["size"] = size
    for index, step in enumerate(run.scheme.steps):
        if index < names.index(start):
            continue
        _record_path(run, index, step).unlink(missing_ok=True)
        artifact = run.dir / str(step.spec.get("artifact") or "")
        if step.kind == "chat" and artifact.is_file():
            artifact.rename(common.unique_path(run.dir, f"{artifact.stem}-{draft}", artifact.suffix))
    hook = getattr(run.module, "promoted", None)
    if hook:
        hook(run, draft)
    run.data.update(report_path=None, report_copy=None, question=None, error=None)
    run.mark(f"Promoted from {draft} to {size}; the run went on from {start}.")


def create(skill: str, *, target: str | None, workspace: str, size: str, vendor: str | None,
           ceiling: str | None, headless: bool, run_dir: str | None, project: str | None,
           options: dict[str, Any], extra: dict[str, Any] | None = None) -> Path:
    scheme = load(skill)
    if size not in scheme.sizes:
        raise SchemeError(f"{skill} has no size {size}; sizes: {', '.join(scheme.sizes)}")
    try:
        wctx.parse_target(target)
    except ValueError as error:
        raise SchemeError(str(error)) from error
    module = module_of(skill)
    slug = target or Path(workspace).name
    folder = common.make_run_dir(skill, slug, run_dir)
    if (folder / RUN_FILE).is_file():
        raise SchemeError(f"{folder} already holds a run; continue it with next")
    caller, origin = agent_vendors.session_id(), agent_vendors.home_vendor()
    chosen = agent_vendors.vendor_name(vendor) if vendor else getattr(module, "default_vendor", agent_vendors.home_vendor)()
    moved = None
    # The second run of a pair finds its place against the first one's vendor by itself.
    if headless and not options.get("for_develop") and options.get("pair_role") != "secondary":
        chosen, moved = chat_vendor(skill, chosen, ceiling, settled=options.get("main_vendor"))
    data = {
        "kind": RUN_KIND, "skill": skill, "size": size, "target": target,
        "workspace": str(Path(workspace).expanduser().resolve()),
        "vendor": chosen,
        "mode": "headless" if headless else "interactive", "ceiling": ceiling, "project": project,
        "status": "created", "created": wctx.utc_now(), "options": options, "marks": [moved] if moved else [],
        "warnings": [],
        **({VERSION_KEY: installed.version().name} if installed.version() else {}),
        **({"parent_chat": caller[1]} if caller else {}), **({"caller_vendor": origin} if origin else {}), **(extra or {}),
    }
    wctx.save_yaml_atomic(folder / RUN_FILE, data)
    return folder


def open_run(folder: Path) -> Run:
    data = wctx.load_yaml_mapping(folder / RUN_FILE)
    if data.get("kind") != RUN_KIND:
        raise SchemeError(f"{folder} holds no scheme run")
    run = Run(folder.resolve(), data, load(data["skill"]), module_of(data["skill"]))
    if data.get("status") == "running" and data.get("pid") is not None and not _pid_alive(data["pid"]):
        _stop_tree(run, f"process {data['pid']} is no longer running")
    return run


def stop_run(folder: Path, reason: str = "stopped by user") -> Run:
    folder = folder.resolve()
    data = wctx.load_yaml_mapping(folder / RUN_FILE)
    if data.get("kind") != RUN_KIND:
        raise SchemeError(f"{folder} holds no scheme run")
    pid = data.get("pid")
    if data.get("status") == "running" and _pid_alive(pid) and pid != os.getpid():
        for sig, wait_s in ((signal.SIGTERM, 5.0), (signal.SIGKILL, 2.0)):
            if not _pid_alive(pid):
                break
            with contextlib.suppress(OSError):
                os.kill(pid, sig)
            deadline = time.monotonic() + wait_s
            while _pid_alive(pid) and time.monotonic() < deadline:
                time.sleep(0.05)
    run = open_run(folder)
    if run.data.get("status") not in ("completed", "stopped"):
        _stop_tree(run, reason)
    return run


def status_text(run: Run) -> str:
    lines = [f"{run.scheme.skill} {run.size} on {run.data['vendor']}: {run.data.get('status')}  {run.dir}"]
    for index, step in enumerate(run.scheme.steps):
        record = record_of(run, index, step)
        tier = step.tier(run.size) if step.kind in ("agent", "run") else {}
        setting = " ".join(str(value) for value in tier.values())
        usage = record.get("usage") or ""
        lines.append(f"  {index + 1:02d} {step.name:<16} {step.kind:<6} {record.get('status', 'pending'):<16} {setting} {usage}".rstrip())
    if run.data.get("question"):
        lines.append(f"Question: {run.data['question']}")
    if run.data.get("report_path"):
        lines.append(f"Report: {run.data['report_path']}")
    return "\n".join(lines)


def cost(folder: Path) -> float:
    """What the agents of the run and of every run nested in it cost, in dollars."""
    total = 0.0
    for run_dir in run_tree(folder):
        for path in sorted((run_dir / STEPS_DIR).glob("*.yaml")):
            record = wctx.load_yaml_mapping(path)
            total += sum(float(item.get("cost_usd") or 0) for item in [*(record.get("jobs") or []), *(record.get("turns") or [])])
    return total


def run_tree(folder: Path) -> list[Path]:
    """The run and every run nested in its folder: a pair's runs, a nested review."""
    return sorted(path.parent for path in Path(folder).rglob(RUN_FILE)
                  if wctx.load_yaml_mapping(path).get("kind") == RUN_KIND)


def chat_dirs(folder: Path) -> list[Path]:
    """Every chat a run tree holds; project-master ends their processes on release."""
    return [run / CHAT_DIR for run in run_tree(folder) if (run / CHAT_DIR / "chat.yaml").is_file()]


def _parser(skill: str, module: ModuleType) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=getattr(module, "PROG", skill), description=f"Run the {skill} scheme.")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start", help="make the run folder and run up to the first chat step")
    start.add_argument("target", nargs="?")
    start.add_argument("--workspace", default=os.getcwd())
    start.add_argument("--size")
    start.add_argument("--vendor", choices=agent_vendors.NAMES)
    start.add_argument("--tier-ceiling", choices=("T2", "T3", "T4"))
    start.add_argument("--headless", action="store_true")
    start.add_argument("--run-dir")
    start.add_argument("--project")
    for flag, settings in getattr(module, "OPTIONS", ()):
        start.add_argument(flag, **settings)
    following = commands.add_parser("next", help="continue a run")
    following.add_argument("run_dir")
    given = following.add_mutually_exclusive_group()
    given.add_argument("--answer", help="the developer's answer to the run's question")
    given.add_argument("--answer-file", help="a file with the developer's answer")
    given.add_argument("--chat-decision", help="a decision the chat took without asking the developer; never dismisses a P0-P2 finding")
    given.add_argument("--chat-decision-file", help="a file with the chat's own decision")
    status = commands.add_parser("status", help="print a run's steps")
    status.add_argument("run_dir")
    stop = commands.add_parser("stop", help="stop a run and release its ticket and stands")
    stop.add_argument("run_dir")
    if getattr(module, "PROMOTE", None):
        promoted = commands.add_parser("promote", help="turn a finished draft run into a full size and continue it")
        promoted.add_argument("run_dir")
        promoted.add_argument("--size", default="standard")
    extra_commands = getattr(module, "add_commands", None)
    if extra_commands:
        extra_commands(commands)
    return parser


def _in_its_version(module: ModuleType, argv: list[str]) -> None:
    """A run goes on in the installed version that started it, with that version's steps and texts. The run is
    found before the arguments are read: its version may know a command or an option that this one does not."""
    file = installed.run_file(argv, RUN_FILE)
    with contextlib.suppress(OSError, ValueError, yaml.YAMLError):  # a run file nobody can read is reported below
        if file:
            installed.continue_in(wctx.load_yaml_mapping(file).get(VERSION_KEY), getattr(module, "PROG", ""), argv)


def main(skill: str, argv: list[str] | None = None) -> int:
    module = module_of(skill)
    _in_its_version(module, sys.argv[1:] if argv is None else argv)
    args = _parser(skill, module).parse_args(argv)
    try:
        if args.command == "status":
            print(status_text(open_run(Path(args.run_dir).expanduser())))
            return EXIT_DONE
        if args.command == "stop":
            run = stop_run(Path(args.run_dir).expanduser())
            print(f"{run.scheme.skill} stopped: {run.dir}")
            return EXIT_DONE
        if args.command == "next":
            run = open_run(Path(args.run_dir).expanduser().resolve())
            if args.answer_file:
                common.answer(run, Path(args.answer_file).expanduser().read_text(encoding="utf-8"))
            elif args.answer is not None:
                common.answer(run, args.answer)
            elif args.chat_decision_file:
                common.answer(run, Path(args.chat_decision_file).expanduser().read_text(encoding="utf-8"),
                              by=common.ANSWER_BY_CHAT)
            elif args.chat_decision is not None:
                common.answer(run, args.chat_decision, by=common.ANSWER_BY_CHAT)
            return drive(run)
        if args.command == "promote":
            run = open_run(Path(args.run_dir).expanduser().resolve())
            promote(run, args.size)
            return drive(run)
        handler = getattr(module, "handle_command", None)
        if handler:
            handled = handler(args)
            if handled is not None:
                return handled
        try:
            wctx.parse_target(args.target)
        except ValueError as error:
            raise SchemeError(str(error)) from error
        launched = getattr(module, "launch", lambda _args: None)(args)
        if launched is not None:
            return launched
        names = [flag.lstrip("-").replace("-", "_") for flag, _settings in getattr(module, "OPTIONS", ())]
        folder = create(skill, target=args.target, workspace=args.workspace, size=args.size or "standard", vendor=args.vendor,
                        ceiling=args.tier_ceiling, headless=args.headless, run_dir=args.run_dir,
                        project=args.project, options={name: getattr(args, name) for name in names})
        print(f"run: {folder}")
        run = open_run(folder)
        if not args.headless and not args.project:
            run.update(**{HINT_DUE: True})
        return drive(run)
    except (SchemeError, agent_models.RunnerError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


def main_review(argv: list[str] | None = None) -> int:
    return main("review-task", sys.argv[1:] if argv is None else argv)


def main_develop(argv: list[str] | None = None) -> int:
    return main("develop-task", sys.argv[1:] if argv is None else argv)


def main_brainstorm(argv: list[str] | None = None) -> int:
    return main("brainstorm-task", sys.argv[1:] if argv is None else argv)
