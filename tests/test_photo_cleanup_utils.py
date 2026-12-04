"""Tests for photo_cleanup_utils.py module."""

__author__ = "Mandar Patil (mandarons@pm.me)"

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src import photo_cleanup_utils, sync_photos
from src.shared_albums import SHARED_ALBUMS_FOLDER


class TestRemoveObsoleteFiles(unittest.TestCase):
    """Tests for remove_obsolete_files function."""

    def setUp(self):
        """Create a temporary directory with test files."""
        self.temp_dir = tempfile.mkdtemp()
        # Create some tracked files (simulating iCloud-synced photos)
        self.tracked_files = set()
        for name in ["photo1.jpg", "photo2.png", "subdir/photo3.jpg"]:
            file_path = os.path.join(self.temp_dir, name)
            os.makedirs(os.path.dirname(file_path), exist_ok=True)
            with open(file_path, "w") as f:
                f.write("content")
            self.tracked_files.add(str(os.path.abspath(file_path)))

    def tearDown(self):
        """Remove temporary directory."""
        shutil.rmtree(self.temp_dir)

    def test_removes_untracked_files(self):
        """Files not in tracked_files should be removed."""
        # Create an untracked file
        untracked = os.path.join(self.temp_dir, "old_photo.jpg")
        with open(untracked, "w") as f:
            f.write("old content")

        removed = photo_cleanup_utils.remove_obsolete_files(self.temp_dir, self.tracked_files)
        self.assertFalse(os.path.exists(untracked))
        self.assertIn(str(os.path.abspath(untracked)), removed)

    def test_preserves_tracked_files(self):
        """Files in tracked_files should not be removed."""
        removed = photo_cleanup_utils.remove_obsolete_files(self.temp_dir, self.tracked_files)
        for f in self.tracked_files:
            self.assertTrue(os.path.exists(f))
        self.assertEqual(len(removed), 0)

    def test_preserves_excluded_filenames(self):
        """Files in exclude_filenames should not be removed even if untracked."""
        marker = ".backup_sentinel"
        marker_path = os.path.join(self.temp_dir, marker)
        with open(marker_path, "w") as f:
            f.write("sentinel")

        untracked = os.path.join(self.temp_dir, "old_photo.jpg")
        with open(untracked, "w") as f:
            f.write("old content")

        removed = photo_cleanup_utils.remove_obsolete_files(
            self.temp_dir, self.tracked_files, exclude_filenames={marker},
        )
        # Marker should be preserved
        self.assertTrue(os.path.exists(marker_path))
        # Untracked file should be removed
        self.assertFalse(os.path.exists(untracked))
        self.assertIn(str(os.path.abspath(untracked)), removed)

    def test_excludes_multiple_filenames(self):
        """Multiple filenames in exclude_filenames should all be preserved."""
        excluded = {".backup_sentinel", ".mounted"}
        for name in excluded:
            path = os.path.join(self.temp_dir, name)
            with open(path, "w") as f:
                f.write("sentinel")

        untracked = os.path.join(self.temp_dir, "old_photo.jpg")
        with open(untracked, "w") as f:
            f.write("old content")

        photo_cleanup_utils.remove_obsolete_files(
            self.temp_dir, self.tracked_files, exclude_filenames=excluded,
        )
        for name in excluded:
            self.assertTrue(os.path.exists(os.path.join(self.temp_dir, name)))
        self.assertFalse(os.path.exists(untracked))

    def test_excluded_filenames_not_required(self):
        """Function works without exclude_filenames parameter (backward compat)."""
        untracked = os.path.join(self.temp_dir, "old_photo.jpg")
        with open(untracked, "w") as f:
            f.write("old content")

        photo_cleanup_utils.remove_obsolete_files(self.temp_dir, self.tracked_files)
        self.assertFalse(os.path.exists(untracked))

    def test_returns_empty_set_when_no_destination(self):
        """Returns empty set when destination_path is None."""
        result = photo_cleanup_utils.remove_obsolete_files(None, self.tracked_files)
        self.assertEqual(result, set())

    def test_returns_empty_set_when_no_files(self):
        """Returns empty set when tracked_files is None."""
        result = photo_cleanup_utils.remove_obsolete_files(self.temp_dir, None)
        self.assertEqual(result, set())


if __name__ == "__main__":
    unittest.main()


