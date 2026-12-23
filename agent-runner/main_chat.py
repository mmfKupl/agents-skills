"""The chat that started the runner: the model it runs on and what the person wrote in it."""

from __future__ import annotations

import re
from typing import Any

import agent_vendors
from agent_models import RunnerError

DEVELOP_TASK_INVOCATION = re.compile(r"(?<![\w/.-])[$/]?develop-task(?![\w/-])")
# What a message holds besides the request itself: commands, ticket ids, mode letters.
_TRIGGER_WORDS = re.compile(
    r"(?:[$!/]?develop-task|[$!/]?post-scope|[$!/]?brainstorm-task|[$!/]?ui-mockup|\b[A-Z]{2,10}-\d+\b|\b[ME]\b)",
    re.IGNORECASE,
)
# A triggering message with fewer words than this says too little alone, so the messages
# before it go to the worker too.
SHORT_REQUEST_WORDS = 15
MESSAGE_CHARS = 1500


def model_info() -> dict[str, Any]:
    """The model the chat answered with last: `vendor`, `model`, `raw_model`, `effort`."""
    session = agent_vendors.session_id()
    if session is None:
        raise RunnerError("the runner was not started from a Claude Code, Antigravity or Codex chat")
    vendor, chat = session
    info = agent_vendors.get(vendor).main_model(chat)
    if info is None:
        raise RunnerError(f"cannot find the {agent_vendors.label(vendor)} transcript of chat {chat}")
    return info


def _own_words(message: str) -> str:
    """A message without what the person did not type as a request: injected context, quotes, code."""
    if message.lstrip().startswith(("<skill>", "<environment_context>", "<recommended_plugins>", "# AGENTS.md")):
        return ""
    if "<response-annotations>" in message:
        message = message.partition("## My request:")[2]
    lines = []
    fence = None
    for line in message.splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            token = marker.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            continue
        if fence is None and not line.lstrip().startswith(">"):
            lines.append(re.sub(r"`+[^`\n]*`+", "", line))
    return "\n".join(lines)


def _clip(messages: list[str], budget: int) -> list[str]:
    """The newest messages that fit the budget, oldest first, each cut to `MESSAGE_CHARS`."""
    kept: list[str] = []
    used = 0
    for message in reversed(messages):
        clipped = message if len(message) <= MESSAGE_CHARS else message[:MESSAGE_CHARS].rstrip() + " [...]"
        if used + len(clipped) > budget and kept:
            break
        kept.append(clipped)
        used += len(clipped) + 8
    kept.reverse()
    return kept


def verbatim_request(max_chars: int = 4000) -> str | None:
    """The person's request in their own words, for the worker's contract.

    It is the last message that calls develop-task, or the last message when none does, with
    the messages after it and, when it is short, the messages before it. None when the runner
    was not started from a chat or the chat's transcript is not on this machine.
    """
    session = agent_vendors.session_id()
    if session is None:
        return None
    vendor, chat = session
    messages = [text for _, text in agent_vendors.get(vendor).human_messages(chat)]
    if not messages:
        return None
    calls = [index for index, text in enumerate(messages) if DEVELOP_TASK_INVOCATION.search(_own_words(text))]
    pivot = calls[-1] if calls else len(messages) - 1
    text = messages[pivot]
    words = [word for word in re.findall(r"\w+", _TRIGGER_WORDS.sub(" ", text)) if len(word) > 1]
    before = _clip(messages[:pivot], max_chars) if len(words) < SHORT_REQUEST_WORDS else []
    after = _clip(messages[pivot + 1 :], max_chars)
    if not before and not after:
        return text
    blocks = []
    if before:
        blocks.append("Earlier developer messages in this chat (verbatim):\n" + "\n\n---\n\n".join(before))
    blocks.append(f"Triggering message:\n{text}")
    if after:
        blocks.append("Subsequent developer messages in this chat (verbatim):\n" + "\n\n---\n\n".join(after))
    return "\n\n".join(blocks)
