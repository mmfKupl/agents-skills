"""The recording of a change: what `evidence.yaml` says was walked, its check, the frames of its videos, and the
copies a verifier of a claim about it gets."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

import yaml

import findings as F
import scheme
import stand_place
import steps_common as common
import workflow_context as wctx
from review_access import CHECKOUT_DIR

EVIDENCE_FILE = "evidence.yaml"
# The recording of a review, kept when it is made again, and what the watcher said it lacks.
FIRST_EVIDENCE_FILE = "evidence-first.yaml"
MISSING_FILE = "missing-from-recording.md"
WATCH_FRAMES_DIR = "watch-frames"
WATCH_FRAMES_FILE = "watch-frames.yaml"
# The frames a verifier of a watch claim gets: those this many seconds around the moment the claim names.
WATCH_WINDOW_SECONDS = 3
OUTCOMES = ("success", "failure")
MEDIA_POINT = re.compile(r"^(?P<video>.*?)\s*@\s*(?P<minutes>\d+):(?P<seconds>\d+(?:\.\d+)?)\s*$")

def recording(folder: Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load((folder / EVIDENCE_FILE).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return value if isinstance(value, dict) else {}


def _in_folder(folder: Path, value: Any) -> Path | None:
    """A file evidence.yaml names by its path relative to the run folder, or None."""
    if not isinstance(value, str) or not value.strip() or Path(value).is_absolute() or ".." in Path(value).parts:
        return None
    path = folder / value.strip()
    return path if path.is_file() and path.resolve().is_relative_to(folder.resolve()) else None


def skipped_reason(folder: Path) -> str:
    evidence = recording(folder)
    return str(evidence.get("reason") or "").strip() if evidence.get("status") == "skipped" else ""


def media_files(folder: Path) -> tuple[list[Path], list[Path]]:
    """The videos and the screenshots that evidence.yaml lists, each a file in the run folder."""
    evidence = recording(folder)
    scenarios = evidence.get("scenarios") if evidence.get("status") == "done" else None
    videos: list[Path] = []
    shots: list[Path] = []
    for scenario in scenarios if isinstance(scenarios, list) else []:
        if not isinstance(scenario, dict):
            continue
        for value, found in ([scenario.get("video")], videos), (scenario.get("screenshots") or [], shots):
            for item in value if isinstance(value, list) else []:
                path = _in_folder(folder, item)
                if path and path not in found:
                    found.append(path)
    return videos, shots


def _clock(seconds: float) -> str:
    return f"{int(seconds // 60):02d}:{seconds % 60:04.1f}"


def cut_frames(run: scheme.Run, videos: list[Path]) -> tuple[list[str], int]:
    """Cuts each recording into frames and keeps their list for the verifiers; returns the lines that show them
    and how many there are."""
    lines: list[str] = []
    listed: dict[str, list[dict[str, Any]]] = {}
    for number, video in enumerate(videos, 1):
        frames, reason = common.video_frames(video, run.dir / WATCH_FRAMES_DIR / f"{number}-{video.stem}")
        listed[str(video.relative_to(run.dir))] = [{"path": str(path), "seconds": seconds} for path, seconds in frames]
        if frames:
            lines += [f"- {video}, as frames:", *(f"  - {path} ({_clock(seconds)})" for path, seconds in frames)]
        else:
            lines.append(f"- {video}: the video could not be split into frames ({reason})")
    wctx.save_yaml_atomic(run.dir / WATCH_FRAMES_FILE, listed)
    return lines, sum(len(frames) for frames in listed.values())


def watch_inputs(run: scheme.Run, claim: dict[str, Any], inputs: Path) -> None:
    """A claim seen in the recording is checked on copies, not on a stand: the screenshots and evidence.yaml at
    their paths relative to the run folder, and the frames of the video it names around its moment."""
    for shot in media_files(run.dir)[1]:
        copy = inputs / shot.relative_to(run.dir)
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(shot, copy)
    point = MEDIA_POINT.match(claim.get(F.MEDIA) or "")
    frames = wctx.load_yaml_mapping(run.dir / WATCH_FRAMES_FILE) if (run.dir / WATCH_FRAMES_FILE).is_file() else {}
    # That something is missing is seen only in everything that was recorded.
    if F.of_recording(claim):
        shown = frames
    elif point:
        named, moment = point.group("video").strip(), int(point.group("minutes")) * 60 + float(point.group("seconds"))
        videos = [video for video in frames if video == named] or [video for video in frames if Path(video).name == Path(named).name]
        shown = {}
        for video in videos:
            items = sorted(frames[video], key=lambda item: abs(float(item["seconds"]) - moment))
            shown[video] = [item for item in items if abs(float(item["seconds"]) - moment) <= WATCH_WINDOW_SECONDS] or items[:2]
    else:
        return
    for video, items in shown.items():
        for item in items:
            (inputs / "frames").mkdir(parents=True, exist_ok=True)
            name = "-".join(Path(video).with_suffix("").parts)
            shutil.copyfile(item["path"], inputs / "frames" / f"{name}-{Path(item['path']).name}")


def _recorded(folder: Path, value: Any, what: str) -> None:
    path = _in_folder(folder, value)
    if not path:
        raise ValueError(f"{what} {value!r} is not a file at a path relative to the run folder" if (folder / scheme.RUN_FILE).is_file()
                         else f"{what} {value!r} is not a file at a path relative to {folder}")
    if path.resolve().is_relative_to((folder / CHECKOUT_DIR).resolve()):
        raise ValueError(f"{what} {value} must be saved in the run folder, outside {CHECKOUT_DIR}/, which is removed")


def scenarios(folder: Path) -> list[dict[str, Any]]:
    return [item for item in recording(folder).get("scenarios") or [] if isinstance(item, dict)]


def has_media(folder: Path) -> bool:
    return any(media_files(folder))


def case_names(folder: Path) -> list[str]:
    return [f"{item.get('surface')}: {item.get('case')}" for item in recording(folder).get("cases") or [] if isinstance(item, dict)]


def names(folder: Path) -> list[str]:
    """The scenarios and the cases of a walk, which the next walk of the run keeps."""
    return [*(str(item.get("name")) for item in scenarios(folder)), *case_names(folder)]


def check_keeps(folder: Path, walked: list[str]) -> None:
    left = [name for name in walked if name not in names(folder)]
    if left:
        raise ValueError(f"{EVIDENCE_FILE}: the last walk also had {'; '.join(left)}: walk every scenario and case again, "
                         "under the same names")


def write_missing(folder: Path, gaps: list[str]) -> None:
    (folder / MISSING_FILE).write_text("# What the last recording lacked\n\nRecord these too, with everything that walk had.\n\n"
                                       + "".join(f"- {line}\n" for line in gaps), encoding="utf-8")


def gap_lines(claims: list[dict[str, Any]]) -> list[str]:
    return [f"{claim['title']}: {claim['what_happens']}" for claim in claims]


def _check_cases(folder: Path, cases: Any) -> None:
    """The list of cases: each surface with its successful and failing ones, each case shown by a file or excused."""
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"{EVIDENCE_FILE}: done needs its cases, the list written before the recording")
    recorded = [path for found in media_files(folder) for path in found]
    outcomes: dict[str, set[str]] = {}
    for number, item in enumerate(cases, 1):
        if not isinstance(item, dict) or not all(str(item.get(key) or "").strip() for key in ("surface", "case")):
            raise ValueError(f"{EVIDENCE_FILE}: case {number} needs its surface and its case")
        what = f"{EVIDENCE_FILE}: the case `{item['surface']}: {item['case']}`"
        if item.get("outcome") not in OUTCOMES:
            raise ValueError(f"{what}: outcome must be {' or '.join(OUTCOMES)}")
        outcomes.setdefault(item["surface"], set()).add(item["outcome"])
        if item.get("file"):
            if _in_folder(folder, item["file"]) not in recorded:
                raise ValueError(f"{what}: {item['file']!r} is not a video or a screenshot of a scenario")
        elif not str(item.get("reason") or "").strip():
            raise ValueError(f"{what} needs the file that shows it, or the reason it cannot be recorded")
    for surface, found in outcomes.items():
        if missing := [outcome for outcome in OUTCOMES if outcome not in found]:
            raise ValueError(f"{EVIDENCE_FILE}: the surface `{surface}` has no {missing[0]} case: add it with its file, "
                             "or with the reason there is none")


def check_recording(folder: Path, *, may_be_needless: bool = False) -> None:
    """Refuses an evidence.yaml that does not say what was walked, where, and with what result. `may_be_needless`: it may
    say that there is nothing to walk."""
    words = ("done", "skipped", *(("not_needed",) if may_be_needless else ()))
    try:
        evidence = yaml.safe_load((folder / EVIDENCE_FILE).read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"{EVIDENCE_FILE} is not valid YAML, quote a value that holds ': ' or '#': "
                         f"{str(error).splitlines()[0]}") from error
    if not isinstance(evidence, dict) or evidence.get("status") not in words:
        raise ValueError(f"{EVIDENCE_FILE}: status must be {' or '.join(words)}")
    if evidence["status"] != "done":
        if not str(evidence.get("reason") or "").strip():
            raise ValueError(f"{EVIDENCE_FILE}: a {evidence['status']} recording needs its reason")
        return
    walked = evidence.get("scenarios")
    if not isinstance(walked, list) or not walked:
        raise ValueError(f"{EVIDENCE_FILE}: done needs its scenarios")
    for number, scenario in enumerate(walked, 1):
        what = f"{EVIDENCE_FILE}: scenario {number}"
        if not isinstance(scenario, dict) or not str(scenario.get("name") or "").strip():
            raise ValueError(f"{what} needs a name")
        expected = scenario.get("expected")
        if not isinstance(expected, list) or not expected or not all(isinstance(item, str) and item.strip() for item in expected):
            raise ValueError(f"{what} needs the states it expected, a list of texts")
        if scenario.get("ran_on") not in stand_place.KINDS:
            raise ValueError(f"{what}: ran_on must be one of {', '.join(stand_place.KINDS)}")
        if scenario["ran_on"] == "local" and not str(scenario.get("why") or "").strip():
            raise ValueError(f"{what} ran on a local stand: `why` says what the preview could not do")
        if scenario.get("video"):
            _recorded(folder, scenario["video"], f"{what}: video")
        screenshots = scenario.get("screenshots") or []
        if not isinstance(screenshots, list):
            raise ValueError(f"{what}: screenshots must be a list")
        for shot in screenshots:
            _recorded(folder, shot, f"{what}: screenshot")
        assertions = scenario.get("assertions")
        if not isinstance(assertions, list) or not assertions or not all(
                isinstance(item, dict) and str(item.get("check") or "").strip() and item.get("result") in ("passed", "failed")
                for item in assertions):
            raise ValueError(f"{what} needs its Playwright assertions, each {{check, result: passed|failed}}")
    if not any(media_files(folder)):
        raise ValueError(f"{EVIDENCE_FILE}: done needs a video or a screenshot; with none, the recording is skipped")
    _check_cases(folder, evidence.get("cases"))