class TestUnremovableFiles(unittest.TestCase):
    """A file cleanup cannot remove is left and logged; the rest still go."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.paths = []
        for name in ("locked.jpg", "old.jpg"):
            path = os.path.join(self.root, name)
            with open(path, "w") as f:
                f.write("x")
            self.paths.append(os.path.abspath(path))
        self.locked, self.old = self.paths

    def _unlink(self, real=Path.unlink):
        locked = self.locked

        def unlink(path, *args, **kwargs):
            if str(path.absolute()) == locked:
                raise PermissionError(13, "Permission denied", locked)
            return real(path, *args, **kwargs)

        return unlink

    def test_photo_cleanup_carries_on(self):
        with (
            patch.object(Path, "unlink", self._unlink()),
            self.assertLogs(level="WARNING") as logs,
        ):
            removed = photo_cleanup_utils.remove_obsolete_files(self.root, set(), limit_percent=0)
        self.assertEqual(removed, {self.old})
        self.assertTrue(os.path.exists(self.locked))
        self.assertIn("Could not remove", "\n".join(logs.output))
        self.assertIn("locked.jpg", "\n".join(logs.output))

    def test_photo_cleanup_with_a_bin(self):
        bin_ = MagicMock()
        bin_.contains.return_value = False

        def discard(path, _destination):
            if path == self.locked:
                raise PermissionError(13, "Permission denied", path)

        bin_.discard.side_effect = discard
        with self.assertLogs(level="WARNING") as logs:
            removed = photo_cleanup_utils.remove_obsolete_files(self.root, set(), limit_percent=0, recycle_bin=bin_)
        self.assertEqual(removed, {self.old})
        self.assertIn("locked.jpg", "\n".join(logs.output))

    def test_drive_cleanup_carries_on(self):
        from src import drive_cleanup

        folder = os.path.join(self.root, "stuck")
        os.makedirs(os.path.join(folder, "inner"))
        with (
            patch.object(Path, "unlink", self._unlink()),
            patch.object(drive_cleanup, "rmtree", side_effect=PermissionError(13, "denied", folder)),
            self.assertLogs(level="WARNING") as logs,
        ):
            removed = drive_cleanup.remove_obsolete(self.root, set())
        self.assertEqual(removed, {self.old})
        self.assertTrue(os.path.exists(self.locked))
        self.assertTrue(os.path.isdir(folder))
        # One warning per item left: the stuck folder's contents are not
        # tried, and reported, one by one.
        warnings = [line for line in logs.output if "Could not remove" in line]
        self.assertEqual(len(warnings), 2)
        self.assertFalse(any("inner" in line for line in warnings))

    def test_drive_cleanup_with_a_bin(self):
        from src import drive_cleanup

        bin_ = MagicMock()
        bin_.contains.return_value = False

        def discard(path, _destination):
            if path == self.locked:
                raise PermissionError(13, "Permission denied", path)
            os.remove(path)

        bin_.discard.side_effect = discard
        with self.assertLogs(level="WARNING") as logs:
            removed = drive_cleanup.remove_obsolete(self.root, set(), recycle_bin=bin_)
        self.assertEqual(removed, {self.old})
        self.assertIn("locked.jpg", "\n".join(logs.output))


class TestBinMoveAcrossDevices(unittest.TestCase):
    """A move between disks is a copy and a delete; a failed delete leaves no copy."""

    def setUp(self):
        from src import recycle_bin

        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.destination = os.path.join(self.root, "photos")
        self.bin = recycle_bin.RecycleBin(root=self.root, service="photos")

    def _move_then_fail(self, src, dst):
        if os.path.isdir(src):
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
        raise PermissionError(13, "Permission denied", src)

    def _discard_twice(self, path):
        for _ in range(2):
            with (
                patch("shutil.move", side_effect=self._move_then_fail),
                self.assertRaises(PermissionError),
            ):
                self.bin.discard(path, self.destination)
        self.assertTrue(os.path.exists(path))
        copies = [name for _folder, _dirs, names in os.walk(self.bin.path) for name in names]
        self.assertEqual(copies, [])

    def test_file(self):
        path = os.path.join(self.destination, "a.jpg")
        os.makedirs(self.destination)
        with open(path, "w") as f:
            f.write("x")
        self._discard_twice(path)

    def test_folder(self):
        path = os.path.join(self.destination, "album")
        os.makedirs(path)
        with open(os.path.join(path, "a.jpg"), "w") as f:
            f.write("x")
        self._discard_twice(path)

    def test_a_move_that_copied_nothing(self):
        path = os.path.join(self.destination, "a.jpg")
        os.makedirs(self.destination)
        with open(path, "w") as f:
            f.write("x")
        with (
            patch("shutil.move", side_effect=PermissionError(13, "Permission denied", path)),
            self.assertRaises(PermissionError),
        ):
            self.bin.discard(path, self.destination)
        self.assertTrue(os.path.exists(path))


LAYOUTS = {
    "no library_destinations": {},
    "sample mapping": {"PrimarySync": "personal", "SharedLibrary": "shared"},
    "per-library folders": {"PrimarySync": "Sam", "SharedLibrary": "Alex"},
    "a library mapped to the photos folder itself": {"PrimarySync": ""},
}


def _write_file(path, content=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)


class TestRemoveObsoleteExcludeDirs:
    """Obsolete-file cleanup must never enter the Shared Albums folder."""

    def test_excluded_directory_is_never_entered(self, tmp_path):
        _write_file(str(tmp_path / "stale.jpg"))
        _write_file(str(tmp_path / "Shared Albums" / "Beach Week" / "IMG_1.JPG"))
        _write_file(str(tmp_path / "Shared Albums" / "Beach Week.json"))
        removed = photo_cleanup_utils.remove_obsolete_files(
            str(tmp_path),
            set(),
            limit_percent=0,
            exclude_dirs={str(tmp_path / "Shared Albums")},
        )
        assert removed == {str(tmp_path / "stale.jpg")}
        assert (tmp_path / "Shared Albums" / "Beach Week" / "IMG_1.JPG").exists()
        assert (tmp_path / "Shared Albums" / "Beach Week.json").exists()

    def test_a_folder_that_only_starts_with_the_same_name_is_not_excluded(self, tmp_path):
        _write_file(str(tmp_path / "Shared Albums 2" / "old.jpg"))
        removed = photo_cleanup_utils.remove_obsolete_files(
            str(tmp_path),
            set(),
            limit_percent=0,
            exclude_dirs={str(tmp_path / "Shared Albums")},
        )
        assert removed == {str(tmp_path / "Shared Albums 2" / "old.jpg")}

    def test_excluded_files_do_not_count_towards_the_delete_limit(self, tmp_path):
        # 1 obsolete of 2 library files is 50%: allowed at 60%. The 98 album files must not dilute or inflate it.
        _write_file(str(tmp_path / "keep.jpg"))
        _write_file(str(tmp_path / "stale.jpg"))
        for n in range(98):
            _write_file(str(tmp_path / "Shared Albums" / f"{n}.jpg"))
        removed = photo_cleanup_utils.remove_obsolete_files(
            str(tmp_path),
            {str(tmp_path / "keep.jpg")},
            limit_percent=60,
            exclude_dirs={str(tmp_path / "Shared Albums")},
        )
        assert removed == {str(tmp_path / "stale.jpg")}

    def test_no_exclusion_by_default(self, tmp_path):
        _write_file(str(tmp_path / "Shared Albums" / "old.jpg"))
        assert photo_cleanup_utils.remove_obsolete_files(str(tmp_path), set(), limit_percent=0)


@pytest.mark.parametrize("layout", LAYOUTS.values(), ids=LAYOUTS.keys())
def test_a_photo_pass_with_cleanup_leaves_shared_albums_alone(tmp_path, layout):
    """Review focus 2, in every layout: the folder survives a pass that deletes everything else."""
    base = str(tmp_path)
    library_dir = os.path.join(base, layout.get("PrimarySync", ""))
    _write_file(os.path.join(library_dir, "stale.jpg"))  # obsolete: proves cleanup really ran
    album_file = os.path.join(base, SHARED_ALBUMS_FOLDER, "Beach Week", "IMG_8812.JPG")
    manifest = os.path.join(base, SHARED_ALBUMS_FOLDER, "Beach Week.json")
    _write_file(album_file)
    _write_file(manifest, b"{}")
    config = {
        "photos": {
            "destination": base,
            "remove_obsolete": True,
            "obsolete_delete_limit_percent": 0,
            "library_destinations": layout,
            "filters": {"libraries": ["PrimarySync"], "file_sizes": ["original"]},
        },
    }
    photos = MagicMock()
    photos.libraries = {"PrimarySync": MagicMock(indexing_state="FINISHED")}

    with (
        patch.object(sync_photos.config_parser, "prepare_photos_destination", return_value=base),
        patch.object(sync_photos, "_sync_albums_by_configuration", return_value=(0, 0)),
    ):
        sync_photos.sync_photos(config=config, photos=photos)

    assert not os.path.exists(os.path.join(library_dir, "stale.jpg")), "cleanup ran"
    assert os.path.exists(album_file)
    assert os.path.exists(manifest)


class TestSymlinkedPhotosRoot:
    """The Shared Albums folder is excluded by real path, whichever way the photos root is reached."""

    def _layout(self, tmp_path):
        real = tmp_path / "real" / "photos"
        _write_file(str(real / "stale.jpg"))
        _write_file(str(real / "Shared Albums" / "Beach Week" / "IMG_1.JPG"))
        link = tmp_path / "link"
        link.symlink_to(tmp_path / "real")
        return real, link / "photos"

    def test_folder_excluded_by_its_real_path_is_protected_when_cleaning_through_a_link(self, tmp_path):
        real, through_link = self._layout(tmp_path)
        photo_cleanup_utils.remove_obsolete_files(str(through_link), set(), limit_percent=0, exclude_dirs={str(real / "Shared Albums")})
        assert (real / "Shared Albums" / "Beach Week" / "IMG_1.JPG").exists()
        assert not (real / "stale.jpg").exists(), "cleanup still ran"

    def test_folder_excluded_through_a_link_is_protected_when_cleaning_the_real_path(self, tmp_path):
        real, through_link = self._layout(tmp_path)
        photo_cleanup_utils.remove_obsolete_files(str(real), set(), limit_percent=0, exclude_dirs={str(through_link / "Shared Albums")})
        assert (real / "Shared Albums" / "Beach Week" / "IMG_1.JPG").exists()
        assert not (real / "stale.jpg").exists()
