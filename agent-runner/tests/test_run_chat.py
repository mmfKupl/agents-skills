from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import run_chat
import run_manifest
from test_agent_runner import SCRIPTED_CLI, claude_step

# Each fake records how it was called, then prints what the real application prints.
FAKE_CLAUDE = """#!{python}
import json, os, sys, time
log = os.environ["FAKE_LOG"]
# A chat sends its message as stream-json; other callers send plain text or nothing.
line = sys.stdin.readline()
prompt = json.loads(line)["message"]["content"] if line.startswith("{{") else line + sys.stdin.read()
with open(log, "a") as handle:
    handle.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "prompt": prompt}}) + "\\n")
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "fable_limit":
    mode = "fable" if sys.argv[sys.argv.index("--model") + 1].startswith("claude-fable-") else "ok"
if mode == "slow":
    time.sleep(30)
if mode == "timer":
    # A run whose background command replies once more after its report: Claude Code prints
    # only that last reply, and the report stays in the session's transcript.
    folder = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "projects", "-repo")
    os.makedirs(folder, exist_ok=True)
    now = _dt_now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
    stamp = (now + __import__("datetime").timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    with open(os.path.join(folder, "claude-session-1.jsonl"), "w") as handle:
        for text in ("Reading the diff.", "### Verdict\\nfix first: the long report", "The timer had nothing left to do."):
            handle.write(json.dumps({{"type": "assistant", "timestamp": stamp,
                                      "message": {{"content": [{{"type": "text", "text": text}}]}}}}) + "\\n")
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": False,
                      "result": "The timer had nothing left to do.", "session_id": "claude-session-1", "usage": {{}}}}))
    sys.exit(0)
if mode == "crash":
    sys.stderr.write("boom: no credentials\\n")
    sys.exit(3)
# As Claude Code ends a turn that the usage limit stopped: an error, though `subtype` says success.
import datetime as _dt
_reset = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(days=1)  # always ahead of the clock
limited = ("You've hit your " + ("Fable" if mode == "fable" else "weekly") + " limit \u00b7 resets "
           + _reset.strftime("%b ") + str(_reset.day) + ", 6am (UTC)")
print(json.dumps({{
    "type": "result", "subtype": "error_during_execution" if mode == "error" else "success",
    "is_error": mode in ("error", "limit", "fable"),
    "result": "it broke" if mode == "error" else limited if mode in ("limit", "fable") else "sent" if mode == "sent" else "answer to: " + prompt,
    "session_id": "claude-session-1", "total_cost_usd": 0.25,
    "usage": {{"input_tokens": 10, "cache_read_input_tokens": 600, "cache_creation_input_tokens": 90,
              "output_tokens": 40}},
}}))
"""
FAKE_CODEX = """#!{python}
import json, os, sys
prompt = sys.stdin.read()
with open(os.environ["FAKE_LOG"], "a") as handle:
    handle.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "prompt": prompt}}) + "\\n")
events = [
    {{"type": "thread.started", "thread_id": "codex-thread-1"}},
    {{"type": "turn.started"}},
    {{"type": "item.completed", "item": {{"type": "agent_message", "text": "thinking aloud"}}}},
    {{"type": "item.completed", "item": {{"type": "agent_message", "text": "answer to: " + prompt}}}},
    {{"type": "turn.completed", "usage": {{"input_tokens": 700, "cached_input_tokens": 500,
                                          "cache_write_input_tokens": 0, "output_tokens": 30,
                                          "reasoning_output_tokens": 5}}}},
]
if os.environ.get("FAKE_MODE") == "error":
    events = events[:2] + [{{"type": "turn.failed", "error": {{"message": "usage limit reached"}}}}]
print("not json noise")
for event in events:
    print(json.dumps(event))
"""
FAKE_AGY = """#!{python}
import json, os, sys
prompt = sys.stdin.read()
with open(os.environ["FAKE_LOG"], "a") as handle:
    handle.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "prompt": prompt}}) + "\\n")
result = {{"conversation_id": "agy-conversation-1", "status": "SUCCESS",
          "response": "answer to: " + json.loads(prompt)["message"]["content"], "num_turns": 1,
          "usage": {{"input_tokens": 400, "output_tokens": 30, "thinking_tokens": 5, "cache_read_tokens": 100,
                    "total_tokens": 430}}}}
if os.environ.get("FAKE_MODE") == "error":
    result.update(status="ERROR", response="", error="authentication failed or timed out")
print("Authentication required" if os.environ.get("FAKE_MODE") == "error" else "not json noise")
for event in ({{"event": "init", "conversation_id": "agy-conversation-1", "init": {{}}}},
              {{"event": "step_update", "step_update": {{}}}}, {{"event": "result", "result": result}}):
    print(json.dumps(event))
"""


class RunChatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / "repo"
        self.workspace.mkdir()
        self.run_dir = self.root / "chat"
        self.log = self.root / "calls.jsonl"
        binaries = {}
        for name, text in (("claude", FAKE_CLAUDE), ("codex", FAKE_CODEX), ("agy", FAKE_AGY)):
            binaries[name] = self.root / f"fake-{name}"
            binaries[name].write_text(text.format(python=sys.executable))
            binaries[name].chmod(0o755)
        environment = patch.dict(os.environ, {
            **{key: "" for key in run_manifest.VENDOR_SESSION_VARS},
            "AGENT_RUNNER_CLAUDE_BIN": str(binaries["claude"]),
            "AGENT_RUNNER_CODEX_BIN": str(binaries["codex"]),
            "AGENT_RUNNER_ANTIGRAVITY_BIN": str(binaries["agy"]),
            "FAKE_LOG": str(self.log), "FAKE_MODE": "ok", "CLAUDE_CONFIG_DIR": str(self.root / "claude-home"),
            "AGENT_PROJECTS_HOME": str(self.root / "agent-projects"),
        })
        environment.start()
        self.addCleanup(environment.stop)

    def prompt(self, text: str, name: str = "prompt.md") -> str:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return str(path)

    def calls(self) -> list[dict]:
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def start(self, **kwargs: object) -> tuple[int, dict]:
        values = {"workspace": str(self.workspace), "model": "opus", "effort": "high",
                  "prompt_file": self.prompt("/review-task UIB-1"), "run_dir": str(self.run_dir)}
        values.update(kwargs)
        code, output = run_chat.start(**values)
        return code, yaml.safe_load(output)

    def test_route_follows_the_model_name_unless_a_vendor_is_given(self) -> None:
        self.assertEqual(run_chat.chat_route("opus", "auto"), ("claude", "claude-opus-5-5"))
        self.assertEqual(run_chat.chat_route("Sol", "auto"), ("codex", "gpt-6.2-sol"))
        self.assertEqual(run_chat.chat_route("claude-haiku-5-5", "auto"), ("claude", "claude-haiku-5-5"))
        self.assertEqual(run_chat.chat_route("opus", "codex"), ("codex", "gpt-6.2-sol"))
        self.assertEqual(run_chat.chat_route("terra", "claude"), ("claude", "claude-sonnet-5-5"))
        self.assertEqual(run_chat.chat_route("carbon", "auto"), ("gemini", "gemini-4-carbon"))
        self.assertEqual(run_chat.chat_route("gemini-4-neon", "auto"), ("gemini", "gemini-4-neon"))
        self.assertEqual(run_chat.chat_route("opus", "gemini"), ("gemini", "gemini-4-neon"))
        self.assertEqual(run_chat.chat_route("hydrogen", "codex"), ("codex", "gpt-6-luna"))
        with patch.dict(os.environ, {"CLAUDECODE": "1"}):
            self.assertEqual(run_chat.chat_route("opus", "cross"), ("gemini", "gemini-4-neon"))
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}):
            self.assertEqual(run_chat.chat_route("neon", "cross"), ("claude", "claude-opus-5-5"))

    def test_access_levels_are_limits_of_the_application_and_hold_on_the_next_turn(self) -> None:
        self.start(access="no_writes")
        argv = self.calls()[0]["argv"]
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "bypassPermissions")
        self.assertIn("Bash(git push:*)", argv)
        self.assertNotIn("--tools", argv)
        run_chat.resume(run_dir=str(self.run_dir), prompt_file=self.prompt("go on", "next.md"))
        self.assertIn("Bash(git push:*)", self.calls()[1]["argv"])     # a later turn keeps the level
        with self.assertRaisesRegex(run_manifest.ManifestError, "access notes needs a Claude model"):
            self.start(model="sol", access="notes", run_dir=str(self.root / "other"))
        with self.assertRaisesRegex(run_manifest.ManifestError, "access message needs a Claude model: Antigravity"):
            self.start(model="neon", access="message", run_dir=str(self.root / "other"))

    def test_claude_chat_starts_records_and_continues(self) -> None:
        code, summary = self.start(name="W review: UIB-1", worktree="uib-1-review")
        self.assertEqual(code, 0)
        self.assertEqual((summary["vendor"], summary["model"], summary["status"], summary["turn"]),
                         ("claude", "claude-opus-5-5", "completed", 1))
        self.assertEqual(summary["session"], "claude-session-1")
        self.assertEqual(summary["report"], "answer to: /review-task UIB-1")
        self.assertEqual(summary["usage"], {"input_tokens": 700, "cached_input_tokens": 600,
                                            "cache_write_input_tokens": 90, "output_tokens": 40})
        self.assertEqual(summary["cost_usd"], 0.25)
        first = self.calls()[0]
        self.assertEqual(first["argv"], [
            "-p", "--worktree", "uib-1-review", "--name", "W review: UIB-1",
            "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--model", "claude-opus-5-5", "--effort", "high",
        ])
        self.assertEqual((first["cwd"], first["prompt"]), (str(self.workspace), "/review-task UIB-1"))
        self.assertEqual(Path(summary["result"]).read_text(), "answer to: /review-task UIB-1")

        code, output = run_chat.resume(run_dir=str(self.run_dir), prompt_file=self.prompt("option A", "answer.md"))
        summary = yaml.safe_load(output)
        self.assertEqual((code, summary["turn"], summary["report"]), (0, 2, "answer to: option A"))
        second = self.calls()[1]
        self.assertEqual(second["argv"], [
            "-p", "--resume", "claude-session-1", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--model", "claude-opus-5-5", "--effort", "high",
        ])
        # The fake made no worktree, so the next turn stays in the repository folder.
        self.assertEqual(second["cwd"], str(self.workspace))
        record = yaml.safe_load((self.run_dir / "chat.yaml").read_text())
        self.assertEqual(record["cwd"], str(self.workspace))
        self.assertEqual([turn["status"] for turn in record["turns"]], ["completed", "completed"])
        self.assertEqual(record["status"], "completed")

    def test_claude_turn_keeps_its_report_when_a_late_reply_ends_it(self) -> None:
        with patch.dict(os.environ, {"FAKE_MODE": "timer"}):
            code, summary = self.start()
        self.assertEqual(code, 0)
        kept = "### Verdict\nfix first: the long report\n\n---\n\nThe timer had nothing left to do."
        self.assertEqual((summary["report"], Path(summary["result"]).read_text()), (kept, kept))

    def test_later_claude_turns_run_in_the_working_copy(self) -> None:
        copy = self.workspace / ".claude" / "worktrees" / "uib-1-review"
        copy.mkdir(parents=True)
        self.start(worktree="uib-1-review")
        run_chat.resume(run_dir=str(self.run_dir), prompt_file=self.prompt("go on", "answer.md"))
        self.assertEqual(self.calls()[1]["cwd"], str(copy))

    def test_codex_chat_starts_and_continues(self) -> None:
        code, summary = self.start(model="Sol", worktree="any", unrestricted=True)
        self.assertEqual(code, 0)
        self.assertEqual((summary["vendor"], summary["model"], summary["session"]),
                         ("codex", "gpt-6.2-sol", "codex-thread-1"))
        self.assertEqual(summary["report"], "answer to: /review-task UIB-1")
        self.assertEqual(summary["usage"], {"input_tokens": 700, "cached_input_tokens": 500,
                                            "cache_write_input_tokens": 0, "output_tokens": 30})
        self.assertIsNone(summary["cost_usd"])
        self.assertEqual(self.calls()[0]["argv"], [
            "exec", "--json", "--skip-git-repo-check", "-m", "gpt-6.2-sol", "-c",
            'model_reasoning_effort="high"', "-C", str(self.workspace), "--worktree",
            "--dangerously-bypass-approvals-and-sandbox", "-",
        ])
        code, _ = run_chat.resume(run_dir=str(self.run_dir), prompt_file=self.prompt("go on", "answer.md"))
        self.assertEqual(code, 0)
        self.assertEqual(self.calls()[1]["argv"], [
            "exec", "resume", "codex-thread-1", "--json", "--skip-git-repo-check", "-m", "gpt-6.2-sol",
            "-c", 'model_reasoning_effort="high"', "--dangerously-bypass-approvals-and-sandbox", "-",
        ])
        self.assertEqual(self.calls()[1]["cwd"], str(self.workspace))

    def test_later_codex_turns_run_in_the_working_copy_codex_made(self) -> None:
        copy = self.root / "codex-home" / "worktrees" / "38e5" / "repo"
        copy.mkdir(parents=True)
        known = {str(self.workspace)}
        with patch("run_chat._worktree_paths", side_effect=[known, known | {str(copy)}]):
            self.start(model="Sol", worktree="any")
        record = yaml.safe_load((self.run_dir / "chat.yaml").read_text())
        self.assertEqual(record["cwd"], str(copy))
        run_chat.resume(run_dir=str(self.run_dir), prompt_file=self.prompt("go on", "answer.md"))
        self.assertEqual(self.calls()[1]["cwd"], str(copy))

        # Two worktrees appeared at once, so there is no telling which one is the chat's.
        other = self.root / "chat-two"
        with patch("run_chat._worktree_paths", side_effect=[known, known | {str(copy), str(self.root)}]):
            self.start(model="Sol", worktree="any", run_dir=str(other))
        self.assertEqual(yaml.safe_load((other / "chat.yaml").read_text())["cwd"], str(self.workspace))

    def test_gemini_chat_starts_and_continues(self) -> None:
        code, summary = self.start(model="carbon", effort="xhigh", name="W review: UIB-1")
        self.assertEqual(code, 0)
        self.assertEqual((summary["vendor"], summary["model"], summary["effort"], summary["session"], summary["status"]),
                         ("gemini", "gemini-4-carbon", "xhigh", "agy-conversation-1", "completed"))
        self.assertEqual(summary["report"], "answer to: /review-task UIB-1")
        self.assertEqual(summary["usage"], {"input_tokens": 500, "cached_input_tokens": 100,
                                            "cache_write_input_tokens": 0, "output_tokens": 30})
        self.assertIsNone(summary["cost_usd"])
        first = self.calls()[0]
        # Carbon has no xhigh, and nobody approves a tool call here, whatever the access.
        self.assertEqual(first["argv"], [
            "--input-format", "stream-json", "--output-format", "stream-json", "--model", "gemini-4-carbon-high",
            "--dangerously-skip-permissions",
        ])
        self.assertEqual(first["prompt"], '{"event": "user", "message": {"content": "/review-task UIB-1"}}\n')
        self.assertEqual(first["cwd"], str(self.workspace))
        code, output = run_chat.resume(run_dir=str(self.run_dir), prompt_file=self.prompt("go on", "answer.md"))
        self.assertEqual((code, yaml.safe_load(output)["report"]), (0, "answer to: go on"))
        self.assertEqual(self.calls()[1]["argv"], [
            "--input-format", "stream-json", "--output-format", "stream-json", "--model", "gemini-4-carbon-high",
            "--conversation", "agy-conversation-1", "--dangerously-skip-permissions",
        ])

    def test_chat_record_with_the_old_vendor_name_continues_as_gemini(self) -> None:
        self.start(model="carbon", effort="xhigh")
        record_path = self.run_dir / "chat.yaml"
        record = yaml.safe_load(record_path.read_text())
        record["vendor"] = "antigravity"
        record_path.write_text(yaml.safe_dump(record))
        code, output = run_chat.resume(run_dir=str(self.run_dir), prompt_file=self.prompt("go on", "answer.md"))
        self.assertEqual((code, yaml.safe_load(output)["vendor"]), (0, "gemini"))
        self.assertEqual(yaml.safe_load(record_path.read_text())["vendor"], "gemini")

    def test_gemini_chat_gets_a_worktree_where_claude_code_would_make_it(self) -> None:
        import subprocess
        git = ["git", "-C", str(self.workspace), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "first"], check=True)
        copy = self.workspace / ".claude" / "worktrees" / "uib-1-review"
        self.start(model="neon", worktree="uib-1-review")
        self.assertEqual(self.calls()[0]["cwd"], str(copy))
        branch = subprocess.run([*git, "-C", str(copy), "branch", "--show-current"], stdout=subprocess.PIPE, text=True)
        self.assertEqual(branch.stdout.strip(), "worktree-uib-1-review")
        run_chat.resume(run_dir=str(self.run_dir), prompt_file=self.prompt("go on", "answer.md"))
        self.assertEqual(self.calls()[1]["cwd"], str(copy))
        # The name is taken, so a second chat does not start in the first one's worktree.
        with self.assertRaisesRegex(run_manifest.ManifestError, "cannot make the worktree"):
            self.start(model="neon", worktree="uib-1-review", run_dir=str(self.root / "chat-two"))
        self.assertEqual(len(self.calls()), 2)

    def test_worktree_paths_lists_the_repository_copies(self) -> None:
        self.assertEqual(run_chat._worktree_paths(str(self.workspace)), set())
        import subprocess
        subprocess.run(["git", "init", "-q", str(self.workspace)], check=True)
        self.assertEqual(run_chat._worktree_paths(str(self.workspace)), {str(self.workspace)})

    def test_unrestricted_claude_chat_skips_approvals(self) -> None:
        self.start(unrestricted=True)
        self.assertEqual(self.calls()[0]["argv"][-2:], ["--permission-mode", "bypassPermissions"])

    def test_failures_are_recorded_and_return_one(self) -> None:
        with patch.dict(os.environ, {"FAKE_MODE": "error"}):
            code, summary = self.start()
        self.assertEqual((code, summary["status"]), (1, "failed"))
        self.assertIn("error_during_execution: it broke", summary["error"])
        self.assertEqual(summary["session"], "claude-session-1")

        other = self.root / "chat-crash"
        with patch.dict(os.environ, {"FAKE_MODE": "crash"}):
            code, summary = self.start(run_dir=str(other))
        self.assertEqual((code, summary["status"], summary["session"]), (1, "failed", None))
        self.assertIn("printed no result", summary["error"])
        with self.assertRaisesRegex(run_manifest.ManifestError, "no session to continue"):
            run_chat.resume(run_dir=str(other), prompt_file=self.prompt("again", "answer.md"))

        codex = self.root / "chat-codex"
        with patch.dict(os.environ, {"FAKE_MODE": "error"}):
            code, summary = self.start(model="gpt-6.2-sol", run_dir=str(codex))
        self.assertEqual((code, summary["status"], summary["error"]), (1, "failed", "usage limit reached"))

        agy = self.root / "chat-agy"
        with patch.dict(os.environ, {"FAKE_MODE": "error"}):
            code, summary = self.start(model="neon", run_dir=str(agy))
        self.assertEqual((code, summary["status"], summary["error"]),
                         (1, "failed", "authentication failed or timed out"))
        self.assertEqual(run_chat._parse_gemini("Authentication required\n")["error"],
                         "the Antigravity run printed no result")

    def test_a_chat_that_fable_limit_stops_starts_over_on_opus(self) -> None:
        with patch.dict(os.environ, {"FAKE_MODE": "fable_limit"}):
            code, summary = self.start(model="fable", worktree="uib-1-review")
            self.assertEqual((code, summary["model"], summary["effort"], summary["turn"]),
                             (0, "claude-opus-5-5", "xhigh", 2))
            self.assertIn("hit your Fable limit", summary["fable_limit"]["error"])
            fable, opus = self.calls()
            # The same skill command, as the first message of a new session in the same worktree.
            self.assertEqual(opus["argv"][:3], ["-p", "--worktree", "uib-1-review"])
            self.assertEqual((opus["prompt"], opus["cwd"]), (fable["prompt"], str(self.workspace)))

            # A later turn goes on in its session.
            other = self.root / "chat-later"
            self.start(model="opus", run_dir=str(other))
            record = yaml.safe_load((other / "chat.yaml").read_text())
            record["model"] = "claude-fable-5-2"
            (other / "chat.yaml").write_text(yaml.safe_dump(record))
            code, output = run_chat.resume(run_dir=str(other), prompt_file=self.prompt("go on", "answer.md"))
        self.assertEqual((code, yaml.safe_load(output)["model"]), (0, "claude-opus-5-5"))
        self.assertEqual(self.calls()[-1]["argv"][:3], ["-p", "--resume", "claude-session-1"])

    def test_a_claude_turn_past_its_budget_goes_on_in_a_new_session_that_later_turns_continue(self) -> None:
        def result(text: str, session: str) -> dict:
            return {"type": "result", "subtype": "success", "is_error": False, "result": text,
                    "session_id": session, "usage": {}}

        cli = self.root / "scripted"
        cli.write_text(SCRIPTED_CLI.format(python=sys.executable))
        cli.chmod(0o755)
        script, calls = self.root / "script.json", self.root / "scripted.jsonl"
        # The deep budget: a checkpoint is asked for at 210000 tokens of context.
        script.write_text(json.dumps([
            [claude_step(215000, session="session-1"), "read", result("CHECKPOINT\nreviewed a.py", "session-1")],
            [result("the final review", "session-2")],
            [result("answer to the next message", "session-2")],
        ]))
        with patch.dict(os.environ, {"AGENT_RUNNER_CLAUDE_BIN": str(cli), "FAKE_CALLS": str(calls),
                                     "FAKE_SCRIPT": str(script)}):
            code, summary = self.start(name="W review: UIB-1")
            made = [json.loads(line) for line in calls.read_text().splitlines()]
            self.assertEqual((code, summary["status"], summary["session"], summary["report"]),
                             (0, "completed", "session-2", "the final review"))
            steer = json.loads((self.root / "scripted.jsonl.later-0").read_text())
            self.assertEqual(steer["message"]["content"], run_chat.CHECKPOINT_STEER)
            self.assertEqual(made[0]["compact_window"], "260000")
            # A new session, with the turn's message first and the checkpoint after it.
            self.assertNotIn("--resume", made[1]["argv"])
            handoff = made[1]["message"]["message"]["content"]
            self.assertTrue(handoff.startswith("/review-task UIB-1\n"))
            self.assertIn("reviewed a.py", handoff)
            record = yaml.safe_load((self.run_dir / "chat.yaml").read_text())
            self.assertEqual(record["turns"][0]["rotated"],
                             [{"session": "session-1", "context_peak_tokens": 215000, "ended": "checkpoint"}])
            run_chat.resume(run_dir=str(self.run_dir), prompt_file=self.prompt("go on", "next.md"))
        argv = [json.loads(line) for line in calls.read_text().splitlines()][2]["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], "session-2")

    def test_a_turn_that_runs_too_long_is_stopped(self) -> None:
        with patch.dict(os.environ, {"FAKE_MODE": "slow"}):
            code, summary = self.start(timeout_minutes=0.02)
        self.assertEqual((code, summary["status"]), (1, "timed_out"))
        self.assertIn("stopped after", summary["error"])
        record = yaml.safe_load((self.run_dir / "chat.yaml").read_text())
        self.assertEqual(record["status"], "timed_out")

    def test_bad_input_is_refused_before_anything_starts(self) -> None:
        with self.assertRaisesRegex(run_manifest.ManifestError, "unsupported effort"):
            self.start(effort="max")
        with self.assertRaisesRegex(run_manifest.ManifestError, "not a folder"):
            self.start(workspace=str(self.root / "missing"))
        with self.assertRaisesRegex(run_manifest.ManifestError, "prompt is empty"):
            self.start(prompt_file=self.prompt("  \n", "empty.md"))
        self.assertFalse(self.log.exists())
        self.start()
        with self.assertRaisesRegex(run_manifest.ManifestError, "already holds a chat"):
            self.start()
        with patch.dict(os.environ, {"AGENT_RUNNER_CLAUDE_BIN": "", "PATH": str(self.root)}):
            with self.assertRaisesRegex(run_manifest.ManifestError, "cannot find `claude`"):
                self.start(run_dir=str(self.root / "chat-no-binary"))

    def test_the_command_line_starts_and_continues_a_chat(self) -> None:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = run_manifest.main([
                "chat", "--workspace", str(self.workspace), "--model", "haiku", "--effort", "low",
                "--prompt-file", self.prompt("hello"), "--run-dir", str(self.run_dir),
            ])
        summary = yaml.safe_load(stdout.getvalue())
        self.assertEqual((code, summary["model"], summary["status"]), (0, "claude-haiku-5-5", "completed"))
        stdout = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = run_manifest.main(["chat-resume", str(self.run_dir), "--prompt-file", self.prompt("more", "a.md")])
        self.assertEqual((code, yaml.safe_load(stdout.getvalue())["turn"]), (0, 2))
        with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            code = run_manifest.main(["chat-resume", str(self.root / "nowhere"), "--prompt-file", self.prompt("x", "b.md")])
        self.assertEqual(code, 2)

    def test_cross_or_respect_reserve_skips_vendor_below_reserve(self) -> None:
        import usage_limits
        low_info = {"vendor": "claude", "model": "claude-opus-5-5", "left": 4.0,
                    "window": "seven_day", "resets": None, "reserve": 15}
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}), \
                patch.object(usage_limits, "below_reserve", return_value=low_info):
            code, summary = self.start(model="neon", vendor="cross")
        self.assertEqual(code, 0)
        self.assertEqual(summary["status"], "skipped_reserve")
        self.assertEqual(summary["vendor"], "claude")
        self.assertEqual(summary["reserve"]["left"], 4.0)
        self.assertFalse(self.log.exists())

    def test_ephemeral_worktree_runs_claude_without_worktree_flag_and_cleans_up(self) -> None:
        import subprocess
        git = ["git", "-C", str(self.workspace), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "first"], check=True)
        copy = self.workspace / ".claude" / "worktrees" / "ephem-1"
        code, summary = self.start(worktree="ephem-1", ephemeral_worktree=True, access="no_writes")
        self.assertEqual((code, summary["status"]), (0, "completed"))
        first = self.calls()[0]
        self.assertNotIn("--worktree", first["argv"])
        self.assertEqual(first["cwd"], str(copy))
        self.assertNotIn("Read(*/reports/*-review*.md)", first["argv"])
        self.assertFalse(copy.exists())

    def test_ephemeral_worktree_passes_ephemeral_cwd_to_codex_dash_c(self) -> None:
        import subprocess
        git = ["git", "-C", str(self.workspace), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "first"], check=True)
        copy = self.workspace / ".claude" / "worktrees" / "ephem-codex"
        code, summary = self.start(
            model="sol", effort="high", vendor="codex", worktree="ephem-codex",
            ephemeral_worktree=True, access="no_writes",
        )
        self.assertEqual((code, summary["status"]), (0, "completed"))
        argv = self.calls()[0]["argv"]
        c_idx = argv.index("-C")
        self.assertEqual(argv[c_idx + 1], str(copy))
        self.assertNotIn("--worktree", argv)
        self.assertFalse(copy.exists())

    def test_ephemeral_worktree_with_ref_checks_out_requested_commit(self) -> None:
        import subprocess
        git = ["git", "-C", str(self.workspace), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        (self.workspace / "marker.txt").write_text("v1\n", encoding="utf-8")
        subprocess.run([*git, "add", "marker.txt"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "c1"], check=True)
        c1 = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        (self.workspace / "marker.txt").write_text("v2\n", encoding="utf-8")
        subprocess.run([*git, "add", "marker.txt"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "c2"], check=True)

        checked_copy = run_chat._make_worktree(str(self.workspace), "ref-test", ref=c1)
        try:
            self.assertEqual((Path(checked_copy) / "marker.txt").read_text(encoding="utf-8"), "v1\n")
        finally:
            run_chat._remove_ephemeral_worktree(str(self.workspace), checked_copy, "ref-test")
        self.assertFalse(Path(checked_copy).exists())

    def test_gemini_main_answer_strips_intermediate_wakeup_blurbs_and_chat_budgets_pass_ratio(self) -> None:
        import run_dispatch

        for prof, (soft, hard, _, _) in run_dispatch.GEMINI_CHAT_BUDGETS.items():
            self.assertTrue(10 * hard <= 100 * (hard - soft) <= 15 * hard, prof)

        agy_dir = self.root / "agy-app"
        session_id = "agy-review-session-1"
        transcript = agy_dir / "brain" / session_id / ".system_generated" / "logs" / "transcript.jsonl"
        transcript.parent.mkdir(parents=True)
        entries = [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "content": "/review-task 7783"},
            {"type": "PLANNER_RESPONSE", "content": "Waiting for both independent diff-review passes to finish..."},
            {"type": "PLANNER_RESPONSE", "content": "### Verdict\nready: 0 blocking defects.\n\n### Findings\nnone"},
        ]
        transcript.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
        glued = "Waiting for both independent diff-review passes to finish...\n### Verdict\nready: 0 blocking defects.\n\n### Findings\nnone"
        with patch.dict(os.environ, {"ANTIGRAVITY_APP_DATA_DIR": str(agy_dir)}):
            cleaned = run_chat._gemini_main_answer(session_id, glued)
        self.assertTrue(cleaned.startswith("### Verdict\n"))
        self.assertNotIn("Waiting for both independent", cleaned)

    def test_vendor_home_and_auto_fallback_protect_low_reserve_claude_from_gemini_session(self) -> None:
        import usage_limits
        low_info = {"vendor": "claude", "model": "claude-opus-5-5", "left": 4.0,
                    "window": "seven_day", "resets": None, "reserve": 15}
        with patch.dict(os.environ, {"ANTIGRAVITY_AGENT": "1"}), \
                patch.object(usage_limits, "below_reserve", return_value=low_info):
            self.assertEqual(run_chat.chat_route("claude-opus-5-5", "home"), ("gemini", "gemini-4-neon"))
            self.assertEqual(run_chat.chat_route("t3", "auto"), ("gemini", "gemini-4-neon"))
            code, summary = self.start(
                model="claude-opus-5-5", vendor="auto", access="no_writes",
                run_dir=str(self.root / "auto-fallback"),
            )
            self.assertEqual((code, summary["vendor"], summary["model"], summary["status"]),
                             (0, "gemini", "gemini-4-neon", "completed"))

    def test_ephemeral_worktree_links_dependencies_keeps_clean_git_status_and_removes_all_files(self) -> None:
        git = ["git", "-C", str(self.workspace), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        (self.workspace / ".gitignore").write_text(
            "node_modules/\nfront/node_modules/\nfront/projects/*/node_modules/\nfront/dist/\nfront/version.json\n",
            encoding="utf-8",
        )
        (self.workspace / "front" / "projects" / "chat").mkdir(parents=True)
        (self.workspace / "front" / "projects" / "chat" / "package.json").write_text("{}\n", encoding="utf-8")
        (self.workspace / "front" / "projects" / "datasource").mkdir(parents=True)
        (self.workspace / "front" / "projects" / "datasource" / "package.json").write_text("{}\n", encoding="utf-8")
        (self.workspace / "front" / "app.ts").write_text("export const ok = true;\n", encoding="utf-8")
        subprocess.run([*git, "add", ".gitignore", "front"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)

        (self.workspace / "front" / "node_modules" / "karma").mkdir(parents=True)
        (self.workspace / "front" / "node_modules" / "karma" / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")
        (self.workspace / "front" / "projects" / "chat" / "node_modules" / "kysely").mkdir(parents=True)
        (self.workspace / "front" / "projects" / "chat" / "node_modules" / "kysely" / "index.js").write_text("1\n", encoding="utf-8")
        # Host-only datasource node_modules (no docker marker) must NOT be hardlinked into stand-capable worktrees
        (self.workspace / "front" / "projects" / "datasource" / "node_modules" / "oracledb").mkdir(parents=True)
        (self.workspace / "front" / "projects" / "datasource" / "node_modules" / "oracledb" / "index.js").write_text("1\n", encoding="utf-8")
        (self.workspace / "front" / "dist" / "bakery").mkdir(parents=True)
        (self.workspace / "front" / "dist" / "bakery" / "app.js").write_text("ok\n", encoding="utf-8")
        (self.workspace / "front" / "dist" / "test-out").mkdir(parents=True)
        (self.workspace / "front" / "dist" / "test-out" / "old.js").write_text("old\n", encoding="utf-8")
        (self.workspace / "front" / "version.json").write_text('{"version":"3.210.0"}\n', encoding="utf-8")

        copy = run_chat._make_worktree(str(self.workspace), "ephem-deps", link_deps=True)
        copy_path = Path(copy)
        try:
            self.assertTrue((copy_path / "front" / "node_modules" / "karma" / "index.js").is_file())
            self.assertTrue((copy_path / "front" / "projects" / "chat" / "node_modules" / "kysely" / "index.js").is_file())
            self.assertFalse((copy_path / "front" / "projects" / "datasource" / "node_modules").exists())
            self.assertTrue((copy_path / "front" / "dist").is_dir())
            self.assertFalse((copy_path / "front" / "dist").is_symlink())
            self.assertTrue((copy_path / "front" / "dist" / "bakery" / "app.js").is_file())
            self.assertFalse((copy_path / "front" / "dist" / "test-out").exists())
            self.assertTrue((copy_path / "front" / "version.json").is_file())
            status = subprocess.run(["git", "-C", copy, "status", "--porcelain"], capture_output=True, text=True, check=True)
            self.assertEqual(status.stdout.strip(), "")
        finally:
            run_chat._remove_ephemeral_worktree(str(self.workspace), copy, "ephem-deps")
        self.assertFalse(copy_path.exists())
        self.assertTrue((self.workspace / "front" / "node_modules" / "karma" / "index.js").is_file())


if __name__ == "__main__":
    unittest.main()
