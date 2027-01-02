"""A job of a review inside another run reads nothing of that run but its own folders, on every vendor."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_runner as runner
import closed_folders
import review_access
import run_dispatch
import scheme
import steps_common as common
import steps_review
import test_steps_review as base
import vendor_claude
import vendor_codex
import vendor_gemini

LINUX = sys.platform == "linux"
BWRAP, CODEX, CLAUDE = LINUX and shutil.which("bwrap"), LINUX and shutil.which("codex"), LINUX and shutil.which("claude")
MODELS = {"claude": "claude-opus-5-6", "gemini": "gemini-4-neon", "codex": "gpt-6.3-astra"}
MODES = ("review_copy", "read_only", "workspace_write")
# What lies in the parent run: the author's reports, and another review of the same change.
STEERING = ("fix.md", "not-fixed.yaml", "review/claims-review.yaml", "review/jobs/agent-job-1/review/results/r.yaml")
DISPATCH = common.dispatch
POPULATE = run_dispatch.populate_worktree_dependencies


def scripted_api(calls: list[tuple[str, dict[str, Any]]], results: list[str]) -> ThreadingHTTPServer:
    """A stand-in for the Messages API on this machine: it asks for the given tool calls one by one and keeps what
    the CLI answers, so that the CLI's own sandbox is tested and no model runs."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def _send(self, kind: str, data: bytes) -> None:
            self.send_response(200)
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_HEAD(self) -> None:
            self._send("text/plain", b"")

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            if "count_tokens" in self.path:
                return self._send("application/json", b'{"input_tokens": 10}')
            answers = [block for message in body["messages"] if isinstance(message["content"], list)
                       for block in message["content"] if block.get("type") == "tool_result"]
            if len(answers) > len(results):
                content = answers[-1]["content"]
                results.append(content if isinstance(content, str) else " ".join(part.get("text", "") for part in content))
            block, delta, stop = {"type": "text", "text": ""}, {"type": "text_delta", "text": "done"}, "end_turn"
            if body.get("tools") and len(answers) < len(calls):
                name, value = calls[len(answers)]
                block = {"type": "tool_use", "id": f"toolu_{len(answers)}", "name": name, "input": {}}
                delta, stop = {"type": "input_json_delta", "partial_json": json.dumps(value)}, "tool_use"
            message = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": [],
                       "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
            events = [{"type": "message_start", "message": message},
                      {"type": "content_block_start", "index": 0, "content_block": block},
                      {"type": "content_block_delta", "index": 0, "delta": delta}, {"type": "content_block_stop", "index": 0},
                      {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 1}},
                      {"type": "message_stop"}]
            self._send("text/event-stream", "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def curtain_of(command: list[str]) -> list[str]:
    return command[:command.index("--") + 1] if command[0] == "bwrap" else []


class ClosedFoldersTest(unittest.TestCase):
    def setUp(self) -> None:
        # Not in /tmp: Gemini's review job has a /tmp of its own, while the runs lie in the home folder.
        self.root = Path(tempfile.mkdtemp(prefix="closed-test-", dir="/var/tmp" if LINUX else None)).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)

    def run_file(self, *names: str) -> None:
        for name in names:
            (self.root / name).mkdir(parents=True, exist_ok=True)
            (self.root / name / "run.yaml").write_text("skill: review-task\n", encoding="utf-8")

    def test_the_outermost_run_or_pair_around_a_run_is_closed(self) -> None:
        self.run_file("alone", "develop", "develop/review-2", "pair/first", "pair/second", "develop/review/first",
                      "develop/review/second")
        for name, expected in (("alone", []), ("develop", []), ("develop/review-2", ["develop"]), ("pair/first", ["pair"]),
                               ("pair/second", ["pair"]), ("develop/review/second", ["develop"])):
            with self.subTest(run=name):
                self.assertEqual(closed_folders.around(self.root / name), [str(self.root / item) for item in expected])

    def test_a_copy_keeps_the_packages_it_links_to_and_nothing_else_of_that_worktree(self) -> None:
        packages = self.root / "develop/worktree/front/node_modules"
        packages.mkdir(parents=True)
        copy = self.root / "copy"
        (copy / "front").mkdir(parents=True)
        (copy / "front/node_modules").symlink_to(packages)
        (copy / "node_modules").symlink_to(self.root / "gone")
        task = {"workspace": {"cwd": str(copy), "closed_dirs": [str(self.root / "develop")]}, "job": {}}
        self.assertEqual(closed_folders.reopened(task), [str(packages)])

    def test_a_closed_folder_must_be_an_existing_absolute_directory(self) -> None:
        for key in ("closed_dirs", "open_dirs"):
            for value in ("text", ["relative"], [str(self.root / "missing")]):
                with self.subTest(key=key, value=value), self.assertRaisesRegex(runner.TaskValidationError, key):
                    runner.parse_task(yaml.safe_dump(self.task("codex", "read_only", self.root, **{key: value})).encode(),
                                      self.root / "task.yaml")

    @staticmethod
    def task(vendor: str, mode: str, cwd: Path, claims: Path | None = None, **workspace: Any) -> dict[str, Any]:
        return {
            "kind": "agent-task", "schema_version": 2,
            "job": {"id": "review", "prompt": "x", **({"claims_dir": str(claims)} if claims else {})},
            "workspace": {"cwd": str(cwd), **workspace},
            "agent": {"model": MODELS[vendor], "reasoning_effort": "high"},
            "permissions": {"sandbox_mode": mode, "approval_policy": "never", "network_access": False,
                            **(review_access.permissions([]) if mode == "review_copy" else {})},
            "supervision": {"context": {"soft_limit_tokens": 60, "hard_limit_tokens": 70, "checkpoint_grace_seconds": 5},
                            "max_attempts": 1},
        }

    def launch(self, vendor: Any, mode: str, closed: bool) -> tuple[list[str], dict[str, str], Path]:
        """The command a job of `review-3` gets, with the paths of what it must and must not read. A verifier, the
        one that writes in the workspace, gets only its inputs of its own run too."""
        place = Path(tempfile.mkdtemp(dir=self.root))
        parent, copy = place / "develop", place / "copy"
        own, claims = parent / "review-3", parent / "review-3/jobs/review.claims"
        jobs = own / "jobs/agent-job-2/review"
        for folder in (copy, claims, jobs, place / "scratch", place / "private"):
            folder.mkdir(parents=True)
        secret = {name: parent / name for name in STEERING}
        packet = own / "verifier-inputs/F1" if mode == "workspace_write" else own
        if mode == "workspace_write":
            secret["own-claims"] = own / "claims-review.yaml"
            claims = None
        for path in (*secret.values(), packet / "ticket.md"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("SEEN", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(copy)], check=True)
        value = self.task(vendor.NAME, mode, copy, claims, read_dirs=[str(packet)],
                          **({"closed_dirs": [str(parent)]} if closed else {}))
        task_file = jobs / "task.yaml"
        task_file.write_text(yaml.safe_dump(value), encoding="utf-8")
        task = runner.parse_task(task_file.read_bytes(), task_file)
        configuration = vendor.job_configuration(task, task_file, copy)
        command, _ = vendor.job_launch(
            vendor.NAME, task, configuration, schema={"type": "object"}, instructions="", worker_prompt="x",
            scratch=None if mode == "read_only" else str(place / "scratch"), private=str(place / "private"), resume_session=None)
        return command, {**{name: str(path) for name, path in secret.items()}, "own": str(packet / "ticket.md")}, copy

    def check(self, vendor: Any, read: Any) -> None:
        for mode in MODES:
            for closed in (False, True):
                with self.subTest(mode=mode, closed=closed):
                    command, paths, copy = self.launch(vendor, mode, closed)
                    seen = read(command, paths, copy)
                    # Without the closed folder everything is in reach: that was the hole.
                    self.assertEqual(seen, {"own"} if closed else set(paths))

    @unittest.skipUnless(BWRAP, "needs bubblewrap")
    def test_gemini_does_not_read_the_run_around_it(self) -> None:
        def read(command: list[str], paths: dict[str, str], copy: Path) -> set[str]:
            jail = curtain_of(command)
            return {name for name, path in paths.items()
                    if subprocess.run([*jail, "cat", path], cwd=copy, capture_output=True, text=True, check=False).stdout == "SEEN"}

        with mock.patch.object(vendor_gemini, "_mcp_deny", return_value=vendor_gemini.NO_MCP):
            self.check(vendor_gemini, read)

    @unittest.skipUnless(BWRAP and CODEX, "needs the Codex CLI and bubblewrap")
    def test_codex_does_not_read_the_run_around_it(self) -> None:
        def read(command: list[str], paths: dict[str, str], copy: Path) -> set[str]:
            held = [part for flag, option in zip(command, command[1:])
                    if flag == "-c" and option.startswith(("permissions.", "features.network")) for part in (flag, option)]
            script = "; ".join(f"[ \"$(cat '{path}' 2>/dev/null)\" = SEEN ] && echo '{name}'" for name, path in paths.items())
            done = subprocess.run([*curtain_of(command), str(CODEX), "sandbox", "-P", vendor_codex.PROFILE, *held, "sh", "-c", script], cwd=copy,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=60)
            return set(done.stdout.split())

        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
            self.check(vendor_codex, read)

    @unittest.skipUnless(BWRAP and CLAUDE, "needs Claude Code and bubblewrap")
    def test_claude_does_not_read_the_run_around_it(self) -> None:
        home = self.root / "claude-home"
        home.mkdir()

        def read(command: list[str], paths: dict[str, str], copy: Path) -> set[str]:
            script = "; ".join(f"grep -qs SEEN '{path}' && echo '{name}'" for name, path in paths.items())
            results: list[str] = []
            server = scripted_api([("Bash", {"command": f"{script}; echo end"}),
                                   *(("Read", {"file_path": path}) for path in paths.values())], results)
            env = {name: value for name, value in os.environ.items() if not name.startswith(("CLAUDE", "ANTHROPIC"))}
            env.update(CLAUDE_CONFIG_DIR=str(home), ANTHROPIC_API_KEY="none", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                       ANTHROPIC_BASE_URL=f"http://127.0.0.1:{server.server_port}")
            message = json.dumps({"type": "user", "message": {"role": "user", "content": "x"}}) + "\n"
            try:
                # The answer's schema is a tool of its own, and no scripted answer uses it.
                at = command.index("--json-schema")
                done = subprocess.run([str(CLAUDE), *command[1:at], *command[at + 2:]], cwd=copy, env=env, input=message,
                                      capture_output=True, text=True, check=False, timeout=120)
            finally:
                server.shutdown()
                server.server_close()
            self.assertEqual(len(results), 1 + len(paths), done.stdout[-2000:] + done.stderr[-2000:])
            # The file tools read only the job's own folder, closed or not.
            self.assertEqual([name for name, result in zip(paths, results[1:]) if "SEEN" in result], ["own"])
            self.assertIn("end", results[0])
            return set(results[0].split()) - {"end"}

        with mock.patch.object(vendor_claude, "_tracker_entry", return_value=None):
            self.check(vendor_claude, read)

    def test_the_answer_of_a_job_lies_in_the_run_it_belongs_to(self) -> None:
        jobs = self.root / "develop/review/jobs"
        jobs.mkdir(parents=True)
        prompt = self.root / "prompt.md"
        prompt.write_text("x", encoding="utf-8")
        seen: list[str] = []

        def run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            seen.extend(part for part in command if part.endswith("task.yaml"))
            raise RuntimeError("not run")

        closed = {"closed_dirs": [str(self.root / "develop")], "open_dirs": []}
        with mock.patch.object(run_dispatch.subprocess, "Popen", side_effect=run), \
                mock.patch.object(run_dispatch, "role_instructions", return_value="x"), self.assertRaisesRegex(RuntimeError, "not run"):
            run_dispatch.dispatch(role="reader", profile="fast", prompt_file=str(prompt), workspace=str(self.root),
                                  vendor="claude", closed=closed, job_root=str(jobs))
        self.assertTrue(seen and Path(seen[0]).is_relative_to(jobs), seen)
        self.assertEqual(yaml.safe_load(Path(seen[0]).read_text(encoding="utf-8"))["workspace"]["closed_dirs"], closed["closed_dirs"])


