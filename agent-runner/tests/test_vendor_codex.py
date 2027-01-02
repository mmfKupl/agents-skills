"""Codex as a vendor: its models by tier, its jobs, its chats, its transcript and its limits."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_models
import agent_runner as runner
import closed_folders
import findings
import review_access
import run_chat
import run_dispatch
import steps_common
import test_agent_runner as base
import usage_limits
import vendor_codex
import vendor_routing

CODEX = shutil.which("codex")
JAILED = sys.platform == "linux" and CODEX and shutil.which("bwrap")
JAVA = shutil.which("java") and shutil.which("javac")
# A JVM that attaches to itself, as inline Mockito does; HotSpot takes the attach only through /tmp, whatever TMPDIR says.
ATTACH = """\
import com.sun.tools.attach.VirtualMachine;
public class Attach {
    public static void main(String[] a) throws Exception {
        if (a.length > 0) { VirtualMachine.attach(a[0]).detach(); return; }
        String java = System.getProperty("java.home") + "/bin/java";
        Process p = new ProcessBuilder(java, "-cp", System.getProperty("java.class.path"), "Attach",
                String.valueOf(ProcessHandle.current().pid())).inheritIO().start();
        System.exit(p.waitFor());
    }
}
"""
ASTRA, TERRA = "gpt-6.3-astra", "gpt-6.1-terra"

# Records the call with the schema it was given, then prints the given answer.
FAKE_CODEX = """#!{python}
import json, os, sys
from pathlib import Path
argv = sys.argv[1:]
schema = json.loads(Path(argv[argv.index("--output-schema") + 1]).read_text()) if "--output-schema" in argv else None
with open(os.environ["FAKE_CODEX_LOG"], "a") as log:
    log.write(json.dumps({{"argv": argv, "stdin": sys.stdin.read(), "cwd": os.getcwd(), "schema": schema}}) + "\\n")
sys.stdout.write(os.environ["FAKE_CODEX_RESPONSE"])
"""


def codex_stream(*messages: str, end: dict[str, object] | None = None) -> str:
    """What `codex exec --json` prints, in the shape codex-cli 0.179.0 printed on 2026-12-23."""
    events: list[dict[str, object]] = [
        {"type": "thread.started", "thread_id": "thread-1"}, {"type": "turn.started"},
        {"type": "item.completed", "item": {"id": "item_1", "type": "command_execution",
                                            "command": "/bin/bash -lc 'git status'", "exit_code": 0}},
        {"type": "item.completed", "item": {"id": "item_2", "type": "file_change",
                                            "changes": [{"path": "/repo/a.py", "kind": "update"}]}},
    ]
    events += [{"type": "item.completed", "item": {"id": f"message_{index}", "type": "agent_message", "text": text}}
               for index, text in enumerate(messages)]
    events.append(end or {"type": "turn.completed", "usage": {
        "input_tokens": 500, "cached_input_tokens": 100, "cache_write_input_tokens": 0,
        "output_tokens": 20, "reasoning_output_tokens": 5}})
    return "".join(json.dumps(event) + "\n" for event in events)


def failed(message: str) -> dict[str, object]:
    return {"type": "turn.failed", "error": {"message": message}}


def settings(argv: list[str]) -> dict[str, object]:
    """The CLI's `-c key=value` options, read as TOML as Codex reads them."""
    return {key: tomllib.loads(f"value = {value}")["value"]
            for flag, option in zip(argv, argv[1:]) if flag == "-c" for key, value in [option.split("=", 1)]}


