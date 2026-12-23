from __future__ import annotations

import os
import re
import tempfile
import unittest
from pathlib import Path

import temp_folder

TESTS = Path(__file__).resolve().parent


class TempFolderTest(unittest.TestCase):
    def test_the_folder_and_the_temporary_folder_of_a_test_go_when_it_ends(self) -> None:
        before = tempfile.gettempdir(), os.environ.get("TMPDIR")
        case = unittest.TestCase()
        folder = temp_folder.make(case, "temp-folder-test-")
        home = folder.parent
        self.assertTrue(folder.is_dir())
        self.assertEqual((tempfile.gettempdir(), os.environ["TMPDIR"]), (str(home / "tmp"),) * 2)
        with tempfile.NamedTemporaryFile(delete=False) as left:
            self.assertEqual(Path(left.name).parent, home / "tmp")
        case.doCleanups()
        self.assertFalse(home.exists())
        self.assertEqual((tempfile.gettempdir(), os.environ.get("TMPDIR")), before)

    def test_no_test_makes_a_folder_that_stays(self) -> None:
        # With `dir=` the folder lies in one that the test already removes.
        stays = re.compile(r"mkdtemp\((?![^)]*\bdir=)")
        found = [f"{path.name}:{number}" for path in sorted(TESTS.glob("*.py")) if path.name != "temp_folder.py"
                 for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if stays.search(line)]
        self.assertEqual(found, [], "a test takes its folder from temp_folder.make, which removes it")


if __name__ == "__main__":
    unittest.main()
