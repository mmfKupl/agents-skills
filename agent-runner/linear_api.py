"""Reading Linear with the machine's key: one read query, and a ticket's text for a job that has no tracker."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from agent_projects import ProjectsError

LINEAR_URL = "https://api.linear.app/graphql"
KEY_VARIABLE = "AGENT_PROJECTS_LINEAR_KEY_FILE"
TICKET_TEXT_FILE = "ticket-text.md"
TICKET_QUERY = """
query($id: String!, $after: String) {
  issue(id: $id) {
    identifier title url description
    comments(first: 100, after: $after) {
      nodes { createdAt body user { name } botActor { name } }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""


def linear_key_file() -> Path:
    configured = os.environ.get(KEY_VARIABLE)
    if configured:
        return Path(configured).expanduser()
    primary = Path.home() / ".config" / "agent-projects" / "linear-api-key"
    if primary.is_file():
        return primary
    xdg = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    fallback = xdg / "linear" / "api-key"
    return fallback if fallback.is_file() else primary


def linear(query: str, variables: dict[str, Any] | None = None, timeout: float = 30) -> dict[str, Any]:
    """Send one read query. The key goes only into the request header, never into a message."""
    path = linear_key_file()
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise ProjectsError(f"the Linear key is missing: {path}") from error
    if not key or not key.isascii() or any(character.isspace() for character in key):
        raise ProjectsError(f"the Linear key file must hold the key alone, on one line: {path}")
    request = urllib.request.Request(
        LINEAR_URL, data=json.dumps({"query": query, "variables": variables or {}}).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": key},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as error:
        reason = "the key is not accepted" if error.code in (401, 403) else error.read(300).decode("utf-8", "replace")
        raise ProjectsError(f"Linear answered {error.code}: {reason}") from error
    except OSError as error:
        raise ProjectsError(f"Linear cannot be reached: {error}") from error
    except ValueError:
        # Never this error's own text: for a malformed request it can hold the key.
        raise ProjectsError("Linear cannot be reached: the request or the answer was malformed") from None
    if payload.get("errors"):
        raise ProjectsError(f"Linear refused the query: {payload['errors'][0].get('message')}")
    if not isinstance(payload.get("data"), dict):
        raise ProjectsError("Linear answered without data")
    return payload["data"]


def save_ticket_text(ticket: str, path: Path) -> None:
    """The description and every comment of `ticket`, word for word, into `path`. Without a key or an answer nothing is
    written: the review goes on without it."""
    comments: list[dict[str, Any]] = []
    after = None
    try:
        while True:
            issue = linear(TICKET_QUERY, {"id": ticket, "after": after}).get("issue")
            if not issue:
                return
            comments += issue["comments"]["nodes"]
            page = issue["comments"]["pageInfo"]
            if not page["hasNextPage"]:
                break
            after = page["endCursor"]
    except ProjectsError:
        return
    parts = [f"# {issue['identifier']}: {issue['title']}", str(issue["url"]), str(issue["description"] or "No description.")]
    parts += [f"## Comment by {(item['user'] or item['botActor'] or {}).get('name', 'unknown')}, {item['createdAt']}\n\n"
              f"{item['body']}" for item in sorted(comments, key=lambda item: item["createdAt"])]
    path.write_text("\n\n".join(parts) + "\n", encoding="utf-8")
