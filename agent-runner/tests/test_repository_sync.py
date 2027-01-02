from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent_projects  # noqa: E402
import repository_sync  # noqa: E402


def git(repo: Path, *arguments: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments],
                          capture_output=True, text=True, check=True).stdout.strip()


class RepositorySyncTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        environment = mock.patch.dict(os.environ, {agent_projects.HOME_VARIABLE: str(self.root / "home")})
        environment.start()
        self.addCleanup(environment.stop)
        (self.root / "home").mkdir()
        self.upstream = self.root / "upstream.git"
        subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=dev", str(self.upstream)], check=True)
        self.author = self.clone("author")
        git(self.author, "checkout", "-q", "-B", "dev")
        self.first = self.push("v1")

    def clone(self, name: str) -> Path:
        folder = self.root / name
        subprocess.run(["git", "clone", "-q", str(self.upstream), str(folder)], check=True, capture_output=True)
        return folder

    def push(self, content: str) -> str:
        (self.author / "f.txt").write_text(content)
        git(self.author, "add", "f.txt")
        git(self.author, "commit", "-q", "-m", content)
        git(self.author, "push", "-q", "origin", "dev")
        return git(self.author, "rev-parse", "HEAD")

    def refresh(self, listed: str) -> list[str]:
        home = self.root / "home"
        (home / repository_sync.LIST_NAME).write_text(listed)
        repository_sync.start(home)
        repository_sync.wait()
        return repository_sync.problems(home)

    def test_only_a_clean_checkout_of_the_default_branch_moves_while_every_remote_branch_is_fetched(self) -> None:
        clean, changed, elsewhere, fetched = (self.clone(name) for name in ("clean", "changed", "elsewhere", "fetched"))
        (clean / "untracked.txt").write_text("mine")
        (changed / "f.txt").write_text("my work")
        git(elsewhere, "checkout", "-q", "-b", "mine")
        # A clone that does not record the default branch of its remote.
        git(clean, "remote", "set-head", "origin", "--delete")
        second = self.push("v2")

        problems = self.refresh(f"- {clean}\n- {changed}\n- {elsewhere}\n- path: {fetched}\n  fetch_only: true\n")

        self.assertEqual(problems, [])
        for repo in (clean, changed, elsewhere, fetched):
            self.assertEqual(git(repo, "rev-parse", "origin/dev"), second, repo.name)
        self.assertEqual([git(repo, "rev-parse", "HEAD") for repo in (clean, changed, elsewhere, fetched)],
                         [second, self.first, self.first, self.first])
        self.assertEqual((changed / "f.txt").read_text(), "my work")
        # On another branch the local default branch moves, but not where the repository is only fetched.
        git(fetched, "checkout", "-q", "-b", "mine")
        self.assertEqual(git(elsewhere, "rev-parse", "dev"), second)
        repository_sync._done.clear()
        repository_sync.sync(fetched)
        self.assertEqual(git(fetched, "rev-parse", "dev"), self.first)

    def test_a_caller_that_may_not_wait_gets_the_default_branch_the_clone_already_has(self) -> None:
        one, unrecorded = self.clone("one"), self.clone("unrecorded")
        git(unrecorded, "remote", "set-head", "origin", "--delete")
        repository_sync.sync(unrecorded)
        for repo in (one, unrecorded):
            git(repo, "remote", "set-url", "origin", str(self.root / "gone.git"))
            # For a clone that does not record it, what the refresh found.
            self.assertEqual(repository_sync.known_ref(repo), "origin/dev", repo.name)
            # The remote's default branch was renamed and the old one pruned: a worktree cannot start from it.
            git(repo, "update-ref", "-d", "refs/remotes/origin/dev")
            self.assertIsNone(repository_sync.known_ref(repo), repo.name)

    def test_broken_repository_and_entry_are_named_and_the_others_are_refreshed(self) -> None:
        one, broken, two = (self.clone(name) for name in ("one", "broken", "two"))
        git(broken, "remote", "set-url", "origin", str(self.root / "gone.git"))
        second = self.push("v2")

        problems = self.refresh(f"- {one}\n- {broken}\n- {two}\n- {self.root / 'missing'}\n- fetch_only: true\n")

        self.assertEqual([git(repo, "rev-parse", "HEAD") for repo in (one, two)], [second, second])
        self.assertEqual(len(problems), 3, problems)
        self.assertIn("is neither a path", problems[0])
        self.assertIn(f"{broken} could not be refreshed: git fetch failed", problems[1])
        self.assertIn(f"{self.root / 'missing'} could not be refreshed: the folder is not there", problems[2])


if __name__ == "__main__":
    unittest.main()
