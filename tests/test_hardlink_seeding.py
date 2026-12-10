"""Hardlink dedup over an existing backup.

The registry that backs ``photos.use_hardlinks`` used to be fed exclusively by
``execute_download_task``, so a file that was already on disk — the normal case
for "All Photos" on a second run — was never offered as a link source and every
album photo was downloaded again. These tests pin the seeding of that registry
from the filesystem.

The fixtures are synthetic: ``_Photo`` models the icloudpy attributes the
collector reads (``filename``, ``id``, ``versions``, ``added_date``,
``_asset_record``), not a recorded account response.
"""

import os
import shutil
import tempfile
import unittest
from datetime import UTC, datetime

from src.hardlink_registry import HardlinkRegistry
from src.photo_download_manager import (
    _register_existing_source,
    collect_download_task,
    generate_photo_path,
)
from src.photo_path_utils import (
    generate_photo_filename_with_metadata,
    set_default_filename_format,
    version_record_id,
)


class _Photo:
    """One original-sized photo, shaped like the suite's other fixtures."""

    def __init__(self, size: int = 4321, filename: str = "IMG_0614.HEIC"):
        self.filename = filename
        self.id = "master-614"
        self.versions = {"original": {"size": size}}
        self.added_date = datetime(2021, 1, 1, 12, 0, 0, tzinfo=UTC)
        self.item_type = "image"
        self._asset_record = {"recordName": "asset-614"}

    def write_copy(self, path: str, size: int | None = None) -> str:
        """Materialise a local copy of this photo at ``path``."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        payload = self.versions["original"]["size"] if size is None else size
        with open(path, "wb") as fh:
            fh.write(b"x" * payload)
        return path


def _write(path: str, size: int) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"x" * size)
    return path


class TestExistingFilesSeedTheRegistry(unittest.TestCase):
    """A file on disk is a valid source, not just a transfer from this run."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hardlink-seed-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(set_default_filename_format, "metadata")
        set_default_filename_format("metadata")

    def test_all_photos_copy_is_reused_by_a_new_album(self):
        """The reported scenario: an existing backup, then a brand-new album."""
        photo = _Photo(size=4321)
        all_photos_dir = os.path.join(self.tmp, "All Photos")
        album_dir = os.path.join(self.tmp, "Testalbum01")
        source = photo.write_copy(generate_photo_path(photo, "original", all_photos_dir, None))

        registry = HardlinkRegistry()

        # The "All Photos" pass runs first and skips every existing file.
        task = collect_download_task(photo, "original", all_photos_dir, set(), None, registry)
        self.assertIsNone(task)
        self.assertEqual(
            registry.get_existing_path(version_record_id(photo, "original"), "original"),
            source,
            "the skipped file must be registered as the reference copy",
        )

        # The album pass must link to it instead of downloading a second copy.
        album_task = collect_download_task(photo, "original", album_dir, set(), None, registry)
        self.assertIsNotNone(album_task)
        self.assertEqual(album_task.hardlink_source, source)

    def test_the_reference_copy_is_not_displaced_by_an_albums_own_copy(self):
        """First writer wins, so "All Photos" stays the reference."""
        photo = _Photo(size=4321)
        all_photos_dir = os.path.join(self.tmp, "All Photos")
        album_dir = os.path.join(self.tmp, "Testalbum01")
        source = photo.write_copy(generate_photo_path(photo, "original", all_photos_dir, None))
        album_copy = photo.write_copy(generate_photo_path(photo, "original", album_dir, None))

        registry = HardlinkRegistry()
        self.assertIsNone(collect_download_task(photo, "original", all_photos_dir, set(), None, registry))
        self.assertIsNone(collect_download_task(photo, "original", album_dir, set(), None, registry))

        self.assertEqual(
            registry.get_existing_path(version_record_id(photo, "original"), "original"),
            source,
            f"the album's own copy ({album_copy}) must not replace the All Photos reference",
        )

    def test_without_a_registry_the_skip_is_unchanged(self):
        photo = _Photo(size=4321)
        album_dir = os.path.join(self.tmp, "Testalbum01")
        existing = photo.write_copy(generate_photo_path(photo, "original", album_dir, None))
        files: set[str] = set()

        task = collect_download_task(photo, "original", album_dir, files, None, None)

        self.assertIsNone(task)
        self.assertIn(existing, files)


class TestUnusableIdsDoNotFailTheSkip(unittest.TestCase):
    """Seeding is bookkeeping; it must never turn a verified skip into an error."""

    def test_a_photo_whose_id_raises_is_ignored_quietly(self):
        class _UnidentifiablePhoto:
            filename = "IMG_0614.HEIC"
            versions = {"original": {"size": 4321}}
            item_type = "image"
            PHOTO_VERSION_LOOKUP = {"original": "resOriginalRes"}
            VIDEO_VERSION_LOOKUP = {}
            _asset_record = {"recordName": "asset-614"}

            @property
            def id(self):
                msg = "recordName"
                raise KeyError(msg)

        registry = HardlinkRegistry()

        _register_existing_source(
            registry, _UnidentifiablePhoto(), "original", "/photos/IMG_0614.HEIC",
        )

        self.assertEqual(registry.get_registry_size(), 0)

    def test_no_registry_is_a_no_op(self):
        photo = _Photo(size=4321)

        _register_existing_source(None, photo, "original", "/photos/IMG_0614.HEIC")


class TestSuffixPathIsRegistered(unittest.TestCase):
    """The collision-suffix copy holds the same bytes, so it is a source too."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hardlink-seed-suffix-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(set_default_filename_format, "metadata")
        set_default_filename_format("simple")

    def test_an_existing_suffix_copy_is_offered_as_a_source(self):
        photo = _Photo(size=5000, filename="IMG_0001.HEIC")
        album_dir = os.path.join(self.tmp, "Testalbum01")
        os.makedirs(album_dir, exist_ok=True)

        # The plain path is occupied by a different photo (size mismatch), so
        # the collector routes this one to the metadata-suffix name, where it
        # already has a copy from an earlier run.
        plain = generate_photo_path(photo, "original", album_dir, None)
        _write(plain, 111)
        suffix = os.path.join(album_dir, generate_photo_filename_with_metadata(photo, "original"))
        photo.write_copy(suffix)

        registry = HardlinkRegistry()

        task = collect_download_task(photo, "original", album_dir, set(), None, registry)

        self.assertIsNone(task)
        self.assertEqual(
            registry.get_existing_path(version_record_id(photo, "original"), "original"),
            suffix,
        )


if __name__ == "__main__":
    unittest.main()
