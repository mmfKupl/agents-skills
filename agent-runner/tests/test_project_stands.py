from __future__ import annotations

import os
import subprocess
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent_projects  # noqa: E402
import project_stands  # noqa: E402
import steps_common  # noqa: E402
from agent_projects import ProjectsError  # noqa: E402
import temp_folder

# Stands in for the repository's script: it says which project it would start and
# writes down every call, with the heap it was given.
FAKE_SCRIPT = """#!/bin/sh
echo "$* heap=$UI_BAKERY_DEV_NODE_HEAP_MB" >> "$(dirname "$0")/calls.log"
case "$1" in
  project) echo "Compose project: uibakery-$(basename "$(git rev-parse --show-toplevel)")" ;;
  url) echo "http://127.0.0.1:4321" ;;
esac
"""


class StandTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = temp_folder.make(self, "stands-test-")
        self.home = self.folder / "agent-projects"
        self.home.mkdir()
        patches = [
            patch.dict(os.environ, {agent_projects.HOME_VARIABLE: str(self.home)}),
            patch.object(project_stands, "_docker", side_effect=self.docker),
            patch.object(project_stands, "_docker_lines", return_value=[]),
            patch.object(project_stands, "_running", return_value={}),
            patch.object(project_stands, "POLL_SECONDS", 0.01),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.free = 20.0
        memory = patch.object(project_stands, "_available_gb", side_effect=lambda: self.free)
        memory.start()
        self.addCleanup(memory.stop)
        self.docker_calls: list[tuple[str, ...]] = []

    def docker(self, *words: str) -> list[str]:
        self.docker_calls.append(words)
        return ["c1"] if words[:2] in (("ps", "-aq"), ("ps", "-q")) else []

    def worktree(self, name: str) -> Path:
        root = self.folder / name
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        script = root / project_stands.SCRIPT
        script.parent.mkdir(parents=True)
        script.write_text(FAKE_SCRIPT)
        script.chmod(0o755)
        return root

    def calls(self, root: Path) -> list[str]:
        return (root / project_stands.SCRIPT).parent.joinpath("calls.log").read_text().splitlines()

    def stands(self) -> list[dict]:
        return project_stands._load(self.home / project_stands.STANDS_FILE)

    def test_stand_starts_with_a_small_heap_and_is_recorded_with_who_and_why(self) -> None:
        root = self.worktree("one")
        answer = project_stands.stand_take(["bakery", "back"], "UIB-1: video of the editor", 20, "UIB-1", 0, str(root))

        self.assertEqual((answer["stand"], answer["url"]), ("uibakery-one", "http://127.0.0.1:4321"))
        self.assertIn(f"up back bakery heap={project_stands.HEAP_MB}", self.calls(root))
        [stand] = self.stands()
        self.assertEqual((stand["why"], stand["ticket"], stand["services"], stand["state"]),
                         ("UIB-1: video of the editor", "UIB-1", ["back", "bakery"], "running"))

    def test_stand_waits_while_memory_is_short_and_says_who_holds_it(self) -> None:
        first, second = self.worktree("one"), self.worktree("two")
        project_stands.stand_take(["bakery", "workbench", "back"], "UIB-1: video", 30, None, 0, str(first))
        self.free = 9.0    # enough for the stand alone, but the first is still growing and will take its share

        with self.assertRaises(ProjectsError) as raised:
            project_stands.stand_take(["bakery"], "UIB-2: screenshot", 30, None, 0, str(second))

        self.assertIn("uibakery-one: UIB-1: video, back, bakery, workbench, running", str(raised.exception))
        self.assertNotIn("up bakery", "\n".join(self.calls(second)))
        # Once the first has grown, only what the kernel says is free counts.
        stand = self.stands()[0]
        stand["started"] = project_stands._stamp(project_stands._now() - timedelta(minutes=30))
        project_stands._save(self.home / project_stands.STANDS_FILE, [stand])
        project_stands.stand_take(["bakery"], "UIB-2: screenshot", 30, None, 0, str(second))
        self.assertEqual([item["name"] for item in self.stands()], ["uibakery-one", "uibakery-two"])

    def test_a_stand_alone_waits_for_most_of_the_memory_not_for_all_it_takes(self) -> None:
        root = self.worktree("one")
        services = ["bakery", "workbench", "back", "datasource"]     # 11.5 GB by the estimate
        with patch.object(project_stands, "_total_gb", return_value=15.6):
            self.free = 6.0    # a Maven run of another chat holds the rest
            with self.assertRaises(ProjectsError):
                project_stands.stand_take(services, "UIB-1: e2e", 30, None, 0, str(root))
            self.free = 10.0   # more than 60% of 15.6 GB, less than 13.5 GB
            project_stands.stand_take(services, "UIB-1: e2e", 30, None, 0, str(root))
        self.assertIn(f"up back bakery datasource workbench heap={project_stands.HEAP_MB}", self.calls(root))

    def test_checks_in_parts_add_only_what_they_need_and_drop_the_rest(self) -> None:
        first, second = self.worktree("one"), self.worktree("two")
        project_stands.stand_take(["back"], "UIB-1: API", 30, None, 0, str(first))
        project_stands.stand_take(["back", "datasource"], "UIB-2: API", 30, None, 0, str(second))
        self.free = 4.0
        # Adding bakery to a stand that runs needs room for bakery alone, and there is none.
        with self.assertRaises(ProjectsError) as raised:
            project_stands.stand_take(["back", "bakery", "workbench"], "UIB-2: UI", 30, None, 0, str(second))
        self.assertIn("starts once 11.0 GB is free", str(raised.exception))     # 9 GB and 2 left over
        self.assertIn("or run the checks in parts: start the services one check needs now (bakery 4.5 GB, "
                      "workbench 4.5 GB)", str(raised.exception))
        self.free = 9.0        # 2 GB of it the first stand, still growing, will take
        project_stands.stand_take(["bakery"], "UIB-2: UI", 30, None, 0, str(second))
        self.assertEqual(self.stands()[1]["services"], ["back", "bakery", "datasource"])
        project_stands.stand_drop(["bakery"], str(second))
        self.assertEqual(self.stands()[1]["services"], ["back", "datasource"])
        self.assertIn(("stop", "c1"), self.docker_calls)

    def builds_once(self, root: Path) -> Path:
        compose = root / project_stands.SCRIPT.parent.parent / "assets/compose.yaml"
        compose.parent.mkdir(parents=True)
        compose.write_text(f"${{{project_stands.WATCH_VARIABLE}:-}}\n")
        return root

    def test_a_stand_that_builds_its_frontends_once_holds_a_build_only_while_it_starts(self) -> None:
        first, second, old = self.builds_once(self.worktree("one")), self.builds_once(self.worktree("two")), self.worktree("old")
        services = ["bakery", "workbench", "back"]
        project_stands.stand_take(services, "UIB-1: UI", 30, None, 0, str(first))
        self.assertIn(f"up back bakery workbench heap={project_stands.BUILD_HEAP_MB}", self.calls(first))
        self.free = 10.5     # 2.2 GB the first will still take; the second needs 2.2 and 6 for its build
        project_stands.stand_take(services, "UIB-2: UI", 30, None, 0, str(second))

        starting = {**self.stands()[0], "starting": True}
        project_stands._save(self.home / project_stands.STANDS_FILE, [starting])
        with self.assertRaises(ProjectsError):     # the first builds now
            project_stands.stand_take(services, "UIB-2: UI", 30, None, 0, str(second))
        project_stands._save(self.home / project_stands.STANDS_FILE, [{k: v for k, v in starting.items() if k != "starting"}])
        with self.assertRaises(ProjectsError) as raised:     # an older branch still runs `ng serve`
            project_stands.stand_take(services, "UIB-3: UI", 30, None, 0, str(old))
        self.assertIn("starts once 13.0 GB is free", str(raised.exception))
        with patch.dict(os.environ, {project_stands.WATCH_VARIABLE: "1"}):
            self.assertFalse(project_stands._builds_once(second))

    def test_what_a_growing_stand_already_took_is_not_counted_twice(self) -> None:
        first, second = self.worktree("one"), self.worktree("two")
        project_stands.stand_take(["bakery", "back"], "UIB-1: UI", 30, None, 0, str(first))     # 6.5 GB by the estimate
        self.free = 5.0
        lines = {"ps": ["one-bakery\tuibakery-one\tbakery"], "stats": ["one-bakery\t6GiB / 15.24GiB"]}
        with self.assertRaises(ProjectsError):
            project_stands.stand_take(["back"], "UIB-2: API", 30, None, 0, str(second))
        with patch.object(project_stands, "_docker_lines", side_effect=lambda *words: lines[words[0]]):
            project_stands.stand_take(["back"], "UIB-2: API", 30, None, 0, str(second))
        self.assertEqual(len(self.stands()), 2)

    def test_the_first_in_line_starts_first_and_a_late_small_stand_waits_behind_it(self) -> None:
        holder, large, small = self.worktree("one"), self.worktree("two"), self.worktree("three")
        project_stands.stand_take(["back"], "UIB-1: API", 30, None, 0, str(holder))
        stand = self.stands()[0]
        stand["started"] = project_stands._stamp(project_stands._now() - timedelta(minutes=30))
        project_stands._save(self.home / project_stands.STANDS_FILE, [stand])
        self.free = 6.0
        with self.assertRaises(ProjectsError):     # 9.5 GB with what is left over
            project_stands.stand_take(["bakery", "workbench"], "UIB-2: UI", 30, None, 0, str(large))
        # Enough for a small stand, but the large one asked first.
        with self.assertRaises(ProjectsError) as raised:
            project_stands.stand_take(["datasource"], "UIB-3: API", 30, None, 0, str(small))
        self.assertIn("place in line: 2; first come the stands of uibakery-two (UIB-2: UI, 11.5 GB)", str(raised.exception))
        self.assertIn("run the same command again within 5 minutes to keep the place in line", str(raised.exception))
        self.assertEqual([item["name"] for item in project_stands.stand_list()["queue"]], ["uibakery-two", "uibakery-three"])

        self.free = 20.0
        project_stands.stand_take(["bakery", "workbench"], "UIB-2: UI", 30, None, 0, str(large))
        project_stands.stand_take(["datasource"], "UIB-3: API", 30, None, 0, str(small))
        self.assertEqual([item["name"] for item in self.stands()], ["uibakery-one", "uibakery-two", "uibakery-three"])
        self.assertEqual(project_stands.stand_list()["queue"], [])

    def test_a_place_in_line_lapses_once_its_chat_stops_asking(self) -> None:
        large, small = self.worktree("one"), self.worktree("two")
        project_stands.stand_take(["back"], "UIB-0: API", 30, None, 0, str(self.worktree("zero")))
        self.free = 4.0
        with self.assertRaises(ProjectsError):
            project_stands.stand_take(["bakery", "workbench"], "UIB-1: UI", 30, None, 0, str(large))
        path = self.home / project_stands.QUEUE_FILE
        [entry] = project_stands._load_queue(path, project_stands._now())
        entry["seen"] = project_stands._stamp(project_stands._now() - project_stands.QUEUE_KEPT - timedelta(minutes=1))
        project_stands._save_queue(path, [entry])
        self.free = 5.0    # 3 GB once the first stand, still growing, takes its share
        project_stands.stand_take(["datasource"], "UIB-2: API", 30, None, 0, str(small))
        self.assertIn("uibakery-two", [item["name"] for item in self.stands()])

    def test_done_leaves_the_line(self) -> None:
        root = self.worktree("one")
        project_stands.stand_take(["back"], "UIB-0: API", 30, None, 0, str(self.worktree("zero")))
        self.free = 4.0
        with self.assertRaises(ProjectsError):
            project_stands.stand_take(["bakery", "workbench"], "UIB-1: UI", 30, None, 0, str(root))
        project_stands.stand_done(False, str(root))
        self.assertEqual(project_stands.stand_list()["queue"], [])

    def test_measured_sizes_replace_the_estimate(self) -> None:
        root = self.worktree("one")
        project_stands.stand_take(["bakery", "back"], "UIB-1: video", 30, None, 0, str(root))
        lines = {"ps": ["uibakery-one-bakery-1\tuibakery-one\tbakery", "uibakery-one-back-1\tuibakery-one\tback"],
                 "stats": ["uibakery-one-bakery-1\t2.5GiB / 15.24GiB", "uibakery-one-back-1\t900MiB / 15.24GiB"]}
        later = project_stands._now() + project_stands.GROWING + timedelta(minutes=1)
        with patch.object(project_stands, "_docker_lines", side_effect=lambda *words: lines[words[0]]), \
                patch.object(project_stands, "_running", return_value={"uibakery-one": str(root)}):
            project_stands.sweep(later)
        self.assertEqual(project_stands._service_gb("bakery"), 2.8)          # 2.5 and a tenth
        self.assertEqual(project_stands._service_gb("back"), 1.0)
        self.assertEqual(project_stands._service_gb("workbench"), project_stands.SERVICE_GB["workbench"])
        self.assertEqual(project_stands.stand_list()["service_gb"]["bakery"], 2.8)

    def test_done_removes_the_stand_and_keep_only_stops_it(self) -> None:
        root = self.worktree("one")
        project_stands.stand_take(["back"], "UIB-1: API check", 30, None, 0, str(root))

        self.assertEqual(project_stands.stand_done(True, str(root))["state"], "stopped, its databases kept")
        self.assertEqual(self.stands()[0]["state"], "stopped")
        self.assertIn(("stop", "c1"), self.docker_calls)
        self.assertEqual(project_stands.stand_done(False, str(root))["state"], "removed")
        self.assertEqual(self.stands(), [])
        self.assertIn(("rm", "-f", "c1"), self.docker_calls)
        self.assertTrue(any(line.startswith("cleanup") for line in self.calls(root)))

    def test_sweep_stops_a_stand_whose_chat_ended_and_removes_one_whose_worktree_is_gone(self) -> None:
        left, gone = self.worktree("left"), self.worktree("gone")
        for root in (left, gone):
            project_stands.stand_take(["back"], "check", 30, None, 0, str(root))
        stands = self.stands()
        stands[0].update(pid=999999999, pid_start="1")    # a process that does not exist
        project_stands._save(self.home / project_stands.STANDS_FILE, stands)
        subprocess.run(["rm", "-rf", str(gone)], check=True)

        done = project_stands.sweep()

        self.assertEqual(done, ["stopped the stand uibakery-left: the chat that took it has ended",
                                "removed the stand uibakery-gone: its worktree is gone"])
        self.assertEqual([(item["name"], item["state"]) for item in self.stands()], [("uibakery-left", "stopped")])
        later = project_stands._now() + project_stands.STOPPED_KEPT + timedelta(minutes=1)
        self.assertEqual(project_stands.sweep(later), ["removed the stand uibakery-left: stopped for a day"])

    def test_a_stand_that_failed_to_start_holds_no_memory_on_record(self) -> None:
        broken, other = self.worktree("broken"), self.worktree("other")
        script = broken / project_stands.SCRIPT
        script.write_text(FAKE_SCRIPT + '[ "$1" = up ] && exit 1\nexit 0\n')

        for _ in range(2):    # a chat's loop that takes the stand again after each failure
            with self.assertRaises(ProjectsError) as raised:
                project_stands.stand_take(["bakery", "automation"], "UIB-1: e2e", 60, None, 0, str(broken))
        self.assertIn("not a wait for memory", str(raised.exception))
        self.assertEqual([(item["name"], item["state"]) for item in self.stands()], [("uibakery-broken", "stopped")])
        self.assertIn(("stop", "c1"), self.docker_calls)

        # Another chat's large stand counts as alone on the machine and starts.
        self.free = 12.0
        with patch.object(project_stands, "_total_gb", return_value=16.0):
            project_stands.stand_take(["bakery", "workbench", "back", "automation"], "UIB-2: e2e", 60, None, 0, str(other))
        self.assertIn("uibakery-other", [item["name"] for item in self.stands() if item["state"] == "running"])

    def test_a_stand_is_not_started_again_after_two_failed_starts_unless_asked(self) -> None:
        broken = self.worktree("broken")
        script = broken / project_stands.SCRIPT
        script.write_text(FAKE_SCRIPT + '[ "$1" = up ] && exit 1\nexit 0\n')
        exited = ["uibakery-broken-back-1 Exited (143) 5 seconds ago", "uibakery-broken-bakery-1 Exited (1) 9 seconds ago",
                  "uibakery-broken-db-1 Up 2 minutes (healthy)"]

        with patch.object(project_stands, "_docker_lines", return_value=exited):
            for _ in range(project_stands.FAILED_STARTS):
                with self.assertRaises(ProjectsError) as raised:
                    project_stands.stand_take(["bakery", "back"], "UIB-1: e2e", 60, None, 0, str(broken))
            # The message names the container that was stopped from outside, and what does that here.
            self.assertIn("uibakery-broken-back-1 ended with 143 or 137", str(raised.exception))
            self.assertIn("earlyoom", str(raised.exception))
            self.assertNotIn("bakery-1 ended", str(raised.exception))
            starts = sum(call.startswith("up ") for call in self.calls(broken))

            # A loop's next turn starts nothing and says why.
            with self.assertRaises(ProjectsError) as raised:
                project_stands.stand_take(["bakery", "back"], "UIB-1: e2e", 60, None, 0, str(broken))
            self.assertIn("failed to start 2 times in a row", str(raised.exception))
            self.assertIn("uibakery-broken-back-1 ended with 143", str(raised.exception))
            self.assertEqual(sum(call.startswith("up ") for call in self.calls(broken)), starts)

            # The chat fixed the cause and asks for one more start, which works and clears the count.
            script.write_text(FAKE_SCRIPT)
            project_stands.stand_take(["bakery", "back"], "UIB-1: e2e", 60, None, 0, str(broken), again=True)
        [stand] = self.stands()
        self.assertEqual((stand["state"], stand.get("failed_starts")), ("running", None))

    def test_a_stand_larger_than_the_machine_starts_one_large_service_at_a_time(self) -> None:
        large, small = self.worktree("large"), self.worktree("small")
        with patch.object(project_stands, "_total_gb", return_value=16.0):
            project_stands.stand_take(["bakery", "workbench", "back", "datasource", "automation"], "UIB-1: e2e", 60, None, 0,
                                      str(large))
            project_stands.stand_done(False, str(large))
            project_stands.stand_take(["bakery", "back", "datasource"], "UIB-2: e2e", 60, None, 0, str(small))
        heap = f" heap={project_stands.HEAP_MB}"
        # The small services with the largest one, then one more large service at each step.
        self.assertEqual([call for call in self.calls(large) if call.startswith("up ")], [
            "up automation back datasource" + heap, "up automation back bakery datasource" + heap,
            "up automation back bakery datasource workbench" + heap])
        self.assertEqual([call for call in self.calls(small) if call.startswith("up ")], ["up back bakery datasource" + heap])

    def test_a_running_stand_adds_a_service_past_a_chat_that_waits_for_its_memory(self) -> None:
        mine, other = self.worktree("mine"), self.worktree("other")
        with patch.object(project_stands, "_total_gb", return_value=16.0):
            project_stands.stand_take(["automation", "back"], "UIB-1: e2e, first part", 60, None, 0, str(mine))
            self.free = 6.0
            # Another chat's stand does not fit while this one is up, so it waits in line.
            with self.assertRaises(ProjectsError):
                project_stands.stand_take(["bakery", "workbench", "back"], "UIB-2: e2e", 60, None, 0, str(other))
            # This stand's next part fits in what is free, and starts though the other chat is first in line.
            answer = project_stands.stand_take(["chat"], "UIB-1: e2e, second part", 60, None, 0, str(mine))
        self.assertEqual(answer["services"], ["automation", "back", "chat"])
        self.assertEqual([entry["name"] for entry in project_stands._load_queue(
            self.home / project_stands.QUEUE_FILE, project_stands._now())], ["uibakery-other"])

    def test_sweep_marks_a_grown_stand_with_no_containers_stopped(self) -> None:
        young, old = self.worktree("young"), self.worktree("old")
        for root in (young, old):
            project_stands.stand_take(["back"], "check", 30, None, 0, str(root))
        stands = self.stands()
        stands[1]["started"] = project_stands._stamp(project_stands._now() - timedelta(minutes=30))
        project_stands._save(self.home / project_stands.STANDS_FILE, stands)

        self.assertEqual(project_stands.sweep(), ["marked the stand uibakery-old stopped: it has no running containers"])
        self.assertEqual([(item["name"], item["state"]) for item in self.stands()],
                         [("uibakery-young", "running"), ("uibakery-old", "stopped")])
        with patch.object(project_stands, "_running", return_value={"uibakery-old": str(old)}):
            stands[1]["state"] = "running"
            project_stands._save(self.home / project_stands.STANDS_FILE, stands)
            self.assertEqual(project_stands.sweep(), [])

    def wait_in_line(self, root: Path) -> None:
        self.free = 0.0
        with self.assertRaises(ProjectsError):
            project_stands.stand_take(["bakery"], "UIB-2: waits", 30, None, 0, str(root))
        self.free = 20.0

    def test_a_stand_is_extended_a_fixed_number_of_times_while_others_wait(self) -> None:
        holder, other = self.worktree("holder"), self.worktree("other")
        project_stands.stand_take(["back"], "UIB-1: e2e", 30, None, 0, str(holder))
        for _ in range(project_stands.EXTENDS + 3):    # nobody waits: no limit
            project_stands.stand_extend(30, str(holder))
        self.wait_in_line(other)

        for _ in range(project_stands.EXTENDS):
            project_stands.stand_extend(30, str(holder))
        until = self.stands()[0]["until"]
        with self.assertRaises(ProjectsError) as raised:
            project_stands.stand_extend(90, str(holder))
        self.assertIn("from the end of the line", str(raised.exception))
        # Taking the running stand again does not move its end either.
        answer = project_stands.stand_take(["back"], "UIB-1: e2e", 90, None, 0, str(holder))
        self.assertIn("not_extended", answer)
        self.assertEqual(self.stands()[0]["until"], until)

    def test_sweep_stops_an_overdue_stand_only_when_another_chat_waits(self) -> None:
        holder, other = self.worktree("holder"), self.worktree("other")
        project_stands.stand_take(["back"], "UIB-1: e2e", 30, None, 0, str(holder))
        late = project_stands._now() + timedelta(minutes=30) + project_stands.OVERDUE_GRACE + timedelta(minutes=1)
        with patch.object(project_stands, "_running", return_value={"uibakery-holder": str(holder)}):
            self.assertEqual(project_stands.sweep(late), [])
            with patch.object(project_stands, "_now", return_value=late):
                self.wait_in_line(other)
            [done] = project_stands.sweep(late)
        self.assertIn("stopped the stand uibakery-holder: its time ended", done)
        self.assertEqual(self.stands()[0]["state"], "stopped")
        self.assertIn(("stop", "c1"), self.docker_calls)

    def test_only_the_program_of_a_process_makes_it_a_chat(self) -> None:
        home = b"/home/codex-ivan"
        chats = [home + b"/.local/bin/claude\0-p\0--model\0opus",
                 home + b"/.local/share/claude/versions/2.1.330\0--print",
                 home + b"/.local/bin/codex\0exec",
                 home + b"/.local/bin/agy\0--input-format\0stream-json",
                 b"codex\0app-server"]
        others = [b"/bin/bash\0-c\0" + home + b"/.codex/tools/agent-runner/bin/agent-projects stand take back",
                  b"bash\0" + home + b"/tmp/check.sh",
                  home + b"/.antigravity-hub-server/bin/language_server_linux_x64\0--port",
                  home + b"/.codex/tools/agent-runner/bin/python\0" + home + b"/.codex/tools/agent-runner/bin/agent-run-manifest",
                  home + b"/.codex/bin/codex-code-mode-host\0--listen",
                  b"sshd: codex-ivan [priv]",
                  b""]
        self.assertEqual([project_stands._is_chat(command) for command in chats], [True] * len(chats))
        self.assertEqual([project_stands._is_chat(command) for command in others], [False] * len(others))

    def test_sweep_removes_an_unrecorded_stand_only_when_its_worktree_is_gone(self) -> None:
        with patch.object(project_stands, "_running", return_value={"uibakery-a": str(self.folder), "uibakery-b": "/no/such"}):
            project_stands._save(self.home / project_stands.STANDS_FILE, [])
            self.assertEqual(project_stands.sweep(),
                             ["removed the stand uibakery-b, which no chat recorded: its worktree is gone"])

    def test_list_shows_stands_no_chat_recorded(self) -> None:
        with patch.object(project_stands, "_running", return_value={"uibakery-x": "/w/x"}):
            listed = project_stands.stand_list()
        self.assertEqual((listed["memory_free_gb"], listed["not_recorded"]), (20.0, [{"name": "uibakery-x", "worktree": "/w/x"}]))

    def test_clean_worktrees_on_the_same_commit_share_one_stand_and_refcount_done(self) -> None:
        first = self.worktree("rev-a")
        git = ["git", "-C", str(first), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        (first / ".gitignore").write_text(".codex/skills/run-bakery-dev-in-docker/scripts/calls.log\n", encoding="utf-8")
        subprocess.run([*git, "add", ".gitignore", str(project_stands.SCRIPT)], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "clean-head"], check=True)
        second = self.folder / "rev-b"
        subprocess.run([*git, "worktree", "add", "-q", "--detach", str(second), "HEAD"], check=True)

        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "reviewer-1"}):
            one = project_stands.stand_take(["bakery", "back"], "UIB-9: review 1", 30, "UIB-9", 0, str(first))
        self.assertEqual(one["stand"], "uibakery-rev-a")
        self.assertNotIn("shared", one)

        self.free = 1.0  # not enough memory for a second stand, yet shared attach needs 0 extra GB
        with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "reviewer-2"}):
            two = project_stands.stand_take(["bakery", "back"], "UIB-9: review 2", 30, "UIB-9", 0, str(second))
        self.assertTrue(two["shared"])
        self.assertEqual((two["stand"], two["stand_worktree"], two["url"]),
                         ("uibakery-rev-a", str(first), "http://127.0.0.1:4321"))
        second_calls = (second / project_stands.SCRIPT).parent.joinpath("calls.log")
        if second_calls.exists():
            self.assertNotIn("up ", second_calls.read_text(encoding="utf-8"))

        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "reviewer-1"}):
            detached = project_stands.stand_done(False, str(first))
        self.assertIn("kept running for 1 other holder", detached["state"])
        self.assertEqual(len(self.stands()), 1)

        with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "reviewer-2"}):
            removed = project_stands.stand_done(False, str(second))
        self.assertEqual(removed["state"], "removed")
        self.assertEqual(self.stands(), [])

    def test_a_run_gives_back_what_its_chat_took_for_any_folder_but_not_what_another_chat_holds_there_too(self) -> None:
        run = self.folder / "run"
        run.mkdir()
        (run / "run.yaml").write_text(f"pid: {os.getpid()}\n")
        mockup, workspace = self.worktree("mockup"), self.worktree("workspace")
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "a-person"}):
            project_stands.stand_take(["back"], "a person's check", 30, None, 0, str(workspace))
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "run-chat", project_stands.SCHEME_RUN_VARIABLE: str(run)}):
            project_stands.stand_take(["back"], "mockups", 30, None, 0, str(mockup))
            project_stands.stand_take(["back"], "evidence", 30, None, 0, str(workspace))
        self.assertEqual([stand["worktree"] for stand in project_stands.stands_of([], str(run))], [str(mockup), str(workspace)])
        steps_common.release_taken(str(run))
        self.assertEqual([stand["name"] for stand in self.stands()], ["uibakery-workspace"])
        steps_common.release_taken(str(self.folder / "another-run"))
        self.assertEqual(len(self.stands()), 1)

    def test_ephemeral_primary_worktree_removal_is_deferred_until_secondary_holder_finishes(self) -> None:
        base = self.worktree("main-repo")
        git = ["git", "-C", str(base), "-c", "user.email=t@example.com", "-c", "user.name=t"]
        (base / ".gitignore").write_text(".codex/skills/run-bakery-dev-in-docker/scripts/calls.log\n.claude/\n", encoding="utf-8")
        subprocess.run([*git, "add", ".gitignore", str(project_stands.SCRIPT)], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "clean-head"], check=True)
        wt1 = base / ".claude" / "worktrees" / "ephem-rev-1"
        wt2 = base / ".claude" / "worktrees" / "ephem-rev-2"
        subprocess.run([*git, "worktree", "add", "-q", "-b", "worktree-ephem-rev-1", str(wt1)], check=True)
        subprocess.run([*git, "worktree", "add", "-q", "-b", "worktree-ephem-rev-2", str(wt2)], check=True)

        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "rev-1"}):
            project_stands.stand_take(["bakery", "back"], "UIB-10: rev 1", 20, "UIB-10", 0, str(wt1))
        with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "rev-2"}):
            project_stands.stand_take(["bakery", "back"], "UIB-10: rev 2", 20, "UIB-10", 0, str(wt2))
            extended = project_stands.stand_extend(45, str(wt2))
            self.assertEqual(extended["stand"], "uibakery-ephem-rev-1")
            with self.assertRaisesRegex(ProjectsError, "shared by 2 holders"):
                project_stands.stand_drop(["bakery"], str(wt1))

        # Primary reviewer finishes first: detaches and asks run_chat to remove its ephemeral worktree.
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "rev-1"}):
            project_stands.stand_done(False, str(wt1))
        import run_chat
        run_chat._remove_ephemeral_worktree(str(base), str(wt1), "ephem-rev-1")
        # Deferred: wt1 remains on disk so containers keep their bind mount and sweep() does not kill the stand!
        self.assertTrue(wt1.is_dir())
        self.assertTrue(project_stands._alive(self.stands()[0]))
        with patch.object(project_stands, "_running", return_value={"uibakery-ephem-rev-1": str(wt1)}):
            self.assertEqual(project_stands.sweep(), [])

        # Secondary reviewer finishes last: stand is removed AND deferred wt1 is cleaned up.
        with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "rev-2"}):
            project_stands.stand_done(False, str(wt2))
        self.assertFalse(wt1.exists())
        run_chat._remove_ephemeral_worktree(str(base), str(wt2), "ephem-rev-2")
        self.assertFalse(wt2.exists())

    def test_storybook_memory_only_slot_extends_survives_growing_and_expires_when_overdue(self) -> None:
        plain = self.folder / "plain-wt"
        subprocess.run(["git", "init", "-q", str(plain)], check=True)
        taken = project_stands.stand_take(["storybook"], "UIB-99: mockup variants", 20, "UIB-99", 0, str(plain))
        self.assertEqual(taken["stand"], f"mem-{plain.parent.name}-plain-wt")
        self.assertEqual(taken["services"], ["storybook"])
        self.assertEqual(self.docker_calls, [])
        self.assertEqual(project_stands._need_gb(["storybook"]), project_stands.SERVICE_GB["storybook"])

        extended = project_stands.stand_extend(35, str(plain))
        self.assertEqual(extended["stand"], f"mem-{plain.parent.name}-plain-wt")

        # After GROWING (10m) with zero Docker containers, sweep keeps the live memory-only slot running.
        grown = project_stands._now() + project_stands.GROWING + timedelta(minutes=2)
        self.assertEqual(project_stands.sweep(grown), [])
        self.assertEqual(self.stands()[0]["state"], "running")

        # Once past until + OVERDUE_GRACE, sweep stops the forgotten memory-only slot even without waiters.
        overdue = project_stands._time(self.stands()[0]["until"]) + project_stands.OVERDUE_GRACE + timedelta(minutes=1)
        expired = project_stands.sweep(overdue)
        self.assertEqual(len(expired), 1)
        self.assertIn("memory reservation ended", expired[0])
        self.assertEqual(self.stands()[0]["state"], "stopped")

        done = project_stands.stand_done(False, str(plain))
        self.assertEqual(done["state"], "removed")
        self.assertEqual(self.stands(), [])
        self.assertEqual((project_stands._need_gb(["bakery-host"]), "bakery-host" in project_stands.MEMORY_ONLY_SERVICES), (4.0, True))


if __name__ == "__main__":
    unittest.main()
