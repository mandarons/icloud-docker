"""An edit gets its own file time, so a scanner sees that the file changed."""

import datetime
import io
import os
import tempfile
import unittest

from src.photo_file_utils import download_photo_from_server

ADDED = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)
EDITED = datetime.datetime(2026, 3, 4, 5, 6, 7, tzinfo=datetime.UTC)


class _Photo:
    id = "photo"
    added_date = ADDED

    def __init__(self, record):
        self._asset_record = record
        self.versions = {}

    def download(self, file_size, **_):
        response = type("Response", (), {})()
        response.raw = io.BytesIO(b"data")
        return response


class TestEditFileTime(unittest.TestCase):
    def _mtime(self, file_size, record):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "IMG_1.JPG")
            self.assertTrue(download_photo_from_server(_Photo(record), file_size, path))
            return os.path.getmtime(path)

    def test_an_edit_is_stamped_with_when_it_was_changed(self):
        record = {"modified": {"timestamp": int(EDITED.timestamp() * 1000)}}
        self.assertEqual(self._mtime("full", record), EDITED.timestamp())

    def test_an_original_keeps_the_added_date(self):
        record = {"modified": {"timestamp": int(EDITED.timestamp() * 1000)}}
        self.assertEqual(self._mtime("original", record), ADDED.timestamp())

    def test_an_edit_without_a_change_time_keeps_the_added_date(self):
        for record in ({}, None):
            self.assertEqual(self._mtime("full", record), ADDED.timestamp())
