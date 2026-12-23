"""The chat of a headless run whose context is full, with the numbers of the live run of 2026-12-23 (review of UIB-7044):
its first step ended at 120,480 tokens of 155,000, and the three sessions of its next one at 157,977, 161,790 and 159,334."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_vendors
import cli_supervisor
import scheme
import steps_common as common
from test_scheme import SchemeCase, wctx_status

CLI = """#!{python}
import json, os, pathlib, sys, time
calls = pathlib.Path(os.environ["FAKE_CALLS"])
number = len(calls.read_text().splitlines()) if calls.exists() else 0
message = json.loads(sys.stdin.readline())["message"]["content"]
with calls.open("a") as handle:
    handle.write(json.dumps({{"argv": sys.argv[1:], "message": message}}) + "\\n")
for step in json.load(open(os.environ["FAKE_SCRIPT"]))[number]:
    if step == "wait":
        time.sleep(30)
    elif "file" in step:
        path = pathlib.Path(step["file"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(step["text"])
    else:
        print(json.dumps(step), flush=True)
"""
FULL = (157977, 161790, 159334)


def step(session: str, context: int, text: str = "", command: str = "") -> dict[str, Any]:
    content = [*([{"type": "text", "text": text}] if text else []),
               *([{"type": "tool_use", "name": "Bash", "input": {"command": command}}] if command else [])]
    return {"type": "assistant", "session_id": session,
            "message": {"content": content, "usage": {"input_tokens": 1, "cache_read_input_tokens": context - 1}}}


def result(session: str, text: str = "written") -> dict[str, Any]:
    return {"type": "result", "subtype": "success", "is_error": False, "result": text, "session_id": session, "usage": {}}


class FullChatTest(SchemeCase):
    def setUp(self) -> None:
        super().setUp()
        cli = self.temp / "claude"
        cli.write_text(CLI.format(python=sys.executable), encoding="utf-8")
        cli.chmod(0o755)
        self.folder = self.start([{"name": "write", "chat": True, "artifact": "out.md"}, {"name": "between"},
                                  {"name": "polish", "chat": True, "artifact": "polish.md"}], headless=True)
        for patcher in (
            mock.patch.dict(os.environ, {**{key: "" for key in agent_vendors.SESSION_VARS}, "AGENT_RUNNER_CLAUDE_BIN": str(cli),
                                         "FAKE_CALLS": str(self.temp / "calls.jsonl"), "FAKE_SCRIPT": str(self.temp / "script.json"),
                                         "CLAUDE_CONFIG_DIR": str(self.temp / "claude-home")}),
            # The budget of a standard chat, with a grace a test can wait for.
            mock.patch.dict(agent_vendors.get("claude").CHAT_BUDGETS, {"standard": (155000, 180000, 0.3, 3)}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def file(self, name: str, text: str = "x") -> dict[str, str]:
        return {"file": str(self.folder / name), "text": text}

    def writes(self, name: str, session: str, context: int = 60000) -> list[Any]:
        return [step(session, context), self.file(name), result(session)]

    def fills(self, prefix: str) -> list[list[Any]]:
        """The three sessions of a turn that ends with `context_exhausted`; each does something new, so none is a loop."""
        return [[step(f"{prefix}{number}", 60000, command=f"node /tmp/ev7044/walk-{prefix}{number}.mjs"),
                 step(f"{prefix}{number}", context, text=f"recorded {prefix}{number}"), "wait"]
                for number, context in enumerate(FULL, 1)]

    def run_script(self, *sessions: list[Any]) -> int:
        (self.temp / "script.json").write_text(json.dumps(sessions), encoding="utf-8")
        return self.drive(self.folder)[0]

    def calls_made(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in (self.temp / "calls.jsonl").read_text().splitlines()]

    def test_a_fresh_chat_finishes_the_step_without_a_stop(self) -> None:
        first, second, third = self.fills("s")
        code = self.run_script(self.writes("out.md", "s1"), first, second, [self.file("evidence/free.mp4"), *third],
                               self.writes("polish.md", "t1"))
        self.assertEqual((code, wctx_status(self.folder)), (scheme.EXIT_DONE, "completed"))
        self.assertFalse((self.folder / "report-needs_user_input.md").exists())
        calls = self.calls_made()
        self.assertEqual(len(calls), 5)
        self.assertNotIn("--resume", calls[4]["argv"])
        packet = calls[4]["message"]
        self.assertIn("## Step polish", packet)
        self.assertIn("evidence/free.mp4", packet)
        # What the first chat did outside the run folder is told too.
        handoff = next(self.folder.glob("chat-full/handoff-*.md"))
        self.assertIn(str(handoff), packet)
        told = handoff.read_text(encoding="utf-8")
        self.assertIn("/tmp/ev7044/walk-s1.mjs", told)
        self.assertIn("recorded s3", told)
        run = scheme.open_run(self.folder)
        self.assertTrue(any("filled its context" in line and "polish.md" in line for line in run.data["warnings"]))
        record = scheme.record_of(run, 2, run.scheme.steps[2])
        self.assertEqual([turn.get("status") for turn in record["turns"]], ["context_exhausted", None])

    def test_a_second_one_that_fills_up_on_the_same_step_stops_the_run_and_next_starts_a_fresh_one(self) -> None:
        with mock.patch.object(common, "release_stands") as released:
            code = self.run_script(self.writes("out.md", "s1"), *self.fills("s"), *self.fills("t"), self.writes("polish.md", "u1"))
        self.assertEqual((code, wctx_status(self.folder)), (scheme.EXIT_STOP, "needs_user_input"))
        self.assertIn("context_exhausted", scheme.open_run(self.folder).data["question"])
        self.assertEqual(len(self.calls_made()), 7)
        released.assert_called()
        self.assertEqual(self.drive(self.folder)[0], scheme.EXIT_DONE)
        self.assertEqual(len(self.calls_made()), 8)
        self.assertNotIn("--resume", self.calls_made()[7]["argv"])

    def test_an_artifact_the_full_chat_finished_needs_no_second_chat(self) -> None:
        first, second, third = self.fills("s")
        self.assertEqual(self.run_script(self.writes("out.md", "s1"), first, second, [self.file("polish.md"), *third]),
                         scheme.EXIT_DONE)
        self.assertEqual(len(self.calls_made()), 4)

    def test_a_later_step_goes_to_the_same_chat_only_while_that_has_room(self) -> None:
        for number, (context, fresh) in enumerate(((60000, False), (120480, True))):
            with self.subTest(context=context):
                if number:
                    self.folder = scheme.create("fake-task", target=None, workspace=str(self.temp), size="standard", vendor="claude",
                                                ceiling=None, headless=True, run_dir=str(self.temp / "again"), project=None, options={})
                    (self.temp / "calls.jsonl").unlink()
                self.assertEqual(self.run_script(self.writes("out.md", "s1", context), self.writes("polish.md", "s2")), scheme.EXIT_DONE)
                call = self.calls_made()[1]
                self.assertEqual("--resume" not in call["argv"], fresh)
                self.assertEqual("chat-full/result-1.md" in call["message"], fresh)

    def test_a_refused_artifact_goes_back_to_the_chat_that_wrote_it(self) -> None:
        def check(run: scheme.Run) -> None:
            if (run.dir / "out.md").read_text() != "good":
                raise ValueError("not good")

        self.module.VALIDATORS = {"write": check}
        good = [step("s1", 121000), self.file("out.md", "good"), result("s1")]
        self.run_script(self.writes("out.md", "s1", 120480), good, self.writes("polish.md", "t1"))
        self.assertIn("--resume", self.calls_made()[1]["argv"])

    def test_the_next_chat_is_told_of_the_stand_the_first_one_took(self) -> None:
        checkout = self.folder / "checkout"
        stands = self.temp / "no-home" / common.project_stands.STANDS_FILE
        stands.parent.mkdir(parents=True)
        stand = {"services": ["bakery", "back"], "state": "running", "until": "2026-12-23T10:42:49Z", "started": "2026-12-23T09:43:00Z"}
        stands.write_text(yaml.safe_dump({"stands": [
            {**stand, "name": "uibakery-1a370cda8cc2", "worktree": str(checkout)},
            {**stand, "name": "uibakery-of-another-chat", "worktree": "/elsewhere"}]}), encoding="utf-8")
        scheme.open_run(self.folder).update(stand_dirs=[str(checkout)])
        with mock.patch.object(common, "release_stands"):
            self.run_script(*self.fills("s"), self.writes("out.md", "t1"), self.writes("polish.md", "t1"))
        packet = self.calls_made()[3]["message"]
        self.assertIn("uibakery-1a370cda8cc2 (bakery, back)", packet)
        self.assertNotIn("uibakery-of-another-chat", packet)
        self.assertIn(f"stand done --cwd {checkout}", packet)

    def test_a_stand_shared_with_another_run_is_told_by_the_folder_this_run_holds_it_with(self) -> None:
        stands = self.temp / "no-home" / common.project_stands.STANDS_FILE
        stands.parent.mkdir(parents=True)
        stands.write_text(yaml.safe_dump({"stands": [
            {"name": "shared", "services": ["back"], "state": "running", "until": "2026-12-23T10:42:49Z", "worktree": "/pair/first",
             "holders": [{"worktree": "/pair/first"}, {"worktree": "/pair/second"}]},
            {"name": "mockup", "services": ["storybook"], "state": "running", "until": "2026-12-23T10:42:49Z", "worktree": "/mockup",
             "holders": [{"worktree": "/mockup", "run": str(self.folder)}]},
            {"name": "of-another-run", "services": ["storybook"], "state": "running", "worktree": "/other",
             "holders": [{"worktree": "/other", "run": "/runs/other"}]}]}), encoding="utf-8")
        scheme.open_run(self.folder).update(stand_dirs=["/pair/second"])
        with mock.patch.object(common, "release_stands"):
            self.run_script(*self.fills("s"), self.writes("out.md", "t1"), self.writes("polish.md", "t1"))
        packet = self.calls_made()[3]["message"]
        self.assertIn("stand done --cwd /pair/second", packet)
        self.assertNotIn("/pair/first", packet)
        # One the chat took for a folder the run does not know is the run's too.
        self.assertIn("stand done --cwd /mockup", packet)
        self.assertNotIn("of-another-run", packet)

    def test_what_a_full_chat_sent_to_the_tracker_is_told(self) -> None:
        sent = {"type": "assistant", "session_id": "s1", "message": {"content": [
            {"type": "tool_use", "name": "mcp__linear__PostComment", "input": {"issueId": "UIB-7044", "body": "Closed out"}}],
            "usage": {"input_tokens": 60000}}}
        first, *others = self.fills("s")
        self.run_script([sent, *first], *others, self.writes("out.md", "t1"), self.writes("polish.md", "t1"))
        told = (self.folder / "chat-full" / "handoff-1.md").read_text(encoding="utf-8")
        self.assertIn("mcp__linear__PostComment", told)
        self.assertIn("UIB-7044", told)
        self.assertIn("comment", self.calls_made()[3]["message"].partition("## The chat before you")[2])

    def test_a_tool_a_gemini_chat_called_is_in_its_handoff(self) -> None:
        call = {"step_update": {"step_type": "tool", "state": "DONE", "tool_info": {"name": "call_mcp_tool", "parameters": {
            "ServerName": "linear_linear", "ToolName": "PostComment", "Arguments": {"issueId": "UIB-7044"}}}}}
        did = cli_supervisor.handoff(agent_vendors.get("gemini"), json.dumps(call), "")
        self.assertEqual(did["commands_run"], ['linear_linear PostComment {"issueId": "UIB-7044"}'])

    def again_from_the_first_step(self) -> None:
        """What a stop does to a run whose local stand went with it: its first step is asked for again."""
        (self.folder / "out.md").unlink()
        next((self.folder / scheme.STEPS_DIR).glob("*-write.yaml")).unlink()

    def test_after_a_second_stop_the_next_chat_is_told_of_every_full_one_also_when_another_step_came_first(self) -> None:
        first, second, third = self.fills("s")
        self.run_script(self.writes("out.md", "a1"), first, second, [self.file("evidence/s1.mp4"), *third], *self.fills("t"),
                        self.writes("out.md", "b1", 40000), self.writes("polish.md", "b1"))
        self.assertEqual(wctx_status(self.folder), "needs_user_input")
        os.utime(self.folder / "evidence/s1.mp4", (1, 1))  # as old as the first chat's turn, long before the second one's
        for folder in self.folder.glob("chat*/chat.yaml"):
            record = yaml.safe_load(folder.read_text())
            if folder.parent.name == "chat-full":
                record["turns"][-1]["started"] = "1970-01-01T00:00:00Z"
                folder.write_text(yaml.safe_dump(record))
        self.again_from_the_first_step()
        self.assertEqual(self.drive(self.folder)[0], scheme.EXIT_DONE)
        write, polish = self.calls_made()[-2:]
        self.assertNotIn("worked on this step before you", write["message"])
        self.assertIn("--resume", polish["argv"])
        for told in ("chat-full/handoff-", "chat-full-2/handoff-", "evidence/s1.mp4"):
            self.assertIn(told, polish["message"])

    def test_a_step_whose_own_chat_never_began_is_not_told_that_the_full_chat_of_an_earlier_step_was_its(self) -> None:
        first, second, third = self.fills("s")
        code = self.run_script(first, second, [self.file("out.md"), *third], [], self.writes("polish.md", "t1"))
        self.assertEqual(code, scheme.EXIT_FAILED)
        self.assertEqual(self.drive(self.folder)[0], scheme.EXIT_DONE)
        self.assertNotIn("worked on this step before you", self.calls_made()[-1]["message"])
        self.assertNotIn("written since", self.calls_made()[-1]["message"])

    def test_a_chat_that_ran_out_of_time_with_little_room_left_gets_no_new_step_and_is_told_of(self) -> None:
        slow = [step("a1", 120480, command="node /tmp/ev7044/walk.mjs"), "wait"]
        with mock.patch.object(scheme, "CHAT_TIMEOUT_MINUTES", 0.03):
            code = self.run_script(self.writes("out.md", "a1"), slow, self.writes("out.md", "b1"), self.writes("polish.md", "b1"))
        self.assertEqual(code, scheme.EXIT_STOP)
        self.again_from_the_first_step()
        self.assertEqual(self.drive(self.folder)[0], scheme.EXIT_DONE)
        write, polish = self.calls_made()[-2:]
        self.assertNotIn("--resume", write["argv"])
        handoff = self.folder / "chat-full" / "handoff-2.md"
        self.assertIn(str(handoff), polish["message"])
        self.assertIn("/tmp/ev7044/walk.mjs", handoff.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