class CodexModelTests(unittest.TestCase):
    def test_the_tier_sets_the_reasoning_whatever_effort_the_scheme_names(self) -> None:
        for effort in agent_models.EFFORTS:
            self.assertEqual(steps_common.model_for("codex", "T2", effort, None), (ASTRA, "medium"))
            self.assertEqual(steps_common.model_for("codex", "T3", effort, None), (ASTRA, "high"))
            self.assertEqual(steps_common.model_for("codex", "T4", effort, None), (ASTRA, "xhigh"))
        # A ceiling lowers the tier, and T4 lifts the strongest steps, as on the other vendors.
        self.assertEqual(steps_common.model_for("codex", "T3", "xhigh", "T2"), (ASTRA, "medium"))
        self.assertEqual(steps_common.model_for("codex", "T3", "xhigh", "T4"), (ASTRA, "xhigh"))
        self.assertEqual(steps_common.model_for("codex", "T3", "high", "T4"), (ASTRA, "high"))

    def test_a_job_routed_to_another_vendor_takes_the_model_and_effort_of_its_tier(self) -> None:
        for model, expected in (("haiku", (TERRA, "low")), ("sonnet", (ASTRA, "medium")), ("opus", (ASTRA, "high")),
                                ("fable", (ASTRA, "xhigh")), ("neon", (ASTRA, "high"))):
            self.assertEqual(agent_models.peer_route(agent_models.model_id(model), "low", "codex"), expected)
        self.assertEqual(agent_models.peer_route(ASTRA, "medium", "codex"), (ASTRA, "medium"))
        self.assertEqual(agent_models.peer_route("claude-opus-5-6", "medium", "gemini"), ("gemini-4-neon", "medium"))
        self.assertEqual(agent_models.peer(ASTRA, "claude"), "claude-opus-5-6")
        adaptive = agent_models.ceiling_policy(None)
        self.assertEqual(run_dispatch.resolve("claude-opus-5-6", "medium", "rule", "codex", adaptive),
                         (ASTRA, "high", "rule"))

    def test_a_ceiling_holds_the_effort_of_a_model_that_serves_several_tiers(self) -> None:
        for ceiling, expected in (("sonnet", (ASTRA, "medium")), ("opus", (ASTRA, "high")), ("fable", (ASTRA, "xhigh")),
                                  ("haiku", (TERRA, "low"))):
            policy = agent_models.ceiling_policy(ceiling)
            model = agent_models.cap(ASTRA, policy)[0]
            self.assertEqual((model, agent_models.cap_effort(model, "xhigh", policy)), expected)
        # A lower effort than the ceiling's stays, and so does every effort of the other vendors.
        self.assertEqual(agent_models.cap_effort(ASTRA, "medium", agent_models.ceiling_policy("opus")), "medium")
        self.assertEqual(agent_models.cap_effort("claude-sonnet-5-6", "xhigh", agent_models.ceiling_policy("sonnet")), "xhigh")

    def test_a_table_names_the_tier_by_the_effort_and_sol_is_unknown(self) -> None:
        self.assertEqual([agent_models.format_tier(ASTRA, effort) for effort in ("medium", "high", "xhigh")],
                         [f"T2 medium ({ASTRA})", f"T3 high ({ASTRA})", f"T4 xhigh ({ASTRA})"])
        self.assertEqual(agent_models.format_tier(TERRA, "low"), f"T1 low ({TERRA})")
        self.assertFalse(agent_models.known("gpt-6.2-sol"))

    def test_a_codex_chat_gets_a_recommendation_for_its_model(self) -> None:
        check = vendor_routing.check_main_model_for_skill
        self.assertEqual(check("develop-task", model=ASTRA, effort="medium")["fit"], "ok")
        high = check("develop-task", model=ASTRA, effort="xhigh")
        self.assertEqual((high["fit"], high["current_tier"], high["vendor"]), ("too_high", "T4", "codex"))
        self.assertIn(f"T2 ({ASTRA}, medium)", high["message"])
        self.assertEqual(check("develop-task", model="gpt-6.2-sol", effort="high")["fit"], "unknown")


