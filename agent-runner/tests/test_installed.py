from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import installed
import run_dispatch
import temp_folder

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = ROOT / "scripts" / "agent-launcher.py"
# A command of a version says which version runs it, which one its jobs would inherit, and what it was given.
RUNNER = """import os, sys, installed
def main():
    print(installed.version().name, os.path.basename(os.environ[installed.VERSION_ENV]), *sys.argv[1:])
    return 0
"""
# A command on a run: the first argument is the version the run names.
SCHEME = """import sys, installed
def main_develop():
    installed.continue_in(sys.argv[1], "agent-dev", sys.argv[1:])
    print("goes on in", installed.version().name)
    return 0
"""


class InstalledTest(unittest.TestCase):
    def setUp(self) -> None:
        self.home = temp_folder.make(self, "installed-test-") / "agent-runner"
        (self.home / "bin").mkdir(parents=True)
        launcher = self.home / "bin" / "agent-launcher"
        launcher.write_text(f"#!{sys.executable}\n" + LAUNCHER.read_text(encoding="utf-8").split("\n", 1)[1], encoding="utf-8")
        launcher.chmod(0o755)
        for command in ("agent-runner", "agent-dev", "agent-other"):
            (self.home / "bin" / command).symlink_to("agent-launcher")
        for name in ("a", "b"):
            code = self.home / "versions" / name / "agent-runner"
            code.mkdir(parents=True)
            shutil.copy(Path(installed.__file__), code)
            (code / "agent_runner.py").write_text(RUNNER, encoding="utf-8")
            (code / "scheme.py").write_text(SCHEME, encoding="utf-8")
        self.current("b")

    def current(self, name: str) -> None:
        link = self.home / "current"
        link.unlink(missing_ok=True)
        link.symlink_to(f"versions/{name}")

    def run_command(self, command: str, *arguments: str, version: str | None = None) -> str:
        environment = {key: value for key, value in os.environ.items() if key not in (installed.VERSION_ENV, "PYTHONPATH")}
        if version:
            environment[installed.VERSION_ENV] = str(self.home / "versions" / version)
        done = subprocess.run([str(self.home / "bin" / command), *arguments], env=environment, capture_output=True,
                              text=True, cwd=str(ROOT))
        return (done.stdout + done.stderr).strip()

    def test_a_new_call_starts_in_the_current_version_and_what_a_run_starts_stays_in_its_own(self) -> None:
        self.assertEqual(self.run_command("agent-runner", "task.yaml"), "b b task.yaml")
        self.assertEqual(self.run_command("agent-runner", version="a"), "a a")
        self.current("a")
        self.assertEqual(self.run_command("agent-runner"), "a a")
        self.assertEqual(self.run_command("agent-runner", version="b"), "b b")

    def test_a_removed_version_and_an_unknown_command_do_not_break_a_call(self) -> None:
        self.assertEqual(self.run_command("agent-runner", version="gone"), "b b")
        self.assertIn("not a command of the agent runner", self.run_command("agent-other"))
        (self.home / "current").unlink()
        self.assertIn("no version of the agent runner is installed", self.run_command("agent-runner"))

    def test_a_run_goes_on_in_the_version_it_names_while_the_machine_has_it(self) -> None:
        self.assertEqual(self.run_command("agent-dev", "a"), "goes on in a")
        self.assertEqual(self.run_command("agent-dev", "b"), "goes on in b")
        self.assertEqual(self.run_command("agent-dev", "gone"), "goes on in b")
        self.assertEqual(self.run_command("agent-dev", "b", version="a"), "goes on in b")

    def test_a_checkout_is_no_installed_version(self) -> None:
        with mock.patch.dict(os.environ, {installed.VERSION_ENV: str(self.home / "versions" / "a")}):
            self.assertIsNone(installed.version())
            with mock.patch.object(installed.os, "execv") as started:
                installed.continue_in("a", "agent-dev", [])
        started.assert_not_called()

    def test_the_launcher_knows_every_command_of_the_package(self) -> None:
        scripts = re.search(r"^\[project\.scripts\]\n(.*?)\n\n", (ROOT / "agent-runner" / "pyproject.toml").read_text(), re.S | re.M)
        declared = {name: tuple(target.split(":")) for name, target in re.findall(r'^([\w-]+) = "([^"]+)"', scripts.group(1), re.M)}
        entries: dict[str, object] = {}
        exec(compile(LAUNCHER.read_text(encoding="utf-8").split("def main", 1)[0], str(LAUNCHER), "exec"), entries)
        self.assertEqual(entries["ENTRIES"], declared)
        install = (ROOT / "scripts" / "install-skills.sh").read_text(encoding="utf-8")
        self.assertEqual(set(re.search(r"^RUNNER_COMMANDS=\((.*?)\)", install, re.M).group(1).split()), set(declared))

    def test_the_version_never_reaches_an_agent_cli_and_the_watching_service_starts_a_run_in_the_current_one(self) -> None:
        import agent_vendors
        import project_watch
        version = self.home / "versions" / "a"
        self.assertNotIn(installed.VERSION_ENV, agent_vendors.scrub_env({installed.VERSION_ENV: str(version), "PATH": "/bin"}))
        with mock.patch.object(project_watch.installed, "version", return_value=version):
            self.assertEqual(project_watch._runner_call("agent-review", "main_review"), ([str(self.home / "bin" / "agent-review")], {}))
        start, added = project_watch._runner_call("agent-run-manifest")
        self.assertEqual((start[1:], list(added)), (["-m", "run_manifest"], ["PYTHONPATH"]))
        self.assertIn("scheme.main_review(sys.argv[1:])", project_watch._runner_call("agent-review", "main_review")[0][2])

    def test_an_installed_version_reads_its_own_roles(self) -> None:
        version = self.home / "versions" / "a"
        (version / "agents").mkdir()
        (version / "agents" / "reader.toml").write_text('developer_instructions = "Read as version a."\n', encoding="utf-8")
        with mock.patch.object(run_dispatch.installed, "version", return_value=version):
            self.assertIn("Read as version a.", run_dispatch.role_instructions("reader"))


if __name__ == "__main__":
    unittest.main()
