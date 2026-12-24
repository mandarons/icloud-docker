"""A folder iCloud fails to list keeps its local copy through cleanup."""

import os
import shutil
import tempfile
import unicodedata
import unittest

import requests

from src import sync_drive


class _Folder:
    type = "folder"

    def __init__(self, name, children=None):
        self.name = name
        self.children = children

    def dir(self):
        if self.children is None:
            message = "Read timed out."
            raise requests.exceptions.ReadTimeout(message)
        return list(self.children)

    def __getitem__(self, name):
        return self.children[name]


class TestFailedListing(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def _local(self, *parts):
        path = os.path.join(self.root, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("x")
        return path

    def _sync(self, children):
        return sync_drive.sync_directory(
            drive=children,
            destination_path=self.root,
            items=list(children),
            root=self.root,
            remove=True,
            config={},
        )

    def test_local_copy_survives_cleanup(self):
        kept = [
            self._local("Documents", "taxes.pdf"),
            self._local("Documents", "2025", "contract.pdf"),
            # a package keeps the names it was extracted with
            self._local("Documents", "Song.band", unicodedata.normalize("NFD", "\u00fcber.aif")),
        ]
        stale = self._local("gone.txt")
        with self.assertLogs(sync_drive.LOGGER, "ERROR") as logs:
            self._sync({"Documents": _Folder("Documents")})
        for path in kept:
            self.assertTrue(os.path.exists(path), path)
        self.assertFalse(os.path.exists(stale))
        self.assertIn("Read timed out.", logs.output[0])

    def test_only_the_failed_folder_is_kept(self):
        kept = self._local("Documents", "2025", "contract.pdf")
        stale = self._local("Documents", "gone.txt")
        self._sync({"Documents": _Folder("Documents", {"2025": _Folder("2025")})})
        self.assertTrue(os.path.exists(kept))
        self.assertFalse(os.path.exists(stale))


if __name__ == "__main__":
    unittest.main()