class CodexJobTests(base.RunnerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.codex_bin = self.cli_dir / "codex"
        self.codex_bin.write_text(FAKE_CODEX.format(python=sys.executable), encoding="utf-8")
        self.codex_bin.chmod(0o755)
        self.log = self.root / "codex-calls.jsonl"
        (self.root / "codex-home").mkdir()
        env_patch = mock.patch.dict(os.environ, {
            "FAKE_CODEX_LOG": str(self.log), "AGENT_RUNNER_CODEX_BIN": str(self.codex_bin),
            "CODEX_HOME": str(self.root / "codex-home")})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        # The stand-in for Codex keeps its log in the machine's temporary folder, which a jailed job does not see.
        jail_patch = mock.patch.object(closed_folders, "available", return_value=False)
        jail_patch.start()
        self.addCleanup(jail_patch.stop)

    def run_codex(self, response: str | None = None, sandbox_mode: str = "read_only", tracker_access: str = "none",
                  reach: dict[str, object] | None = None, supervision: dict[str, object] | None = None, **job: object):
        path = self.write_task(self.task_value(
            **({"supervision": supervision} if supervision else {}),
            job={"id": "job-1", "prompt": "Do one focused thing.", **job},
            agent={"model": ASTRA, "reasoning_effort": "medium", "developer_instructions": "You \"review\"."},
            permissions={"sandbox_mode": sandbox_mode, "approval_policy": "never",
                         "network_access": sandbox_mode == "danger_full_access", "tracker_access": tracker_access, **(reach or {})},
        ))
        answer = codex_stream(json.dumps(base.worker_output())) if response is None else response
        with mock.patch.dict(os.environ, {"FAKE_CODEX_RESPONSE": answer}):
            invocation = runner.run_invocation(str(path))
        result = yaml.safe_load(invocation.path.read_text(encoding="utf-8"))
        return invocation, result, json.loads(self.log.read_text().splitlines()[-1]) if self.log.exists() else None

    def profile(self, call: dict) -> dict:
        given = settings(call["argv"])
        self.assertEqual((given["default_permissions"], given["features.network_proxy"]), (vendor_codex.PROFILE, True))
        return given[f"permissions.{vendor_codex.PROFILE}"]

    def test_a_reader_runs_read_only_and_returns_the_structured_output(self) -> None:
        invocation, result, call = self.run_codex()
        self.assertEqual((invocation.status, result["outcome"]), ("completed", base.worker_output()))
        argv, given = call["argv"], settings(call["argv"])
        self.assertEqual(argv[0], "exec")
        self.assertEqual(argv[-1], "-")
        self.assertEqual(argv[argv.index("--model") + 1], ASTRA)
        for flag in ("--json", "--ephemeral", "--ignore-user-config", "--ignore-rules"):
            self.assertIn(flag, argv)
        disabled = [name for flag, name in zip(argv, argv[1:]) if flag == "--disable"]
        self.assertEqual(disabled, list(vendor_codex.FEATURES_OFF))
        self.assertEqual((given["model_reasoning_effort"], given["approval_policy"], given["web_search"]),
                         ("medium", "never", "disabled"))
        self.assertEqual(given["model_auto_compact_token_limit"], 60)
        for part in ("You \"review\".", "Do not create subagents", "tracker is not connected"):
            self.assertIn(part, given["developer_instructions"])
        self.assertIn("Do one focused thing.", call["stdin"])
        profile = self.profile(call)
        self.assertEqual(profile["extends"], ":read-only")
        # The only folder a reader may write is a temporary one of its own.
        self.assertEqual([path for path, access in profile["filesystem"].items() if access == "write"],
                         [given["shell_environment_policy.set"]["TMPDIR"]])
        self.assertEqual((profile["network"]["mode"], profile["network"]["domains"],
                          profile["network"]["dangerously_allow_all_unix_sockets"]), ("limited", {}, False))
        self.assertEqual(result["runner"]["codex_bin"], str(self.codex_bin.resolve()))
        self.assertEqual(result["attempts"][0]["thread_id"], "thread-1")
        # Codex's input already includes what it read from the cache.
        self.assertEqual(result["usage"], {
            "input_tokens": 500, "cached_input_tokens": 100, "cache_write_input_tokens": 0,
            "output_tokens": 20, "reasoning_output_tokens": 5, "total_tokens": 520})

    def test_a_compacting_job_does_not_know_how_often_it_compacted(self) -> None:
        # No event of Codex names a compaction, so the count is not known rather than 0.
        _, result, _ = self.run_codex(supervision={
            "context": {"soft_limit_tokens": 60, "hard_limit_tokens": 70, "checkpoint_grace_seconds": 1},
            "max_attempts": 2, "compaction": {"window_tokens": 50, "finish_tokens": 50}})
        self.assertIsNone(result["compactions"])

    def test_a_writer_writes_its_worktree_but_not_the_run_and_no_socket_that_leads_out(self) -> None:
        socket = self.root / "runtime"
        socket.mkdir()
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(socket)}):
            _, _, call = self.run_codex(sandbox_mode="workspace_write")
        profile = self.profile(call)
        self.assertEqual(profile["extends"], ":workspace")
        self.assertEqual(profile["filesystem"][str(socket.resolve())], "deny")
        self.assertIn("read", profile["filesystem"].values())
        self.assertEqual((profile["network"]["allow_local_binding"], profile["network"]["domains"]), (True, {}))
        self.assertIn("no network but this machine's loopback", settings(call["argv"])["developer_instructions"])

    def test_a_reader_that_looks_things_up_reads_github_only(self) -> None:
        _, _, call = self.run_codex(tracker_access="read_only")
        network = self.profile(call)["network"]
        self.assertEqual((network["mode"], network["domains"]),
                         ("limited", {host: "allow" for host in vendor_codex.GITHUB_HOSTS}))

    def test_a_review_job_writes_only_in_its_copy_and_reads_github_and_the_preview(self) -> None:
        claims = self.root / "claims"
        claims.mkdir()
        for tracker in ("read_only", "none"):
            with self.subTest(tracker=tracker):
                invocation, _, call = self.run_codex(
                    sandbox_mode="review_copy", tracker_access=tracker, claims_dir=str(claims),
                    reach=review_access.permissions(["pr-7.example.com"]))
                self.assertEqual(invocation.status, "completed")
                given, profile = settings(call["argv"]), self.profile(call)
                # `:workspace` would open all of /tmp, where other copies and runs lie.
                self.assertEqual(profile["extends"], ":read-only")
                self.assertEqual({path for path, access in profile["filesystem"].items() if access == "write"},
                                 {str(self.workspace.resolve()), str(claims), given["shell_environment_policy.set"]["TMPDIR"]})
                self.assertEqual(profile["network"], {
                    "enabled": True, "mode": "limited",
                    "domains": {host: "allow" for host in (*vendor_codex.GITHUB_HOSTS, "pr-7.example.com")},
                    "allow_local_binding": True, "dangerously_allow_all_unix_sockets": True})
        works, refused = given["developer_instructions"].split("and work here: ")[1].split("These need GraphQL")
        for command in ("`gh api`", "`gh run view`", f"`{review_access.gh_read()}`"):
            self.assertIn(command, works)
        for command in ("`gh pr view`", "`gh issue view`", "`gh search`", "`gh-read review-threads`"):
            self.assertIn(command, refused)
            self.assertNotIn(command, works)
        self.assertIn("tracker is not connected", given["developer_instructions"])

    def job(self, mode: str, jailed: bool, private: Path, instructions: str = "",
            **workspace: object) -> tuple[list[str], Path, Path]:
        """The command of a job in a copy of its own, with its copy and its scratch folder."""
        copy, scratch = (Path(tempfile.mkdtemp(prefix=name, dir=self.root)) for name in ("copy-", "scratch-"))
        task = {"job": {}, "workspace": {"cwd": str(copy), **workspace}, "agent": {"model": ASTRA, "reasoning_effort": "medium"},
                "permissions": {"sandbox_mode": mode, **(review_access.permissions([]) if mode == "review_copy" else {})},
                "supervision": {"context": {"soft_limit_tokens": 60}}}
        (self.root / "run").mkdir(exist_ok=True)
        with mock.patch.object(closed_folders, "available", return_value=jailed):
            argv, _ = vendor_codex.job_launch(
                "codex", task, vendor_codex.job_configuration(task, self.root / "run/task.yaml", copy), schema={},
                instructions=instructions.format(scratch=scratch), worker_prompt="",
                scratch=None if mode == "read_only" else str(scratch),
                private=str(private), resume_session=None)
        return argv, copy, scratch

    @staticmethod
    def inside(argv: list[str], cwd: Path, script: str) -> str:
        """What a command of the job prints, run in the job's jail and Codex's own sandbox, with no model."""
        held = [part for flag, option in zip(argv, argv[1:])
                if flag == "-c" and option.startswith(("permissions.", "features.network")) for part in (flag, option)]
        environment = {**os.environ, **settings(argv)["shell_environment_policy.set"]}
        return subprocess.run([*argv[:argv.index("codex")], str(CODEX), "sandbox", "-P", vendor_codex.PROFILE, *held, "sh", "-c", script],
                              cwd=cwd, env=environment, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False,
                              timeout=60).stdout

    @unittest.skipUnless(sys.platform == "linux" and CODEX, "needs the Codex CLI")
    def test_codex_holds_a_job_to_its_copy(self) -> None:
        private, packet, other = (self.root / name for name in ("private", "packet", "other"))
        for folder in (private, packet, other):
            folder.mkdir()
            (folder / "file").write_text("SEEN", encoding="utf-8")
        for mode, jailed in (("review_copy", False), *((mode, True) for mode in ("review_copy", "workspace_write") if JAILED)):
            with self.subTest(mode=mode, jailed=jailed):
                argv, copy, scratch = self.job(mode, jailed, private, read_dirs=[str(packet)])
                seen = self.inside(argv, copy, f"touch probe {packet}/probe {other}/probe {Path.home()}/.codex-job-probe; "
                                               f"touch $TMPDIR/probe; cat {packet}/file; cat {other}/file")
                self.assertTrue((copy / "probe").exists())
                self.assertTrue((scratch / "probe").exists())
                for path in (packet / "probe", other / "probe", Path.home() / ".codex-job-probe"):
                    self.assertFalse(path.exists(), path)
                # With a temporary folder of its own a job does not see what other runs keep in the machine's.
                self.assertEqual(seen, "SEEN" if jailed else "SEENSEEN")

    @unittest.skipUnless(JAILED and JAVA, "needs the Codex CLI, bubblewrap and a JDK")
    def test_a_jvm_attaches_to_itself_and_a_test_listens_on_the_loopback(self) -> None:
        listen = "import socket; s = socket.create_server((\"127.0.0.1\", 0)); socket.create_connection(s.getsockname(), 5); print(\"listens\")"
        for mode in ("review_copy", "workspace_write"):
            with self.subTest(mode=mode):
                argv, copy, _ = self.job(mode, True, self.root)
                (copy / "Attach.java").write_text(ATTACH, encoding="utf-8")
                self.assertEqual(self.inside(argv, copy, f"javac Attach.java && java -cp . Attach && echo attached; "
                                                         f"python3 -c '{listen}'").split(), ["attached", "listens"])

    def test_a_job_that_writes_is_told_what_its_temporary_folder_allows(self) -> None:
        for mode, jailed, attaches in (("review_copy", True, True), ("workspace_write", True, True), ("review_copy", False, False),
                                       ("read_only", True, None)):
            with self.subTest(mode=mode, jailed=jailed):
                argv, _, scratch = self.job(mode, jailed, self.root, instructions="Keep {scratch}/progress.md")
                given = settings(argv)
                temporary, notes = given["shell_environment_policy.set"]["TMPDIR"], given["developer_instructions"]
                if attaches is not None:
                    self.assertEqual(temporary, str(closed_folders.temporary_roots()[0]) if jailed else str(scratch))
                    self.assertIn(f"Put temporary files in {temporary};", notes)
                    # A worker's note names its files where the job finds them.
                    self.assertIn(f"Keep {temporary}/progress.md", notes)
                self.assertEqual("may attach an agent to itself" in notes, attaches is True)
                self.assertEqual("own JVM, as inline Mockito does, cannot run" in notes, attaches is False)
                self.assertIn("text for agents, so write them in English", notes)

    def test_full_access_has_no_sandbox(self) -> None:
        _, _, call = self.run_codex(sandbox_mode="danger_full_access")
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", call["argv"])
        self.assertNotIn("default_permissions", settings(call["argv"]))

    def test_a_kept_session_is_resumed_under_the_same_limits_and_counts_only_its_new_tokens(self) -> None:
        _, _, first = self.run_codex(sandbox_mode="workspace_write", persist_session=True)
        self.assertNotIn("--ephemeral", first["argv"])
        _, result, call = self.run_codex(
            sandbox_mode="workspace_write", persist_session=True, resume_session="thread-1",
            prior_session_usage={"input_tokens": 300, "cached_input_tokens": 60, "output_tokens": 5})
        self.assertEqual(call["argv"][:2], ["exec", "resume"])
        self.assertEqual(call["argv"][-2:], ["thread-1", "-"])
        self.assertEqual(self.profile(call)["extends"], ":workspace")
        self.assertEqual((result["usage"]["input_tokens"], result["usage"]["cached_input_tokens"],
                          result["usage"]["output_tokens"]), (200, 40, 15))

    def test_an_optional_field_may_be_left_out_of_a_schema_that_requires_all(self) -> None:
        verdict = {"verdict": "confirmed", "evidence": "ran it", "on_base": False, "check": "a test"}
        answer = base.worker_output(result={**verdict, "regression_missed": vendor_codex.ABSENT})
        invocation, result, call = self.run_codex(codex_stream(json.dumps(answer)), output_schema=findings.VERDICT_SCHEMA)
        self.assertEqual((invocation.status, result["outcome"]["result"]), ("completed", verdict))

        def objects(schema: object):
            if isinstance(schema, dict):
                if "properties" in schema:
                    yield schema
                for value in schema.values():
                    yield from objects(value)
            elif isinstance(schema, list):
                for value in schema:
                    yield from objects(value)

        found = list(objects(call["schema"]))
        self.assertEqual(len(found), 3)
        for one in found:
            self.assertEqual(set(one["required"]), set(one["properties"]))
            self.assertIs(one["additionalProperties"], False)

    def test_claims_have_a_folder_of_their_own(self) -> None:
        folder = self.root / "claims"
        folder.mkdir()
        _, _, call = self.run_codex(claims_dir=str(folder))
        self.assertEqual(self.profile(call)["filesystem"][str(folder)], "write")
        self.assertIn(f"The claim files in {folder} are part of your answer", settings(call["argv"])["developer_instructions"])

    def test_cli_errors_and_bad_output_fail(self) -> None:
        for response, kind, message in (
            (codex_stream(end=failed("You've hit your usage limit.")), "worker_turn", "hit your usage limit"),
            (codex_stream('{"status": "completed"}'), "worker_turn", "invalid structured worker output"),
            (codex_stream("prose"), "worker_turn", "invalid structured worker output"),
            (codex_stream(), "worker_turn", "invalid structured worker output"),
            ('{"type": "error", "message": "not signed in"}\n', "worker_turn", "not signed in"),
            ("no login", "codex_cli", "did not finish its turn: no login"),
        ):
            with self.subTest(message=message):
                invocation, result, _ = self.run_codex(response)
                self.assertEqual((invocation.status, result["error"]["type"]), ("failed", kind))
                self.assertIn(message, result["error"]["message"])

    def test_missing_cli_fails(self) -> None:
        with mock.patch.dict(os.environ, {"AGENT_RUNNER_CODEX_BIN": "", "PATH": ""}):
            invocation, result, _ = self.run_codex()
        self.assertEqual((invocation.status, result["error"]["message"]), ("failed", vendor_codex.MISSING_BINARY))

    def test_the_stream_shows_commands_edits_and_outputs(self) -> None:
        events = [json.loads(line) for line in codex_stream("working", '{"a": 1}').splitlines()]
        self.assertEqual([action for event in events for action in vendor_codex.stream_actions(event)],
                         [("command", "/bin/bash -lc 'git status'", ""), ("edit", "/repo/a.py", "")])
        self.assertEqual(vendor_codex.stream_outputs(codex_stream("working", '{"a": 1}')), [{"a": 1}])
        self.assertEqual(vendor_codex.stream_step(events[0])[2:4], ("thread-1", False))
        self.assertTrue(vendor_codex.stream_step(events[-1])[3])

    def test_a_chat_starts_continues_and_refuses_an_access_codex_cannot_hold(self) -> None:
        prompt = self.root / "prompt.md"
        prompt.write_text("/review-task ABC-1")
        chat = {"workspace": str(self.workspace), "model": "opus", "effort": "low", "vendor": "codex",
                "prompt_file": str(prompt)}
        folder = str(self.root / "chat")
        with mock.patch.dict(os.environ, {"FAKE_CODEX_RESPONSE": codex_stream("Reading.", "The report.")}):
            code, output = run_chat.start(**chat, access="full", run_dir=folder)
            run_chat.resume(run_dir=folder, prompt_file=str(prompt))
        summary = yaml.safe_load(output)
        self.assertEqual((code, summary["model"], summary["effort"], summary["session"], summary["report"]),
                         (0, ASTRA, "high", "thread-1", "The report."))
        first, second = (json.loads(line) for line in self.log.read_text().splitlines())
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", first["argv"])
        self.assertEqual(first["stdin"], "/review-task ABC-1")
        self.assertEqual((second["argv"][:2], second["argv"][-2:]), (["exec", "resume"], ["thread-1", "-"]))
        with self.assertRaisesRegex(agent_models.RunnerError, "Codex cannot hold a chat to it"):
            run_chat.start(**chat, access="no_writes", run_dir=str(self.root / "other"))
        self.assertIn("usage limit", vendor_codex.parse_chat(codex_stream(end=failed("You've hit your usage limit.")))["error"])

    def test_the_transcript_gives_the_model_the_messages_and_the_tokens(self) -> None:
        folder = self.root / "codex-home" / "sessions" / "2026" / "12" / "23"
        folder.mkdir(parents=True)

        def said(role: str, text: str) -> dict[str, object]:
            return {"type": "response_item", "payload": {"type": "message", "id": text[:5], "role": role,
                                                         "content": [{"type": "input_text", "text": text}]}}

        def spent(tokens: int) -> dict[str, object]:
            return {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {
                "input_tokens": tokens, "cached_input_tokens": 40, "output_tokens": 7, "reasoning_output_tokens": 2}}}}

        rows = [said("user", "# AGENTS.md instructions\nrules"), said("developer", "hidden"), said("user", "Fix it"),
                {"type": "turn_context", "payload": {"model": TERRA, "effort": "low"}}, spent(50),
                {"type": "turn_context", "payload": {"model": ASTRA, "effort": "high"}}, spent(100)]
        (folder / "rollout-2026-12-23T00-00-00-thread-9.jsonl").write_text(
            "\n".join(["not json", *map(json.dumps, rows)]))
        self.assertEqual(vendor_codex.main_model("thread-9"),
                         {"vendor": "codex", "model": ASTRA, "raw_model": ASTRA, "effort": "high"})
        self.assertEqual(vendor_codex.human_messages("thread-9"), [("Fix i", "Fix it")])
        self.assertEqual(vendor_codex.main_usage("thread-9"), {
            "uncached": 60, "cached": 40, "write": 0, "output": 7, "reasoning": 2, "missing": 0, "requests": 2})
        self.assertIsNone(vendor_codex.transcript("thread-8"))


