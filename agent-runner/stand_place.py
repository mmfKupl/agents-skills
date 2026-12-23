"""The place where the change runs while it is judged: what the chat's `stand` step writes in `stand.yaml`, what the
jobs of a run are told of it, and what their sandboxes open for it.

How a place is brought up is the repository's rule and the chat's work; a run without one goes on and says so.
"""

from __future__ import annotations

import re
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml

import review_access
import scheme
import steps_common as common
import workflow_context as wctx

STAND_FILE = "stand.yaml"
STEP = "stand"
KINDS = ("preview", "local")
# No way to run the change worked, or the change has nothing to run.
NO_PLACE = ("none", "not_needed")
ANSWER_SECONDS = 20
# A host as a job's warning writes it, and the words that say the job did not get to it.
NAMED_HOST = re.compile(r"(?<![\w.-])(?:localhost|[a-z0-9-]+(?:\.[a-z0-9-]+)+)(?::\d+)?", re.IGNORECASE)
REFUSED = re.compile(r"refus|den(?:y|ied)|block|reject|not allow|unreachable|\bfail|\b403\b|(?:not|n't) (?:be )?(?:reach|open|load)", re.IGNORECASE)
GIVEN_BACK = "given back when the jobs and the walk were done"


def read(path: Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return value if isinstance(value, dict) else {}


def silent(url: str) -> str | None:
    """Why nothing answers at `url`, or None when something does: any answer of the address itself below 500, since a page
    may ask to sign in and an API may have nothing at its root. An address of this machine is asked past the
    environment's proxy, which answers for itself. A stand's certificate is its own, so none is checked."""
    request = urllib.request.Request(url, headers={"User-Agent": "agent-runner"})
    here = request.host.rsplit(":", 1)[0] in review_access.LOOPBACK
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()),
                                         *([urllib.request.ProxyHandler({})] if here else []))
    try:
        with opener.open(request, timeout=ANSWER_SECONDS):
            return None
    except urllib.error.HTTPError as error:
        # 407 is a proxy that wants a sign-in of its own.
        return f"{url} answers {error.code}" if error.code >= 500 or error.code == 407 else None
    except (OSError, ValueError) as error:
        return f"{url} does not answer: {error}"


def _argv(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(item, str) and item for item in value)


def _check_tests(tests: Any, checkout: Path) -> None:
    if not isinstance(tests, list):
        raise ValueError(f"{STAND_FILE}: tests must be a list of {{name, cwd, argv}}")
    for number, test in enumerate(tests, 1):
        if not isinstance(test, dict) or not str(test.get("name") or "").strip() or not _argv(test.get("argv")):
            raise ValueError(f"{STAND_FILE}: test {number} needs a name and argv, a list of texts")
        cwd = (checkout / str(test.get("cwd") or ".")).resolve()
        if not cwd.is_relative_to(checkout.resolve()) or not cwd.is_dir():
            raise ValueError(f"{STAND_FILE}: test {number}: cwd is a folder of the checkout, given relative to it")


def check(path: Path, head: str, *, checkout: Path, pull_request: bool) -> None:
    """Refuses a stand.yaml that a job could not rely on. With a pull request the preview is the default: a local place says
    why this change needs one."""
    try:
        place = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ValueError(f"{STAND_FILE} is not valid YAML, quote a value that holds ': ' or '#': "
                         f"{str(error).splitlines()[0]}") from error
    if not isinstance(place, dict) or place.get("status") not in ("ready", *NO_PLACE):
        raise ValueError(f"{STAND_FILE}: status must be ready, {' or '.join(NO_PLACE)}")
    _check_tests(place.get("tests") or [], checkout)
    if place["status"] in NO_PLACE:
        if not str(place.get("reason") or "").strip():
            raise ValueError(f"{STAND_FILE}: {place['status']} needs its reason")
        return
    if place.get("kind") not in KINDS:
        raise ValueError(f"{STAND_FILE}: kind must be one of {', '.join(KINDS)}")
    if pull_request and place["kind"] == "local" and not str(place.get("why") or "").strip():
        raise ValueError(f"{STAND_FILE}: the change has a pull request, whose preview is the default place: a local stand "
                         "needs `why`, what the preview cannot do or what stopped it from coming up")
    also = place.get("also") or []
    if not isinstance(also, list):
        raise ValueError(f"{STAND_FILE}: also must be a list of addresses")
    for url in (place.get("url"), *also):
        if not isinstance(url, str) or not review_access.address_host(url):
            raise ValueError(f"{STAND_FILE}: {url!r} is not an http or https address by name, or of this machine")
    if place.get("head") != head:
        raise ValueError(f"{STAND_FILE}: the place serves {place.get('head')}, the change under review is {head}: "
                         "bring up one that serves it")
    problem = silent(place["url"])
    if problem:
        raise ValueError(f"{STAND_FILE}: {problem}")