class ReviewJobsTest(base.ReviewRunCase):
    def drive_real_dispatch(self, folder: Path) -> dict[str, dict[str, Any]]:
        calls: dict[str, dict[str, Any]] = {}

        def dispatch(**kwargs: Any) -> tuple[int, str]:
            name = Path(kwargs["prompt_file"]).stem
            calls[name] = kwargs
            answer = (self.verdicts(name, "", {"output_schema": kwargs["output_schema"]}) if kwargs["role"] == "finding-verifier"
                      else self.answers[name])
            summary = {key: value for key, value in answer.items() if key != "code"}
            return 0, yaml.safe_dump(summary)

        with mock.patch.object(common, "dispatch", DISPATCH), mock.patch.object(run_dispatch, "dispatch", side_effect=dispatch):
            self.drive(folder)
        return calls

    def test_every_job_of_a_nested_review_is_kept_out_of_the_run_around_it(self) -> None:
        develop = self.temp / "runs/develop"
        (develop / "review-2").mkdir(parents=True)
        (develop / "run.yaml").write_text("skill: develop-task\n", encoding="utf-8")
        folder = self.create("develop/review")
        self.answers["verify-F2"] = self.answers["verify-F1"]
        calls = self.drive_real_dispatch(folder)
        self.assertEqual(sorted(calls), ["approach", "approach-compare", "review", "verify-1"])
        for name, call in calls.items():
            with self.subTest(job=name):
                self.assertEqual(call["closed"]["closed_dirs"], [str(develop.resolve())])
                self.assertEqual(call["job_root"], str(folder / steps_review.JOBS_DIR))
                workspace = {"cwd": call["workspace"], "read_dirs": call["read_dirs"] or [], **call["closed"]}
                kept = closed_folders.reopened({"workspace": workspace, "job": {"claims_dir": call["claims_dir"]}})
                self.assertTrue(all(Path(item).is_relative_to(folder.resolve()) for item in kept), kept)
                self.assertEqual(bool(kept), name != "approach")

    def test_the_reviewer_beside_the_tests_reads_only_its_copy_s_packages_of_the_develop_worktree(self) -> None:
        develop = (self.temp / "runs/develop").resolve()
        develop.mkdir(parents=True)
        (develop / "run.yaml").write_text("skill: develop-task\n", encoding="utf-8")
        repo = self.repo = self.repo.rename(develop / "worktree")
        # An npm workspace with a dependency at the root and one of its own, built files, and env files that git ignores.
        nested = "packages/lib/node_modules/dep/index.js"
        files = {".gitignore": "node_modules\nfront/dist\n.env.local\n", "packages/lib/index.js": "", "front/app.js": "",
                 ".env.local": "KEY=made-up\n", "packages/lib/.env.local": "KEY=made-up\n", "node_modules/dep/index.js": "",
                 nested: "", "front/dist/ui/index.js": "", "front/dist/types.js": "", "front/dist/test-out/index.js": ""}
        for name, text in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text, encoding="utf-8")
        for name, target in (("@w/lib", "../../packages/lib"), (".bin/lib", "../@w/lib/index.js")):
            (repo / "node_modules" / name).parent.mkdir(exist_ok=True)
            (repo / "node_modules" / name).symlink_to(target)
        base.git(repo, "add", ".")
        base.git(repo, "commit", "-qm", "workspaces")

        folder = self.create("develop/review", checks_results_file=str(develop / "verified-checks.yaml"))
        self.answers["verify-F2"] = self.answers["verify-F1"]
        call = self.drive_real_dispatch(folder)["review"]
        popen = subprocess.Popen

        def started_with(closed: dict[str, list[str]] | None) -> tuple[Path, set[str], dict[str, Path]]:
            """The reviewer's job as it starts: its copy, what of the worktree it reads, and where the links lead."""
            seen: list[tuple[Path, set[str], dict[str, Path]]] = []

            def start(command: list[str], *args: Any, **kwargs: Any) -> Any:
                if not str(command[-1]).endswith("task.yaml"):
                    return popen(command, *args, **kwargs)
                task = yaml.safe_load(Path(command[-1]).read_text(encoding="utf-8"))
                copy = Path(task["workspace"]["cwd"])
                kept = {item for item in closed_folders.reopened(task) if Path(item).is_relative_to(repo)}
                names = ("node_modules/@w/lib/index.js", "node_modules/.bin/lib", "node_modules/dep/index.js", nested)
                seen.append((copy, kept, {name: (copy / name).resolve() for name in names}))
                raise RuntimeError("not run")

            with mock.patch.object(run_dispatch, "populate_worktree_dependencies", POPULATE), \
                    mock.patch.object(run_dispatch.subprocess, "Popen", side_effect=start), \
                    self.assertRaisesRegex(RuntimeError, "not run"):
                run_dispatch.dispatch(**{**call, "closed": closed})
            return seen[0]

        copy, kept, leads = started_with(call["closed"])
        self.assertEqual(kept, {str(repo / name) for name in (
            "node_modules", "packages/lib/node_modules", "front/dist/ui", "front/dist/types.js")})
        self.assertEqual(leads, {"node_modules/@w/lib/index.js": copy / "packages/lib/index.js",
                                 "node_modules/.bin/lib": copy / "packages/lib/index.js",
                                 "node_modules/dep/index.js": repo / "node_modules/dep/index.js", nested: repo / nested})
        # A job that reads the worktree itself, as every job outside develop-task does, gets the folder whole: there
        # a package has what is built in it.
        for closed in (None, {**call["closed"], "open_dirs": [str(repo)]}):
            with self.subTest(closed=closed):
                self.assertEqual(started_with(closed)[2]["node_modules/@w/lib/index.js"], repo / "packages/lib/index.js")

    def test_the_two_runs_of_a_pair_are_closed_to_each_other(self) -> None:
        first, _second = self.create("pair/first"), self.create("pair/second")
        calls = self.drive_real_dispatch(first)
        self.assertEqual({tuple(call["closed"]["closed_dirs"]) for call in calls.values()}, {(str(first.resolve().parent),)})

    def test_a_review_of_its_own_has_nothing_to_close(self) -> None:
        calls = self.drive_real_dispatch(self.create())
        self.assertEqual({(call["closed"], call["job_root"]) for call in calls.values()}, {(None, None)})

    def test_codex_reviewer_and_verifier_can_open_ticket_text_inside_closed_folders(self) -> None:
        develop = self.temp / "runs/develop"
        (develop / "review-2").mkdir(parents=True)
        (develop / "run.yaml").write_text("skill: develop-task\n", encoding="utf-8")
        ticket_src = develop / "ticket-text.md"
        ticket_src.write_text("TICKET_SECRET_BODY\n", encoding="utf-8")
        folder = self.create("develop/review", vendor="codex", ticket="ABC-7", ticket_file=str(ticket_src))
        self.answers["verify-F2"] = self.answers["verify-F1"]
        calls = self.drive_real_dispatch(folder)
        targets = (("review", folder / steps_review.TICKET_TEXT_FILE),
                   ("verify-1", folder / steps_review.VERIFIER_INPUTS_DIR / "verify-1" / steps_review.TICKET_TEXT_FILE))
        for name, expected_file in targets:
            with self.subTest(job=name):
                self.assertTrue(expected_file.is_file())
                call = calls[name]
                workspace = {"cwd": call["workspace"], "read_dirs": call["read_dirs"] or [], **call["closed"]}
                kept = closed_folders.reopened({"workspace": workspace, "job": {"claims_dir": call["claims_dir"]}})
                self.assertTrue(any(expected_file.resolve().is_relative_to(Path(item).resolve()) for item in kept), kept)
        if not (BWRAP and CODEX):
            self.skipTest("needs the Codex CLI and bubblewrap")
        for name, expected_file in targets:
            with self.subTest(sandbox=name):
                call = calls[name]
                mode = "review_copy"
                copy = self.temp / f"codex-{name}"
                copy.mkdir()
                subprocess.run(["git", "init", "-q", str(copy)], check=True)
                task_dir = folder / "jobs" / f"check-{name}"
                for sub in (task_dir / "scratch", task_dir / "private"):
                    sub.mkdir(parents=True, exist_ok=True)
                task_file = task_dir / "task.yaml"
                task_doc = ClosedFoldersTest.task("codex", mode, copy, read_dirs=call["read_dirs"] or [],
                                                  closed_dirs=call["closed"]["closed_dirs"])
                task_file.write_text(yaml.safe_dump(task_doc), encoding="utf-8")
                task = runner.parse_task(task_file.read_bytes(), task_file)
                config = vendor_codex.job_configuration(task, task_file, copy)
                command, _ = vendor_codex.job_launch(
                    "codex", task, config, schema={"type": "object"}, instructions="", worker_prompt="x",
                    scratch=str(task_dir / "scratch"), private=str(task_dir / "private"), resume_session=None)
                held = [part for flag, option in zip(command, command[1:])
                        if flag == "-c" and option.startswith(("permissions.", "features.network")) for part in (flag, option)]
                script = f"cat '{expected_file}' 2>/dev/null; cat '{ticket_src}' 2>/dev/null || echo PARENT_HIDDEN"
                with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.temp)}):
                    done = subprocess.run([*curtain_of(command), str(CODEX), "sandbox", "-P", vendor_codex.PROFILE, *held,
                                           "sh", "-c", script], cwd=copy, stdin=subprocess.DEVNULL, capture_output=True,
                                          text=True, check=False, timeout=60)
                self.assertIn("TICKET_SECRET_BODY", done.stdout)
                self.assertIn("PARENT_HIDDEN", done.stdout)


if __name__ == "__main__":
    unittest.main()