class CodexLimitsTests(base.RunnerTestCase):
    def test_the_windows_are_named_by_their_length(self) -> None:
        snapshot = {"primary": {"usedPercent": 68, "windowDurationMins": 300, "resetsAt": 1797992437},
                    "secondary": {"usedPercent": 90, "windowDurationMins": 10080, "resetsAt": None}}
        expected = [{"name": "five_hour", "left": 32.0, "resets": "2026-12-23T02:20:37Z"},
                    {"name": "seven_day", "left": 10.0, "resets": None}]
        for answer in ({"rateLimits": snapshot}, {"rateLimitsByLimitId": {"codex": snapshot, "other": {}}, "rateLimits": {}}):
            self.assertEqual(vendor_codex.parse_limits({"id": 2, "result": answer}), expected)
        with mock.patch.object(usage_limits, "cached_or_live_windows", return_value=expected):
            self.assertEqual(usage_limits.below_reserve("codex", ASTRA, 15)["window"], "seven_day")
            self.assertIsNone(usage_limits.below_reserve("codex", ASTRA, 10))

    def test_an_answer_without_limits_is_an_error(self) -> None:
        for message in ({}, {"error": {"message": "not signed in; body"}}, {"result": {"rateLimits": {}}}):
            with self.assertRaises(usage_limits.LimitsError):
                vendor_codex.parse_limits(message)

    def test_codex_is_asked_with_no_api_key_and_stopped_once_it_has_answered(self) -> None:
        fake = self.root / "codex"
        # Answers each request and then waits for more, as `codex app-server` does.
        fake.write_text(f"""#!{sys.executable}
import json, os, sys, time
assert sys.argv[1:] == ["app-server"] and "OPENAI_API_KEY" not in os.environ
assert json.loads(sys.stdin.readline())["method"] == "initialize"
print(json.dumps({{"method": "a/notification"}}))
print(json.dumps({{"id": 1, "result": {{}}}}), flush=True)
assert json.loads(sys.stdin.readline())["method"] == "account/rateLimits/read"
print(json.dumps({{"id": 2, "result": {{"rateLimits": {{"primary": {{"usedPercent": 12, "windowDurationMins": 300}}}}}}}}), flush=True)
time.sleep(60)
""")
        fake.chmod(0o755)
        started = time.monotonic()
        with mock.patch.dict(os.environ, {"AGENT_RUNNER_CODEX_BIN": str(fake), "OPENAI_API_KEY": "a key"}):
            self.assertEqual(usage_limits.read("codex"), [{"name": "five_hour", "left": 88.0, "resets": None}])
        self.assertLess(time.monotonic() - started, 30)


if __name__ == "__main__":
    unittest.main()
