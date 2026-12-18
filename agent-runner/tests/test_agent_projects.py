from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_projects
import agent_vendors


class AgentProjectsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve() / "agent-projects"
        self.use_chat("chat-one")

    def use_chat(self, chat_id: str, variable: str = "CLAUDE_CODE_SESSION_ID") -> None:
        environment = {key: value for key, value in os.environ.items()
                       if key not in agent_vendors.SESSION_VARS}
        # No Linear key here, so no command reaches for the network.
        environment.update({agent_projects.HOME_VARIABLE: str(self.home), variable: chat_id,
                            "AGENT_PROJECTS_LINEAR_KEY_FILE": str(self.home.parent / "no-linear-key"),
                            # No file with other words for the developer, so the texts are the English ones.
                            "AGENT_PROJECTS_MESSAGES": "",
                            # Never the settings of the Claude Code that runs these tests.
                            "CLAUDE_CONFIG_DIR": str(self.home.parent / "no-claude")})
        patcher = patch.dict(os.environ, environment, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_command(self, *argv: str, stdin: str = "") -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr), patch.object(sys, "stdin", io.StringIO(stdin)):
            code = agent_projects.main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue()

    def ok(self, *argv: str, stdin: str = "") -> dict:
        code, stdout, stderr = self.run_command(*argv, stdin=stdin)
        self.assertEqual(code, 0, stderr)
        return yaml.safe_load(stdout)

    def create_project(self, name: str = "billing") -> dict:
        self.ok("init")
        return self.ok("project", "create", name, "--repository", "/repo", "--tracker", "linear",
                       "--scope", "linear_project=Billing")

    def ticket_file(self, ticket: str = "UIB-123") -> Path:
        return self.home / "tickets" / f"{ticket}.md"

    def test_init_creates_the_folder_once(self) -> None:
        first = self.ok("init")
        self.assertEqual(first, {"home": str(self.home), "created": True, "projects": [],
                                 "linear": f"no key: {self.home.parent / 'no-linear-key'}", "watching": "not running",
                                 "messages": "ok", "compaction": "no Claude Code on this machine"})
        self.assertTrue((self.home / "tickets").is_dir())
        self.assertTrue((self.home / "triggers").is_dir())
        self.assertFalse(self.ok("init")["created"])

    def test_project_keeps_its_chats_in_a_sidebar_section_unless_told_not_to(self) -> None:
        self.assertTrue(self.create_project()["section"])
        self.assertEqual(self.ok("project", "section", "billing", "off"), {"project": "billing", "section": False})
        self.assertFalse(self.ok("project", "show", "billing")["section"])
        self.ok("project", "create", "quiet", "--repository", str(self.home.parent), "--no-section")
        self.assertFalse(self.ok("project", "show", "quiet")["section"])
        document = self.home / "project-quiet" / "project.yaml"
        document.write_text(document.read_text().replace("section: false\n", ""))
        self.assertTrue(self.ok("project", "show", "quiet")["section"])           # an older project: on

    def test_project_create_show_and_list(self) -> None:
        created = self.create_project()
        self.assertEqual(created["scope"], {"linear_project": "Billing"})
        self.assertEqual(created["folder"], str(self.home / "project-billing"))
        self.assertTrue((self.home / "project-billing" / "reports").is_dir())
        self.assertEqual(self.ok("project", "show", "billing")["tracker"], "linear")
        self.assertEqual(self.ok("project", "list"), {"projects": ["billing"]})

    def test_project_create_refuses_a_bad_name_a_duplicate_and_a_missing_folder(self) -> None:
        code, _, stderr = self.run_command("project", "create", "billing", "--repository", "/repo")
        self.assertEqual(code, 2)
        self.assertIn("agent-projects init", stderr)
        self.create_project()
        self.assertEqual(self.run_command("project", "create", "billing", "--repository", "/repo")[0], 2)
        self.assertEqual(self.run_command("project", "create", "../x", "--repository", "/repo")[0], 2)
        self.assertEqual(self.run_command("project", "create", "ok", "--repository", "/repo", "--scope", "x")[0], 2)

    def test_project_create_refuses_a_scope_the_watching_script_does_not_read(self) -> None:
        self.ok("init")
        for scope in ("team=UIB", "assignee=someone", "tickets=UIB-1"):
            code, _, stderr = self.run_command("project", "create", "ok", "--repository", "/repo", "--scope", scope)
            self.assertEqual(code, 2, scope)
            self.assertIn("linear_project=<name> or assignee=current_user", stderr)
        self.assertEqual(self.ok("project", "list"), {"projects": []})

    def test_project_with_named_tickets(self) -> None:
        self.ok("init")
        created = self.ok("project", "create", "few", "--repository", "/repo", "--ticket", "uib-1", "--ticket", "UIB-2")
        self.assertEqual(created["scope"], {"tickets": ["UIB-1", "UIB-2"]})

    def test_project_with_the_tickets_assigned_to_the_current_user(self) -> None:
        self.ok("init")
        created = self.ok("project", "create", "mine", "--repository", "/repo", "--tracker", "linear",
                          "--scope", "assignee=current_user")
        self.assertEqual(created["scope"], {"assignee": "current_user"})

    def test_ticket_wait_lasts_while_a_chat_holds_the_ticket(self) -> None:
        self.create_project()
        said: list[str] = []
        waiting = threading.Thread(target=lambda: said.append(agent_projects.ticket_wait("uib-1")))

        with patch.object(agent_projects, "WAIT_SECONDS", 0.01), patch.object(agent_projects, "GRACE_SECONDS", 0.01):
            waiting.start()
            time.sleep(0.2)
            self.assertTrue(waiting.is_alive())                      # the new chat has not recorded it yet
            self.ok("ticket", "take", "UIB-1", "--workflow", "review")
            time.sleep(0.2)
            self.assertTrue(waiting.is_alive())                      # the step goes on
            self.ok("ticket", "release", "UIB-1")
            waiting.join(timeout=30)
            with patch.object(agent_projects, "TAKE_SECONDS", 0):
                self.assertEqual(agent_projects.ticket_wait("UIB-2"), "UIB-2: no chat has recorded it within 0 minutes.")

        self.assertEqual(said, ["UIB-1: no chat holds it now. If no line about it has reached this chat, "
                                "`agent-projects ticket show UIB-1` shows its last report."])

    def test_project_chat_records_the_calling_chat(self) -> None:
        self.create_project()
        result = self.ok("project", "chat", "billing", "--title", "R project: Billing")
        self.assertEqual(result["chat"]["id"], "chat-one")
        self.assertEqual(result["chat"]["host"], "claude")
        self.assertEqual(self.ok("project", "show", "billing")["chat"]["title"], "R project: Billing")

    def test_project_chat_records_an_antigravity_chat_as_gemini(self) -> None:
        self.use_chat("agy-one", variable="ANTIGRAVITY_CONVERSATION_ID")
        self.create_project()
        result = self.ok("project", "chat", "billing", "--title", "R project: Billing")
        self.assertEqual((result["chat"]["id"], result["chat"]["host"]), ("agy-one", "gemini"))

    def test_record_commands_do_nothing_without_the_folder(self) -> None:
        for argv in (
            ("ticket", "take", "UIB-1", "--workflow", "review"),
            ("ticket", "release", "UIB-1"),
            ("ticket", "note", "UIB-1", "decided"),
        ):
            code, stdout, _ = self.run_command(*argv)
            self.assertEqual((code, stdout.strip()), (0, agent_projects.SKIPPED))
        self.assertFalse(self.home.exists())

    def test_take_and_release_by_one_chat(self) -> None:
        self.create_project()
        taken = self.ok("ticket", "take", "uib-123", "--workflow", "review", "--project", "billing",
                        "--title", "W review: UIB-123 Limits", "--cwd", "/work")
        self.assertEqual(taken["ticket"], "UIB-123")
        self.assertEqual(taken["also_taken_by"], [])
        status = self.ok("status", "--project", "billing")
        self.assertEqual(len(status["tickets"]), 1)
        holder = status["tickets"][0]["taken"][0]
        self.assertEqual((holder["title"], holder["workflow"], holder["host"]),
                         ("W review: UIB-123 Limits", "review", "claude"))
        self.assertIn('taken for review by "W review: UIB-123 Limits" (claude)', status["tickets"][0]["last_event"])

        released = self.ok("ticket", "release", "UIB-123", "--result", "ready after fixes, 2 findings",
                           "--pr", "https://example.test/pr/1")
        self.assertTrue(released["released"])
        after = self.ok("status")["tickets"][0]
        self.assertEqual(after["taken"], [])
        self.assertEqual(after["pr"], "https://example.test/pr/1")
        self.assertIn("released by", after["last_event"])
        self.assertIn("ready after fixes, 2 findings", after["last_event"])
        self.assertFalse(self.ok("ticket", "release", "UIB-123")["released"])

    def test_take_again_by_the_same_chat_keeps_one_record(self) -> None:
        self.create_project()
        self.ok("ticket", "take", "UIB-123", "--workflow", "review", "--project", "billing")
        self.ok("ticket", "take", "UIB-123", "--workflow", "review", "--title", "W review: UIB-123")
        text = self.ticket_file().read_text(encoding="utf-8")
        self.assertEqual(text.count("taken for review"), 1)
        status = self.ok("status")["tickets"][0]
        self.assertEqual(len(status["taken"]), 1)
        self.assertEqual(status["projects"], ["billing"])
        self.assertEqual(status["taken"][0]["title"], "W review: UIB-123")

    def test_second_chat_sees_the_first_holder(self) -> None:
        self.ok("init")
        self.ok("ticket", "take", "UIB-123", "--workflow", "develop", "--title", "W develop: UIB-123")
        self.use_chat("conversation-two", variable="ANTIGRAVITY_CONVERSATION_ID")
        second = self.ok("ticket", "take", "UIB-123", "--workflow", "review")
        self.assertEqual([(other["title"], other["host"], other["workflow"]) for other in second["also_taken_by"]],
                         [("W develop: UIB-123", "claude", "develop")])
        self.ok("ticket", "release", "UIB-123")
        remaining = self.ok("status")["tickets"][0]["taken"]
        self.assertEqual([entry["id"] for entry in remaining], ["chat-one"])
        self.assertTrue(self.ok("ticket", "release", "UIB-123", "--chat", "chat-one")["released"])

    def test_take_refuses_an_unknown_project_and_a_bad_ticket(self) -> None:
        self.ok("init")
        self.assertEqual(self.run_command("ticket", "take", "UIB-1", "--workflow", "review", "--project", "nope")[0], 2)
        self.assertEqual(self.run_command("ticket", "take", "../UIB-1", "--workflow", "review")[0], 2)
        self.assertEqual(list((self.home / "tickets").glob("*.md")), [])

    def test_note_and_show_keep_hand_written_history(self) -> None:
        self.ok("init")
        self.ok("ticket", "note", "UIB-123", "decided:", "keep", "the old endpoint")
        path = self.ticket_file()
        path.write_text(path.read_text(encoding="utf-8") + "\nA line the developer wrote by hand.\n", encoding="utf-8")
        self.ok("ticket", "note", "UIB-123", "second note")
        code, stdout, _ = self.run_command("ticket", "show", "UIB-123")
        self.assertEqual(code, 0)
        self.assertIn(f"file: {path}", stdout)
        self.assertIn("decided: keep the old endpoint", stdout)
        self.assertIn("A line the developer wrote by hand.", stdout)
        self.assertLess(stdout.index("developer wrote by hand"), stdout.index("second note"))
        self.assertEqual(self.ok("ticket", "show", "UIB-999")["history"], "none")

    def test_report_add_files_the_report_and_links_the_ticket(self) -> None:
        self.create_project()
        first = self.ok("report", "add", "--project", "billing", "--ticket", "uib-123", "--kind", "review",
                        stdin="### Verdict\nready")
        report = Path(first["report"])
        self.assertEqual(report.parent, self.home / "project-billing" / "reports")
        self.assertRegex(report.name, r"^\d{4}-\d{2}-\d{2}-UIB-123-review\.md$")
        self.assertEqual(report.read_text(encoding="utf-8"), "### Verdict\nready\n")
        source = self.home / "draft.md"
        source.write_text("second\n", encoding="utf-8")
        second = self.ok("report", "add", "--project", "billing", "--ticket", "UIB-123", "--kind", "review",
                         "--file", str(source))
        self.assertTrue(second["report"].endswith("-UIB-123-review-2.md"))
        status = self.ok("status", "--project", "billing")["tickets"][0]
        self.assertEqual(status["last_report"], second["report"])
        self.assertIn("review report:", status["last_event"])

    def test_report_copy_puts_the_report_where_the_application_can_open_it(self) -> None:
        self.create_project()
        report = self.ok("report", "add", "--project", "billing", "--ticket", "UIB-1", "--kind", "review",
                         stdin="the review")["report"]
        work = self.home.parent / "work"
        work.mkdir()
        subprocess.run(["git", "init", "-q", str(work)], check=True)

        for _ in range(2):
            copy = Path(self.ok("report", "copy", report, "--cwd", str(work))["copy"])

        self.assertEqual((copy.parent, copy.read_text()), (work.resolve() / ".agent-reports", "the review\n"))
        self.assertEqual((work / ".git" / "info" / "exclude").read_text().count(".agent-reports/\n"), 1)
        self.assertEqual(subprocess.run(["git", "-C", str(work), "status", "--short"], stdout=subprocess.PIPE).stdout, b"")
        plain = self.home.parent / "plain"
        plain.mkdir()
        self.assertTrue(Path(self.ok("report", "copy", report, "--cwd", str(plain))["copy"]).is_file())   # no repository
        self.assertEqual(self.run_command("report", "copy", str(work / ".git" / "config"), "--cwd", str(work))[0], 2)

    def test_report_add_refuses_an_empty_report_and_an_unknown_project(self) -> None:
        self.create_project()
        self.assertEqual(self.run_command("report", "add", "--project", "billing", "--ticket", "UIB-1",
                                          "--kind", "review", stdin="  \n")[0], 2)
        self.assertEqual(self.run_command("report", "add", "--project", "nope", "--ticket", "UIB-1",
                                          "--kind", "review", stdin="text")[0], 2)

    def test_status_filters_by_project(self) -> None:
        self.create_project()
        self.ok("ticket", "take", "UIB-1", "--workflow", "review", "--project", "billing")
        self.ok("ticket", "take", "UIB-2", "--workflow", "draft")
        self.assertEqual([item["ticket"] for item in self.ok("status", "--project", "billing")["tickets"]], ["UIB-1"])
        everything = self.ok("status")
        self.assertEqual([item["ticket"] for item in everything["tickets"]], ["UIB-1", "UIB-2"])
        self.assertEqual(everything["projects"], ["billing"])
        self.assertEqual(self.run_command("status", "--project", "nope")[0], 2)

    def test_a_broken_ticket_file_is_reported(self) -> None:
        self.ok("init")
        self.ticket_file().write_text("no front matter\n", encoding="utf-8")
        code, _, stderr = self.run_command("ticket", "note", "UIB-123", "text")
        self.assertEqual(code, 2)
        self.assertIn("front matter", stderr)

    def test_paired_reviews_see_partner_as_paired_and_cannot_peek_at_partner_report(self) -> None:
        base = self.home.parent
        self.ok("init")
        self.ok("project", "create", "uib", "--repository", str(base))
        dead_wt = base / ".claude" / "worktrees" / "dead-chat"
        dead_wt.mkdir(parents=True)
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "dead-1"}):
            self.ok("ticket", "take", "UIB-50", "--workflow", "review", "--cwd", str(dead_wt))
        dead_wt.rmdir()

        with patch.dict(os.environ, {
            "CLAUDE_CODE_SESSION_ID": "rev-1",
            agent_projects.PAIR_VARIABLE: "10",
            agent_projects.EVENT_VARIABLE: "10",
        }):
            self.ok("ticket", "take", "UIB-50", "--workflow", "review", "--cwd", str(base))
            report_file = base / "r1.md"
            report_file.write_text("### Verdict\nready: rev 1 secret\n", encoding="utf-8")
            filed = self.ok("report", "add", "--project", "uib", "--ticket", "UIB-50", "--kind", "review",
                            "--file", str(report_file))

        with patch.dict(os.environ, {
            "CLAUDE_CODE_SESSION_ID": "",
            "ANTIGRAVITY_CONVERSATION_ID": "rev-2",
            agent_projects.PAIR_VARIABLE: "10",
            agent_projects.EVENT_VARIABLE: "11",
        }):
            taken = self.ok("ticket", "take", "UIB-50", "--workflow", "review", "--cwd", str(base))
            self.assertEqual(taken["also_taken_by"], [])
            self.assertEqual(len(taken["paired_with"]), 1)
            self.assertEqual(taken["paired_with"][0]["id"], "rev-1")
            shown_to_peer = agent_projects.ticket_show("UIB-50")
            self.assertNotIn(filed["report"], shown_to_peer)
            self.assertEqual(self.run_command("report", "copy", filed["report"], "--cwd", str(base))[0], 2)

        with patch.dict(os.environ, {agent_projects.PAIR_VARIABLE: "", agent_projects.EVENT_VARIABLE: ""}):
            shown_to_project = agent_projects.ticket_show("UIB-50")
            self.assertIn(filed["report"], shown_to_project)
            self.assertIn("released by chat dead-1 (claude): worktree removed", shown_to_project)

    def test_validation_record_requires_clean_head_and_roundtrips(self) -> None:
        import subprocess
        base = self.home.parent
        self.ok("init")
        repo = base / "git-repo"
        repo.mkdir()
        git = ["git", "-C", str(repo), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        subprocess.run([*git, "init", "-q"], check=True)
        long_branch = "codex/uib-6890-enforce-usage-reserve-on-cross-reviews"
        subprocess.run([*git, "checkout", "-q", "-b", long_branch], check=True)
        (repo / "a.txt").write_text("ok\n", encoding="utf-8")
        subprocess.run([*git, "add", "a.txt"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "c1"], check=True)

        rec = self.ok("validation", "record", "--cwd", str(repo), "--ticket", "UIB-55",
                      "--command", "npm test -- foo.spec.ts")
        shown = self.ok("validation", "show", "--cwd", str(repo))
        self.assertTrue(shown["found"])
        self.assertEqual(shown["head_sha"], rec["head_sha"])
        self.assertEqual(shown["checks"][0]["command"], "npm test -- foo.spec.ts")

        shown_by_long_branch = self.ok("validation", "show", "--cwd", str(repo), "--sha", long_branch)
        self.assertTrue(shown_by_long_branch["found"])
        self.assertEqual(shown_by_long_branch["head_sha"], rec["head_sha"])

        (repo / "a.txt").write_text("dirty\n", encoding="utf-8")
        code, _, err = self.run_command("validation", "record", "--cwd", str(repo), "--command", "npm test")
        self.assertEqual(code, 2)
        self.assertIn("clean git working tree", err)

    def test_ticket_take_prunes_holders_inactive_over_24_hours(self) -> None:
        self.ok("init")
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "old-dead-review"}):
            self.ok("ticket", "take", "UIB-99", "--workflow", "review")
        tfile = self.ticket_file("UIB-99")
        meta, body = agent_projects._load_ticket(tfile, "UIB-99")
        meta["taken"][0]["since"] = "2020-01-01T00:00:00Z"
        agent_projects._save_ticket(tfile, meta, body)

        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "fresh-dev"}):
            taken = self.ok("ticket", "take", "UIB-99", "--workflow", "develop")
        self.assertEqual(taken["also_taken_by"], [])
        self.assertIn("stale holder (>24h inactive)", agent_projects.ticket_show("UIB-99"))

    def test_dead_scheme_lock_reconciles_on_take_and_parent_release_releases_child(self) -> None:
        import scheme
        self.ok("init")
        run_dir = self.home / "scheme-runs" / "2026-12-17-develop-task-uib-77-abc123"
        run_dir.mkdir(parents=True)
        (run_dir / "run.yaml").write_text(yaml.safe_dump({
            "kind": scheme.RUN_KIND, "skill": "develop-task", "size": "small", "target": "UIB-77",
            "workspace": str(self.home.parent), "vendor": "claude", "mode": "interactive",
            "status": "running", "pid": 999999999, "ticket": "UIB-77",
            "chat_id": f"scheme-{run_dir.name}", "parent_chat": "chat-one",
            "options": {}, "marks": [], "warnings": [], "develop": {},
        }), encoding="utf-8")
        self.ok("ticket", "take", "UIB-77", "--workflow", "develop", "--chat", f"scheme-{run_dir.name}")
        skills_dir = Path(__file__).resolve().parents[2] / "skills"
        with patch.dict(os.environ, {scheme.SKILLS_ENV: str(skills_dir)}):
            taken = self.ok("ticket", "take", "UIB-77", "--workflow", "review")
        self.assertEqual(taken["also_taken_by"], [])
        self.assertEqual(yaml.safe_load((run_dir / "run.yaml").read_text())["status"], "stopped")

        # Parent chat releasing a ticket also releases its own waiting child scheme lock.
        run_dir2 = self.home / "scheme-runs" / "2026-12-17-develop-task-uib-78-def456"
        run_dir2.mkdir(parents=True)
        (run_dir2 / "run.yaml").write_text(yaml.safe_dump({
            "kind": scheme.RUN_KIND, "skill": "develop-task", "size": "small", "target": "UIB-78",
            "workspace": str(self.home.parent), "vendor": "claude", "mode": "interactive",
            "status": "waiting", "ticket": "UIB-78",
            "chat_id": f"scheme-{run_dir2.name}", "parent_chat": "chat-one",
            "options": {}, "marks": [], "warnings": [], "develop": {},
        }), encoding="utf-8")
        self.ok("ticket", "take", "UIB-78", "--workflow", "develop", "--chat", f"scheme-{run_dir2.name}")
        released = self.ok("ticket", "release", "UIB-78", "--result", "aborted")
        self.assertTrue(released["released"])
        self.assertEqual(self.ok("status")["tickets"][-1]["taken"], [])


if __name__ == "__main__":
    unittest.main()