def without(run: scheme.Run, reason: str) -> None:
    """The run goes on with no place, and a stand the chat took before it gave up is given back."""
    common.release_stands(list(run.data.get("stand_dirs") or []))
    path = run.dir / STAND_FILE
    kept = {"tests": tests} if (tests := _usable_tests(run, read(path))) else {}
    wctx.save_yaml_atomic(path, {"status": "none", "reason": reason, **kept})


def _usable_tests(run: scheme.Run, place: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        _check_tests(place.get("tests") or [], run.dir / review_access.CHECKOUT_DIR)
    except ValueError:
        return []
    return list(place.get("tests") or [])


def give_back(path: Path) -> None:
    """Writes down that a local place is gone, for whoever reads its file after its stand was released."""
    place = read(path)
    if place.get("status") == "ready" and place.get("kind") == "local":
        wctx.save_yaml_atomic(path, {**place, "status": "none", "reason": GIVEN_BACK})


def forget(path: Path) -> None:
    """After a stop the run's stands are gone and what stood in the way of one may be too, so a continued run asks for a
    place again. A preview that was ready stays, since the check of its file asks the address itself; so do `not_needed` and
    a place that had done its work."""
    place = read(path)
    stays = (place.get("status") == "not_needed" or place.get("reason") == GIVEN_BACK
             or (place.get("status") == "ready" and place.get("kind") == "preview"))
    if path.is_file() and not stays:
        path.rename(common.unique_path(path.parent, f"{path.stem}-stopped", path.suffix))


def running(run: scheme.Run, head: str, path: Path | None = None) -> dict[str, Any] | None:
    """The place, when it serves `head` and answers now. Why it is not there is a warning of the run. `path`: its
    file, else the one a review inside another run was given, else the run's own."""
    path = path or Path(run.option("stand_file") or run.dir / STAND_FILE)
    if not path.is_file():
        return None
    place = read(path)
    if place.get("status") == "not_needed":
        return None
    if place.get("status") != "ready":
        problem = str(place.get("reason") or "no reason given")
    elif place.get("head") != head:
        problem = f"it serves {str(place.get('head'))[:12]}, not {head[:12]}"
    else:
        problem = silent(place["url"]) or ""
    if not problem:
        return place
    run.warn([f"the jobs had no place where the change runs: {problem}"])
    return None


def hosts(place: dict[str, Any] | None) -> list[str]:
    """What a job's sandbox opens for the place."""
    found = (review_access.address_host(url) for url in (place["url"], *(place.get("also") or []))) if place else ()
    return list(dict.fromkeys(host for host in found if host))


def _same_place(host: str, known: str) -> bool:
    """Whether `host` is another address of the place that `known` belongs to: a name under it, or one beside it that holds
    its first label whole, as `share-pr-7.example.com` beside `pr-7.example.com`. On this machine only the port differs."""
    if known in review_access.LOOPBACK or host in review_access.LOOPBACK:
        return known in review_access.LOOPBACK and host in review_access.LOOPBACK
    (label, _, parent), (own, _, beside) = host.partition("."), known.partition(".")
    return host.endswith(f".{known}") or (parent == beside and f"-{own}-" in f"-{label}-")


def missed(place: dict[str, Any] | None, warnings: list[str]) -> list[str]:
    """The addresses of the place that a job was refused, by its warnings, because `stand.yaml` does not name them."""
    opened = hosts(place)
    names = {host.partition(":")[0] for host in opened}
    found: dict[str, None] = {}
    for line in (line for line in warnings if REFUSED.search(line)):
        for match in NAMED_HOST.finditer(line):
            host = match.group().lower()
            name, _, port = host.partition(":")
            if name in review_access.LOOPBACK:
                unopened = bool(port) and host not in opened
            else:
                host, unopened = name, name not in names
            if unopened and any(_same_place(name, known) for known in names):
                found[host] = None
    return list(found)


def warn_missed(run: scheme.Run, place: dict[str, Any] | None) -> None:
    """Says in the report which address of the place the jobs could not see. None is opened on a job's word."""
    run.warn([f"{STAND_FILE} does not name {host}, another address of the same place, so a job's sandbox refused it: that job did "
              "not see what runs there" for host in missed(place, run.data.get("warnings") or [])])


def note(place: dict[str, Any] | None) -> list[str]:
    """What a job is told of the place, as a part of its packet."""
    if not place:
        return []
    return ["\n".join([
        "## Where the change runs", "",
        f"- {place['url']} serves this change at {place['head']}"
        + (f"; the same place also answers at {', '.join(place['also'])}" if place.get("also") else "") + ".",
        f"- Signing in: {place.get('sign_in') or 'nobody said how; a page may not need it'}.",
        *([f"- {place['notes']}"] if place.get("notes") else []),
        "- You may use it as a user's browser does, with requests that change data too. Other jobs use it at the same time, "
        "so make an account and records of your own, and leave shared settings and the records of others as they are.",
        "- It runs the change as it is; to see the effect of an edit in your copy, run a test there.",
        "- When your tools cannot reach one of its addresses, or refuse a request that writes, say so in the warnings, with the "
        "address, and check another way.",
    ])]
