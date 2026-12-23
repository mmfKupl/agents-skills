"""What a review job may touch: it writes only in the disposable copy it works in, and reads
the tracker and GitHub by itself, and uses the place where the change runs that its packet names."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SANDBOX_MODE = "review_copy"
# The disposable copy of the change, in the run folder of a review.
CHECKOUT_DIR = "checkout"
# Commands that read GitHub. A sandboxed command has no network and does not see the credentials of `gh`,
# so each vendor runs exactly these outside its sandbox; `gh api` stays a read by the vendor's deny rules.
GITHUB_READS = (
    "gh api", "gh pr view", "gh pr diff", "gh pr checks", "gh pr list", "gh issue view", "gh issue list",
    "gh run view", "gh run list", "gh search",
)


HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")
LOOPBACK = ("localhost", "127.0.0.1")


def gh_read() -> str:
    return f"{Path(sys.executable).with_name('agent-projects')} gh-read"


def host_commands() -> list[str]:
    # Review threads and whether each is resolved come only from GraphQL, a request with a body, which the
    # deny rules of `gh api` refuse; the runner's own read-only command gives them.
    return [*GITHUB_READS, gh_read()]


def address_host(url: str) -> str | None:
    """The host of an address where the change runs, with the port it names, as a sandbox opens it: that address and
    no other. A host given by number is taken only on this machine."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or parts.username or parts.password:
        return None
    if host not in LOOPBACK and (not HOST.fullmatch(host) or host.rsplit(".", 1)[-1].isdigit()):
        return None
    try:
        port = parts.port or ({"http": 80, "https": 443}[parts.scheme] if host in LOOPBACK else None)
    except ValueError:
        return None
    return f"{host}:{port}" if port else host


def pull_request_note(number: int, repo: str | None) -> str:
    of = f"{number} --repo {repo}" if repo else str(number)
    return "\n".join([
        "## What you can open yourself", "",
        f"- The pull request, its checks and other pull requests it links to, with `gh`: `gh pr view {of}`, `gh pr checks {of}`.",
        f"- Its comments: `{gh_read()} pr-comments {of}`; its review threads with whether each is resolved: "
        f"`{gh_read()} review-threads {of}`. A colleague's remark is a candidate to check against the code, not a finding by itself.",
    ])


def permissions(read_hosts: list[str] | None, role: str = "reviewer") -> dict[str, Any]:
    """What the sandbox of a job opens besides its copy: GitHub to a reviewer, the running change to every job that got its address."""
    return {**({"host_commands": host_commands()} if role == "reviewer" else {}),
            **({"read_hosts": list(read_hosts or [])} if role == "reviewer" or read_hosts else {})}
