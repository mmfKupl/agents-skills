#!/usr/bin/env python3
"""Convert Codex custom agent TOML files into Claude Code subagent Markdown files."""

import json
import re
import sys
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None

READ_ONLY_TOOLS = "Read, Grep, Glob, Bash, WebFetch, WebSearch"

CLAUDE_RUNTIME_NOTE = """## Claude Code runtime

These instructions apply across Codex, Claude Code, and Antigravity. In Claude Code:
- read `CLAUDE.md` files as well as `AGENTS.md` files;
- model tiers map across vendors at the same effort: `T1` (`haiku` / `gemini-4-hydrogen` / `gpt-6-luna`),
  `T2` (`sonnet` / `gemini-4-hydrogen` / `gpt-6.1-terra`), `T3` (`opus` / `gemini-4-neon` / `gpt-6.2-sol`),
  `T4` (`fable` / `gemini-4-neon` `xhigh` / `gpt-6.2-astra`);
- there is no runner backend inside this subagent turn: you were started as a Claude Code subagent;
- do not start further subagents."""


def load_toml(path: Path) -> dict:
    text = path.read_text()
    if tomllib is not None:
        return tomllib.loads(text)
    # Minimal fallback for the flat key = "..." / key = """...""" files in agents/.
    data = {}
    for match in re.finditer(r'^(\w+)\s*=\s*"""\n?(.*?)"""', text, re.S | re.M):
        data[match.group(1)] = match.group(2)
    for match in re.finditer(r'^(\w+)\s*=\s*"((?:[^"\\]|\\.)*)"\s*$', text, re.M):
        data.setdefault(match.group(1), json.loads(f'"{match.group(2)}"'))
    return data


def convert(path: Path) -> str:
    agent = load_toml(path)
    for key in ("name", "description", "developer_instructions"):
        if not agent.get(key):
            raise ValueError(f"{path}: missing {key}")
    lines = [
        "---",
        f"name: {agent['name']}",
        f"description: {json.dumps(agent['description'], ensure_ascii=False)}",
    ]
    if agent.get("sandbox_mode", "read-only") == "read-only":
        lines.append(f"tools: {READ_ONLY_TOOLS}")
    lines += [
        "---",
        "",
        f"<!-- Generated from agents/{path.name} by scripts/codex_agents_to_claude.py. Edit the TOML, not this file. -->",
        "",
        agent["developer_instructions"].strip(),
        "",
        CLAUDE_RUNTIME_NOTE,
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: codex_agents_to_claude.py <agents-dir> <output-dir>", file=sys.stderr)
        return 2
    source, target = Path(argv[1]), Path(argv[2])
    target.mkdir(parents=True, exist_ok=True)
    active_names = {f"{path.stem}.md" for path in source.glob("*.toml")}
    for existing in sorted(target.glob("*.md")):
        if existing.name in active_names:
            continue
        try:
            text = existing.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "<!-- Generated from agents/" in text:
            existing.unlink()
            print(f"Removed retired generated agent {existing}")
    for path in sorted(source.glob("*.toml")):
        out = target / f"{path.stem}.md"
        out.write_text(convert(path))
        print(f"Converted {path.name} -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
