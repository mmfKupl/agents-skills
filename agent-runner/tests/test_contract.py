from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import contract as C
import temp_folder


def valid() -> dict[str, Any]:
    return {
        "criteria": ["a second save keeps the latest value"],
        "owned_paths": ["app.py", "tests"],
        "verify": [{"name": "tests", "cwd": ".", "argv": ["python", "-m", "unittest"]}],
        "commit_message": "fix: keep the latest value",
        "branch": "fix/latest-value",
        "base": "main",
        "pr": {"title": "fix: keep the latest value", "body_file": "pr-body.md", "draft": False},
        "visible_change": False,
    }


class ContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = temp_folder.make(self, "contract-test-")
        self.repo = self.temp / "repo"
        self.repo.mkdir()
        for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.com"], ["config", "user.name", "T"],
                     ["commit", "-q", "--allow-empty", "-m", "base"]):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)
        self.run_dir = self.temp / "run"
        self.run_dir.mkdir()
        (self.run_dir / "pr-body.md").write_text("Keeps the latest value.\n", encoding="utf-8")

    def parse(self, **changes: Any) -> C.Contract:
        return C.parse({**valid(), **changes}, self.repo, self.run_dir)

    def refused(self, text: str, **changes: Any) -> None:
        with self.assertRaises(C.ContractError) as caught:
            self.parse(**changes)
        self.assertIn(text, str(caught.exception))

    def test_a_valid_contract_loads(self) -> None:
        agreed = self.parse(wait=["node", "scripts/wait.js", "--pr", "7"], setup=["npm", "ci"])
        self.assertEqual(agreed.verify[0].argv, ("python", "-m", "unittest"))
        self.assertEqual(agreed.pr.body_file, self.run_dir / "pr-body.md")
        self.assertEqual(agreed.wait, ("node", "scripts/wait.js", "--pr", "7"))
        self.assertEqual(agreed.setup, ("npm", "ci"))
        self.assertIsNone(self.parse().wait)
        self.assertIsNone(self.parse().setup)

    def test_the_tracker_line_may_be_left_out_but_not_empty(self) -> None:
        self.assertEqual(self.parse().tracker, "")
        self.assertEqual(self.parse(tracker=" set to in progress ").tracker, "set to in progress")
        for empty in ("", "  ", None, ["in progress"]):
            self.refused("tracker must be a non-empty string", tracker=empty)

    def test_the_criteria_may_be_left_out_but_not_empty(self) -> None:
        data = {key: value for key, value in valid().items() if key != "criteria"}
        self.assertEqual(C.parse(data, self.repo, self.run_dir).criteria, ())
        self.refused("non-empty list of strings", criteria=[])

    def test_commands_are_argv_lists_and_never_a_shell(self) -> None:
        self.refused("not a shell line", verify=[{"name": "t", "cwd": ".", "argv": "npm test && rm -rf /"}])
        self.refused("starts a shell", verify=[{"name": "t", "cwd": ".", "argv": ["bash", "-c", "npm test"]}])
        self.refused("starts a shell", verify=[{"name": "t", "cwd": ".", "argv": ["/usr/bin/env", "FOO=1", "sh", "-c", "x"]}])
        self.refused("starts a shell", wait=["zsh", "-c", "sleep 1"])
        self.refused("not a shell line", wait="gh pr checks --watch")
        self.refused("not a shell line", setup="npm ci && npm run build")

    def test_paths_stay_inside_the_repository(self) -> None:
        self.refused("leaves the repository", verify=[{"name": "t", "cwd": "../elsewhere", "argv": ["make"]}])
        self.refused("relative to the repository", verify=[{"name": "t", "cwd": "/tmp", "argv": ["make"]}])
        self.refused("leaves the repository", owned_paths=["../secrets"])
        self.assertEqual(self.parse(verify=[{"name": "t", "cwd": "tests", "argv": ["make"]}]).verify[0].cwd, "tests")

    def test_keys_branch_base_and_pr_are_checked(self) -> None:
        self.refused("unknown keys: shell", shell="bash")
        data = valid()
        del data["visible_change"]
        with self.assertRaises(C.ContractError) as caught:
            C.parse(data, self.repo, self.run_dir)
        self.assertIn("missing keys: visible_change", str(caught.exception))
        self.refused("not a valid branch name", branch="bad..name")
        self.refused("does not resolve", base="origin/nowhere")
        self.refused("does not exist", pr={"title": "t", "body_file": "missing.md", "draft": False})
        self.refused("true or false", visible_change="yes")

    def test_media_are_files_inside_the_run_folder(self) -> None:
        (self.run_dir / "media").mkdir()
        (self.run_dir / "media" / "design.png").write_bytes(b"png")
        (self.temp / "outside.png").write_bytes(b"png")
        self.assertEqual(self.parse().media, ())
        self.assertEqual(self.parse(media=[]).media, ())
        self.assertEqual(self.parse(media=["media/design.png"]).media, (self.run_dir.resolve() / "media" / "design.png",))
        self.refused("does not exist", media=["media/missing.png"])
        self.refused("outside the run folder", media=["../outside.png"])
        self.refused("outside the run folder", media=[str(self.temp / "outside.png")])
        self.refused("non-empty list of strings", media="media/design.png")

    def test_load_reports_a_missing_file(self) -> None:
        with self.assertRaises(C.ContractError):
            C.load(self.run_dir / "contract.yaml", self.repo)


if __name__ == "__main__":
    unittest.main()
