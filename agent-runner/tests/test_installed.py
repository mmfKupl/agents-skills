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


class InstallTreeTest(unittest.TestCase):
    """`install_tree` of scripts/install-skills.sh, run on folders of a test. It uses no rsync, so a machine without one installs the same."""

    def setUp(self) -> None:
        self.temp = temp_folder.make(self, "install-tree-test-")

    def command(self, source: Path, target: Path, managed: str = "1") -> list[str]:
        script = (ROOT / "scripts" / "install-skills.sh").read_text(encoding="utf-8")
        functions = "\n".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", script, re.S | re.M).group(0)
                              for name in ("sync_managed_entries", "replace_entry", "install_tree"))
        self.assertNotIn("rsync", functions)
        return ["bash", "-c", f'set -euo pipefail\n{functions}\ninstall_tree "$1" "$2" skills "$3"', "bash",
                str(source), str(target), managed]

    def write(self, files: dict[Path, str]) -> None:
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def files(self, folder: Path) -> dict[str, str]:
        return {str(path.relative_to(folder)): path.read_text(encoding="utf-8")
                for path in sorted(folder.rglob("*")) if path.is_file()}

    def test_a_copy_holds_no_file_the_source_removed_and_keeps_what_only_the_target_has(self) -> None:
        source, target, elsewhere = self.temp / "repo" / "skills", self.temp / "home" / "skills", self.temp / "elsewhere"
        self.write({
            source / "develop" / "SKILL.md": "new", source / "develop" / "steps" / "contract.md": "new",
            source / "develop" / ".DS_Store": "finder", source / "develop" / "steps" / ".DS_Store": "finder",
            source / "review" / "SKILL.md": "new", source / "rules.md": "new", source / "role.toml": "new",
            source / "added.toml": "new",
            target / "develop" / "SKILL.md": "an old text", target / "develop" / "steps" / "plan.md": "removed",
            target / "develop" / "scripts" / "run.py": "removed", target / "role.toml": "an old text",
            target / "own" / "SKILL.md": "mine", target / ".system" / "state": "kept",
            target / "retired" / "SKILL.md": "old", target / ".agents-skills-managed": "develop\nretired\n",
            elsewhere / "keep.md": "kept"})
        # An entry of the target that links into the repository, and one that links elsewhere.
        (target / "review").symlink_to(source / "review")
        (target / "rules.md").symlink_to(elsewhere / "keep.md")
        before = self.files(source)
        subprocess.run(self.command(source, target), check=True, capture_output=True, text=True)
        self.assertEqual(self.files(source), before)
        self.assertEqual(self.files(elsewhere), {"keep.md": "kept"})
        self.assertEqual(self.files(target / "develop"), {"SKILL.md": "new", "steps/contract.md": "new"})
        self.assertEqual(sorted(path.name for path in (target / "develop").iterdir()), ["SKILL.md", "steps"])
        self.assertFalse((target / "review").is_symlink())
        self.assertEqual(self.files(target / "review"), {"SKILL.md": "new"})
        self.assertEqual([(target / name).read_text(encoding="utf-8") for name in ("rules.md", "role.toml")], ["new", "new"])
        self.assertEqual(self.files(target / "own"), {"SKILL.md": "mine"})
        self.assertEqual(self.files(target / ".system"), {"state": "kept"})
        self.assertEqual((target / ".agents-skills-managed").read_text(encoding="utf-8").split(),
                         ["added.toml", "develop", "review", "role.toml", "rules.md"])
        self.assertEqual(sorted(path.name for path in target.iterdir()),
                         [".agents-skills-install.lock", ".agents-skills-managed", ".system", "added.toml", "develop", "own", "review", "role.toml", "rules.md"])

    def test_an_entry_of_another_kind_a_link_inside_and_read_only_files_are_replaced(self) -> None:
        source, target, elsewhere = self.temp / "repo" / "skills", self.temp / "home" / "skills", self.temp / "elsewhere"
        self.write({
            source / "was-file" / "SKILL.md": "new", source / "was-folder.toml": "new",
            source / "develop" / "steps" / "a.md": "new", source / "develop" / "ref.md": "new", source / "develop" / "locked.md": "new",
            target / "was-file": "an old file", target / "was-folder.toml" / "nested.md": "old",
            target / "develop" / "steps": "an old file", target / "develop" / "locked.md": "old",
            target / "develop" / "closed" / "old.md": "removed", elsewhere / "keep.md": "kept"})
        (target / "develop" / "ref.md").symlink_to(elsewhere / "keep.md")
        (target / "develop" / "locked.md").chmod(0o444)
        (target / "develop" / "closed").chmod(0o555)
        (source / "develop" / "locked.md").chmod(0o444)
        for _ in range(2):
            # The second install writes over the read-only copy the first one made.
            subprocess.run(self.command(source, target), check=True, capture_output=True, text=True)
            copied = self.files(target)
            copied.pop(".agents-skills-managed"), copied.pop(".agents-skills-install.lock")
            self.assertEqual(copied, self.files(source))
            self.assertFalse((target / "develop" / "ref.md").is_symlink())
            self.assertEqual(self.files(elsewhere), {"keep.md": "kept"})

    def test_skills_installed_beside_the_managed_ones_leave_them_and_their_list(self) -> None:
        source, target = self.temp / "repo" / "skills-personal", self.temp / "home" / "skills"
        self.write({source / "pdf" / "SKILL.md": "new", target / "pdf" / "old.md": "removed",
                    target / "develop" / "SKILL.md": "managed", target / ".agents-skills-managed": "develop\n"})
        subprocess.run(self.command(source, target, "0"), check=True, capture_output=True, text=True)
        self.assertEqual(self.files(target), {".agents-skills-install.lock": "", ".agents-skills-managed": "develop\n",
                                              "develop/SKILL.md": "managed", "pdf/SKILL.md": "new"})

    @unittest.skipUnless(shutil.which("flock"), "installs take turns only where `flock` is")
    def test_two_installs_at_once_both_end_with_the_copy_of_the_source(self) -> None:
        for attempt in range(12):
            with self.subTest(attempt=attempt):
                source, target = self.temp / f"twice-{attempt}" / "skills", self.temp / f"twice-{attempt}" / "home"
                self.write({source / f"skill-{skill}" / folder / f"{name}.md": f"new {skill} {name}\n" * 200
                            for skill in range(6) for folder in (".", "steps", "references") for name in range(8)})
                self.write({source / f"role-{name}.toml": "new" for name in range(8)})
                self.write({target / f"skill-{skill}" / folder / f"{name}.md": "an old text"
                            for skill in range(6) for folder in (".", "steps", "gone") for name in range(4, 12)})
                started = [subprocess.Popen(self.command(source, target), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            text=True) for _ in range(2)]
                ended = [(process.communicate()[1], process.returncode) for process in started]
                self.assertEqual([code for _, code in ended], [0, 0], ended)
                copied = self.files(target)
                copied.pop(".agents-skills-managed"), copied.pop(".agents-skills-install.lock")
                self.assertEqual(copied, self.files(source))
                self.assertFalse(any(path.name == "gone" for path in target.rglob("*")))

    def test_a_target_that_is_the_source_itself_is_left_alone(self) -> None:
        source, target = self.temp / "repo" / "skills", self.temp / "home" / "skills"
        self.write({source / "develop" / "SKILL.md": "new"})
        target.parent.mkdir()
        target.symlink_to(source)
        subprocess.run(self.command(source, target), check=True, capture_output=True, text=True)
        self.assertEqual(sorted(path.name for path in source.iterdir()), ["develop"])
        self.assertEqual(self.files(source), {"develop/SKILL.md": "new"})


if __name__ == "__main__":
    unittest.main()
