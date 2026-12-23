"""What a review job may touch: it writes only in the disposable copy it works in, and reads
the tracker, GitHub and the preview its packet names by itself."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SANDBOX_MODE = "review_copy"
# Commands that read GitHub. A sandboxed command has no network and does not see the credentials of `gh`,
# so each vendor runs exactly these outside its sandbox; `gh api` stays a read by the vendor's deny rules.
GITHUB_READS = (
    "gh api", "gh pr view", "gh pr diff", "gh pr checks", "gh pr list", "gh issue view", "gh issue list",
    "gh run view", "gh run list", "gh search",
)


HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")


def gh_read() -> str:
    return f"{Path(sys.executable).with_name('agent-projects')} gh-read"


def host_commands() -> list[str]:
    # Review threads and whether each is resolved come only from GraphQL, a request with a body, which the
    # deny rules of `gh api` refuse; the runner's own read-only command gives them.
    return [*GITHUB_READS, gh_read()]


def preview_hosts(url: str | None) -> list[str]:
    """The host of a public preview address; an address on the machine itself is never opened."""
    host = (urlsplit(url).hostname or "") if url and url.startswith("https://") else ""
    return [host] if HOST.fullmatch(host) and not host.rsplit(".", 1)[-1].isdigit() else []


def pull_request_note(number: int, repo: str | None, preview: str | None) -> str:
    of = f"{number} --repo {repo}" if repo else str(number)
    lines = [
        "## What you can open yourself", "",
        f"- The pull request, its checks and other pull requests it links to, with `gh`: `gh pr view {of}`, `gh pr checks {of}`.",
        f"- Its comments: `{gh_read()} pr-comments {of}`; its review threads with whether each is resolved: "
        f"`{gh_read()} review-threads {of}`. A colleague's remark is a candidate to check against the code, not a finding by itself.",
    ]
    if preview:
        lines.append(f"- The change deployed as a preview: {preview}. When your tools cannot open it, say so in warnings.")
    return "\n".join(lines)


def permissions(read_hosts: list[str] | None) -> dict[str, Any]:
    return {"host_commands": host_commands(), "read_hosts": list(read_hosts or [])}
