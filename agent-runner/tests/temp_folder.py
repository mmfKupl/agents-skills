"""The folder of one test. Nothing of a test stays on the machine after it: the tests run
many times a day, and a folder that each run leaves fills the disk."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock


def make(case: unittest.TestCase, prefix: str) -> Path:
    """A new folder for `case`, removed when the test ends. Until then the machine's temporary
    folder is a folder next to it, for this process and the ones it starts, so that what the
    code under test makes there is removed with it."""
    home = Path(tempfile.mkdtemp(prefix=prefix))
    case.addCleanup(shutil.rmtree, home, True)
    folder, temporary = home / "test", home / "tmp"
    folder.mkdir()
    temporary.mkdir()
    for moved in (mock.patch.object(tempfile, "tempdir", str(temporary)),
                  mock.patch.dict(os.environ, {"TMPDIR": str(temporary)})):
        moved.start()
        case.addCleanup(moved.stop)
    return folder
