"""Tests for sync_photos.py file."""

__author__ = "Mandar Patil (mandarons@pm.me)"

import glob
import os
import shutil
import tempfile
import unittest
from datetime import UTC
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import icloudpy

import tests
from src import DEFAULT_REQUEST_TIMEOUT_SEC, LOGGER, read_config, sync_photos
from tests import DATA_DIR, data


class TestSyncPhotos(unittest.TestCase):
    """Tests for sync_photos file."""

    def setUp(self) -> None:
        """Initialize tests."""
        self.config = read_config(config_path=tests.CONFIG_PATH)

        self.root = tests.PHOTOS_DIR

        self.destination_path = self.root
        os.makedirs(self.destination_path, exist_ok=True)
        self.service = data.ICloudPyServiceMock(data.AUTHENTICATED_USER, data.VALID_PASSWORD)

    def tearDown(self) -> None:
        """Remove temp directory."""
        shutil.rmtree(tests.TEMP_DIR)
        if os.path.exists(tests.PHOTOS_DIR):
            shutil.rmtree(tests.PHOTOS_DIR)

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_original(self, mock_read_config, mock_service, mock_get_username, mock_get_password):
        """Test for successful original photo size download."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["filters"]["libraries"] = ["PrimarySync"]
        mock_read_config.return_value = config
        # Sync original photos
        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
        self.assertIsInstance(result, tuple)
        album_2_path = os.path.join(self.destination_path, "album 2")
        album_1_1_path = os.path.join(album_2_path, "album-1-1")
        album_1_path = os.path.join(self.destination_path, "album-1")
        self.assertTrue(os.path.isdir(album_2_path))
        self.assertTrue(os.path.isdir(album_1_path))
        self.assertTrue(os.path.isdir(album_1_1_path))
        self.assertTrue(len(os.listdir(album_2_path)) > 1)
        self.assertTrue(len(os.listdir(album_1_path)) > 0)

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_all_albums_filtered(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Test for successful original photo size download."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["all_albums"] = True
        mock_read_config.return_value = config
        # Sync original photos
        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
        self.assertIsInstance(result, tuple)
        album_0_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][0])
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        self.assertFalse(os.path.isdir(album_0_path))
        self.assertFalse(os.path.isdir(album_1_path))

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_all_albums_not_filtered(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Test for successful original photo size download."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["all_albums"] = True
        mock_read_config.return_value = config
        album_0_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][0])
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        config["photos"]["filters"]["albums"] = None
        # Sync original photos
        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
        self.assertIsInstance(result, tuple)
        self.assertTrue(os.path.isdir(album_0_path))
        self.assertTrue(os.path.isdir(album_1_path))
        self.assertTrue(len(os.listdir(album_0_path)) > 1)
        self.assertTrue(len(os.listdir(album_1_path)) > 0)

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_folder_format(self, mock_read_config, mock_service, mock_get_username, mock_get_password):
        """Test for successful original photo size download with folder format."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["folder_format"] = "%Y/%m"
        mock_read_config.return_value = config
        # Sync original photos
        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
        self.assertIsInstance(result, tuple)
        album_0_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][0])
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        self.assertTrue(os.path.isdir(os.path.join(album_0_path, "2020", "08")))
        self.assertTrue(os.path.isdir(os.path.join(album_1_path, "2020", "07")))

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_folder_format_in_albums_false(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Album folders stay flat while All Photos keeps the format."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["all_albums"] = True
        config["photos"]["filters"]["albums"] = None
        config["photos"]["folder_format"] = "%Y/%m"
        config["photos"]["folder_format_in_albums"] = False
        mock_read_config.return_value = config

        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)

        self.assertIsInstance(result, tuple)
        all_photos_path = os.path.join(self.destination_path, "All Photos")
        album_2_path = os.path.join(self.destination_path, "album 2")
        subalbum_path = os.path.join(album_2_path, "album-1-1")
        # All Photos is the whole-library view, not a user album.
        self.assertTrue(os.path.isdir(os.path.join(all_photos_path, "2020", "08")))
        # User albums are written flat, and subalbums inherit the choice.
        self.assertFalse(os.path.isdir(os.path.join(album_2_path, "2020")))
        self.assertTrue(
            any(os.path.isfile(os.path.join(album_2_path, name)) for name in os.listdir(album_2_path)),
        )
        self.assertFalse(os.path.isdir(os.path.join(subalbum_path, "2020")))
        self.assertTrue(
            any(os.path.isfile(os.path.join(subalbum_path, name)) for name in os.listdir(subalbum_path)),
        )

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_folder_format_in_albums_false_keeps_all_folder_format(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """The all folder is not an album and keeps folder_format when the switch is off."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["all_albums"] = False
        config["photos"]["filters"]["albums"] = []
        config["photos"]["folder_format"] = "%Y/%m"
        config["photos"]["folder_format_in_albums"] = False
        mock_read_config.return_value = config

        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)

        self.assertIsInstance(result, tuple)
        # _sync_all_photos_in_library targets <destination>/all and must not
        # be routed through the album resolver.
        all_path = os.path.join(self.destination_path, "all")
        self.assertTrue(os.path.isdir(os.path.join(all_path, "2020", "08")))

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_folder_format_in_albums_without_folder_format(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """The switch is inert, and says so, when folder_format is unset."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"].pop("folder_format", None)
        config["photos"]["folder_format_in_albums"] = False
        mock_read_config.return_value = config

        with self.assertLogs() as captured:
            result = sync_photos.sync_photos(config=config, photos=mock_service.photos)

        self.assertIsInstance(result, tuple)
        self.assertIn(
            "album folders are already flat",
            "\n".join(record.getMessage() for record in captured.records),
        )

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_missing_photo_download(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Test if missing local file is downloaded successfully."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        mock_read_config.return_value = config
        album_0_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][0])
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        sync_photos.sync_photos(config=config, photos=mock_service.photos)

        os.remove(
            os.path.join(
                album_1_path,
                "IMG_3148__medium__QVZ4My9WS2tiV1BkTmJXdzY4bXJXelN1ZW1YZw==.JPG",
            ),
        )
        # Download missing file
        with self.assertLogs() as captured:
            result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
            self.assertIsInstance(result, tuple)
            self.assertTrue(len(captured.records) > 0)
            self.assertIsNotNone(
                next(
                    (
                        s
                        for s in captured[1]
                        if "album-1/IMG_3148__medium__QVZ4My9WS2tiV1BkTmJXdzY4bXJXelN1ZW1YZw==.JPG ..." in s
                    ),
                    None,
                ),
            )
        self.assertTrue(os.path.isdir(album_0_path))
        self.assertTrue(os.path.isdir(album_1_path))
        self.assertTrue(len(os.listdir(album_0_path)) > 0)
        self.assertTrue(len(os.listdir(album_1_path)) > 0)

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_download_changed_photo(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Test if changed photo downloads successfully."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        mock_read_config.return_value = config
        album_0_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][0])
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        sync_photos.sync_photos(config=config, photos=mock_service.photos)
        # Download changed file
        os.remove(
            os.path.join(
                album_1_path,
                "IMG_3148__medium__QVZ4My9WS2tiV1BkTmJXdzY4bXJXelN1ZW1YZw==.JPG",
            ),
        )
        shutil.copyfile(
            os.path.join(DATA_DIR, "thumb.jpeg"),
            os.path.join(album_1_path, "IMG_3148.JPG"),
        )
        with self.assertLogs() as captured:
            result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
            self.assertIsInstance(result, tuple)
            self.assertTrue(len(captured.records) > 0)
            self.assertIsNotNone(
                next(
                    (
                        s
                        for s in captured[1]
                        if "album-1/IMG_3148__medium__QVZ4My9WS2tiV1BkTmJXdzY4bXJXelN1ZW1YZw==.JPG ..." in s
                    ),
                    None,
                ),
            )
        self.assertTrue(os.path.isdir(album_0_path))
        self.assertTrue(os.path.isdir(album_1_path))
        self.assertTrue(len(os.listdir(album_0_path)) > 0)
        self.assertTrue(len(os.listdir(album_1_path)) > 0)

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_nothing_to_download(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Test if there is nothing new to download."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        mock_read_config.return_value = config

        sync_photos.sync_photos(config=config, photos=mock_service.photos)

        # No files to download
        with self.assertLogs(logger=LOGGER, level="DEBUG") as captured:
            result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
            self.assertIsInstance(result, tuple)
            self.assertTrue(len(captured.records) > 0)
            self.assertIsNone(next((s for s in captured[1] if "Downloading /" in s), None))

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_rename_previous_original_photos(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Test for renaming of previously downloaded original photos."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        mock_read_config.return_value = config
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        sync_photos.sync_photos(config=config, photos=mock_service.photos)

        # Rename previous original files - upgrade to newer version
        os.rename(
            os.path.join(
                album_1_path,
                "IMG_3148__original__QVZ4My9WS2tiV1BkTmJXdzY4bXJXelN1ZW1YZw==.JPG",
            ),
            os.path.join(album_1_path, "IMG_3148.JPG"),
        )

        with self.assertLogs(logger=LOGGER, level="DEBUG") as captured:
            result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
            self.assertIsInstance(result, tuple)
            self.assertTrue(len(captured.records) > 0)
            self.assertIsNone(next((s for s in captured[1] if "Downloading /" in s), None))

        self.assertFalse(os.path.exists(os.path.join(album_1_path, "IMG_3148.JPG")))

        # Rename previous __original files - upgrade to newer version
        os.rename(
            os.path.join(
                album_1_path,
                "IMG_3148__original__QVZ4My9WS2tiV1BkTmJXdzY4bXJXelN1ZW1YZw==.JPG",
            ),
            os.path.join(album_1_path, "IMG_3148__original.JPG"),
        )

        with self.assertLogs(logger=LOGGER, level="DEBUG") as captured:
            result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
            self.assertIsInstance(result, tuple)
            self.assertTrue(len(captured.records) > 0)
            self.assertIsNone(next((s for s in captured[1] if "Downloading /" in s), None))

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_rename_original_photos_obsolete_false(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Test for renaming of previously downloaded original photos."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["remove_obsolete"] = False
        mock_read_config.return_value = config
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        sync_photos.sync_photos(config=config, photos=mock_service.photos)

        # Rename previous original files - upgrade to newer version
        os.rename(
            os.path.join(
                album_1_path,
                "IMG_3148__original__QVZ4My9WS2tiV1BkTmJXdzY4bXJXelN1ZW1YZw==.JPG",
            ),
            os.path.join(album_1_path, "delete_me.JPG"),
        )

        sync_photos.sync_photos(config=config, photos=mock_service.photos)

        self.assertTrue(os.path.exists(os.path.join(album_1_path, "delete_me.JPG")))

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_rename_original_photos_obsolete_true(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Test for renaming of previously downloaded original photos."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["remove_obsolete"] = True
        mock_read_config.return_value = config
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        sync_photos.sync_photos(config=config, photos=mock_service.photos)

        # Rename previous original files - upgrade to newer version
        os.rename(
            os.path.join(
                album_1_path,
                "IMG_3148__original__QVZ4My9WS2tiV1BkTmJXdzY4bXJXelN1ZW1YZw==.JPG",
            ),
            os.path.join(album_1_path, "delete_me.JPG"),
        )

        sync_photos.sync_photos(config=config, photos=mock_service.photos)

        self.assertFalse(os.path.exists(os.path.join(album_1_path, "delete_me.JPG")))

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_remove_obsolete_preserves_mount_marker(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Mount marker must survive remove_obsolete cleanup (issue #508)."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["remove_obsolete"] = True
        config.setdefault("app", {})["mount_marker_filename"] = ".backup_sentinel"
        mock_read_config.return_value = config

        # Create the mount marker file before sync
        marker_path = os.path.join(self.destination_path, ".backup_sentinel")
        with open(marker_path, "w") as f:
            f.write("sentinel")

        sync_photos.sync_photos(config=config, photos=mock_service.photos)

        # Marker must still exist after sync with remove_obsolete
        self.assertTrue(
            os.path.exists(marker_path),
            "Mount marker .backup_sentinel was deleted by remove_obsolete",
        )

    def test_remove_obsolete_none_destination_path(self):
        """Test for destination path as None."""
        self.assertTrue(len(sync_photos.remove_obsolete(destination_path=None, files=set())) == 0)

    def test_remove_obsolete_none_files(self):
        """Test for files as None."""
        obsolete_path = os.path.join(self.destination_path, "obsolete")
        self.assertTrue(len(sync_photos.remove_obsolete(destination_path=obsolete_path, files=None)) == 0)

    def test_remove_obsolete_leaves_excluded_dirs(self):
        """The legacy wrapper passes exclude_dirs on, so it never enters an excluded folder."""
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        albums = os.path.join(root, "Shared Albums")
        os.makedirs(albums)
        kept = os.path.join(albums, "a.jpg")
        gone = os.path.join(root, "b.jpg")
        tracked = {os.path.join(root, f"{n}.jpg") for n in range(4)}  # keeps the one removal under the delete limit
        for path in (kept, gone, *tracked):
            Path(path).write_bytes(b"x")
        sync_photos.remove_obsolete(destination_path=root, files=tracked, exclude_dirs={albums})
        self.assertTrue(os.path.exists(kept))
        self.assertFalse(os.path.exists(gone))

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_empty_albums_list(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Test for empty albums list."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["filters"]["albums"] = []
        mock_read_config.return_value = config
        with self.assertLogs() as captured:
            result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
            self.assertIsInstance(result, tuple)
            self.assertTrue(len(captured.records) > 0)
            self.assertIsNotNone(
                next(
                    (
                        s
                        for s in captured[1]
                        if "all/IMG_3148__original__QVZ4My9WS2tiV1BkTmJXdzY4bXJXelN1ZW1YZw==.JPG ..." in s
                    ),
                    None,
                ),
            )

        self.assertTrue(os.path.isdir(os.path.join(self.destination_path, "all")))

    def test_download_photo_none_photo(self):
        """Test if download_photo has photo as None."""
        self.assertFalse(sync_photos.download_photo(None, ["original"], self.destination_path))

    def test_download_photo_none_file_size(self):
        """Test if download_photo has file size as None."""

        class MockPhoto:
            def download(self, quality, **kwargs):
                raise icloudpy.exceptions.ICloudPyAPIResponseException

        self.assertFalse(sync_photos.download_photo(MockPhoto(), None, self.destination_path))

    def test_download_photo_none_destination_path(self):
        """Test if download_photo has destination path as None."""

        class MockPhoto:
            def download(self, quality, **kwargs):
                raise icloudpy.exceptions.ICloudPyAPIResponseException

        self.assertFalse(sync_photos.download_photo(MockPhoto(), ["original"], None))

    def test_download_photo_handle_exception(self):
        """Test if exception is thrown in dowonload_photo."""

        class MockPhoto:
            def download(self, quality, **kwargs):
                raise icloudpy.exceptions.ICloudPyAPIResponseException

        self.assertFalse(sync_photos.download_photo(MockPhoto(), ["original"], self.destination_path))

    def test_sync_album_none_album(self):
        """Test if album is None."""
        self.assertIsNone(sync_photos.sync_album(None, self.destination_path, ["original"]))

    def test_sync_album_none_destination_path(self):
        """Test if destination path is None."""
        self.assertIsNone(sync_photos.sync_album({}, None, ["original"]))

    def test_sync_album_none_file_sizes(self):
        """Test if file size is None."""
        self.assertIsNone(sync_photos.sync_album({}, self.destination_path, None))

    def test_missing_medium_photo_size(self):
        """Test if medium photo size is missing."""

        class MockPhoto:
            @property
            def id(self):
                return "some-random-id"

            @property
            def filename(self):
                return "filename.JPG"

            @property
            def versions(self):
                return {"original": "exists"}

        self.assertFalse(
            sync_photos.process_photo(
                photo=MockPhoto(),
                file_size="medium",
                destination_path=self.destination_path,
                files=None,
                folder_format=None,
            ),
        )

    def test_missing_thumb_photo_sizes(self):
        """Test if thumbnail size is missing."""

        class MockPhoto:
            @property
            def id(self):
                return "some-random-id"

            @property
            def filename(self):
                return "filename.JPG"

            @property
            def versions(self):
                return {"original": "exists"}

        self.assertFalse(
            sync_photos.process_photo(
                photo=MockPhoto(),
                file_size="thumb",
                destination_path=self.destination_path,
                files=None,
                folder_format=None,
            ),
        )

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_photo_wanted_extensions_jpg(self, mock_read_config, mock_service, mock_get_username, mock_get_password):
        """Test for JPG extension filter."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["filters"]["extensions"] = ["JpG"]
        mock_read_config.return_value = config
        # Sync original photos
        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
        self.assertIsInstance(result, tuple)
        album_0_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][0])
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        self.assertTrue(os.path.isdir(album_0_path))
        self.assertTrue(os.path.isdir(album_1_path))
        self.assertTrue(len(os.listdir(album_0_path)) > 1)
        self.assertTrue(len(os.listdir(album_1_path)) > 0)

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_photo_wanted_extensions_png(self, mock_read_config, mock_service, mock_get_username, mock_get_password):
        """Test for PNG extension filter."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["filters"]["extensions"] = ["PnG"]
        mock_read_config.return_value = config
        # Sync original photos
        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
        self.assertIsInstance(result, tuple)
        album_0_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][0])
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        self.assertTrue(os.path.isdir(album_0_path))
        self.assertTrue(os.path.isdir(album_1_path))
        self.assertTrue(len(os.listdir(album_0_path)) == 1)
        self.assertTrue(len(os.listdir(album_1_path)) == 0)

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_photo_download_with_shared_libraries(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Test for downloading photos from shared libraries."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        del config["photos"]["filters"]["albums"]
        # delete libraries from config
        del config["photos"]["filters"]["libraries"]
        mock_read_config.return_value = config
        # Sync original photos
        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
        self.assertIsInstance(result, tuple)
        all_path = os.path.join(self.destination_path, "all")
        self.assertTrue(os.path.isdir(all_path))
        # Check for PrimarySync photo
        self.assertTrue(len(glob.glob(os.path.join(all_path, "IMG_3148*.JPG"))) > 0)
        # Check for shared photo
        self.assertTrue(len(glob.glob(os.path.join(all_path, "IMG_5513*.HEIC"))) > 0)

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_all_albums_filtered_missing_primary_sync(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """Test for successful original photo size download."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        del config["photos"]["filters"]["libraries"]
        config["photos"]["filters"]["albums"] += ["Favorites"]
        mock_read_config.return_value = config
        # Sync original photos
        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
        self.assertIsInstance(result, tuple)
        album_0_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][0])
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        album_2_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][2])
        self.assertTrue(os.path.isdir(album_0_path))
        self.assertTrue(os.path.isdir(album_1_path))
        self.assertTrue(os.path.isdir(album_2_path))

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_missing_album_is_skipped_and_its_files_are_kept(
        self,
        mock_read_config,
        mock_service,
        mock_get_username,
        mock_get_password,
    ):
        """An album Apple does not list skips only itself, and cleanup keeps what was saved from it."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["remove_obsolete"] = True
        config["photos"]["filters"]["libraries"] = ["PrimarySync"]
        existing_album = config["photos"]["filters"]["albums"][0]
        config["photos"]["filters"]["albums"] = ["Renamed album", existing_album]
        mock_read_config.return_value = config
        saved = os.path.join(self.destination_path, "Renamed album", "saved.jpg")
        os.makedirs(os.path.dirname(saved))
        with open(saved, "wb") as f:
            f.write(b"photo")

        with self.assertLogs(level="WARNING") as logs:
            sync_photos.sync_photos(config=config, photos=mock_service.photos)

        self.assertTrue(any("Album Renamed album not found in PrimarySync" in line for line in logs.output))
        self.assertIn("could not be fully verified this run", "\n".join(logs.output))
        self.assertTrue(os.listdir(os.path.join(self.destination_path, existing_album)))
        self.assertTrue(os.path.isfile(saved))

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_get_name_and_extension(self, mock_read_config, mock_service, mock_get_username, mock_get_password):
        """Test for successful original_alt photo size download."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["filters"]["file_sizes"] = ["original_alt"]
        mock_read_config.return_value = config
        # Sync original photos
        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
        self.assertIsInstance(result, tuple)
        album_0_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][0])
        album_1_path = os.path.join(self.destination_path, config["photos"]["filters"]["albums"][1])
        self.assertTrue(os.path.isdir(album_0_path))
        self.assertTrue(os.path.isdir(album_1_path))

    @patch(target="sys.stderr", new_callable=StringIO)
    def test_get_name_and_extension_warning(self, mock_stdout):
        """Test warning generation for invalid original_alt extension."""

        class MockPhoto:
            filename = "mock_filename.xed"
            versions = {"original_alt": {"type": "invalid"}}

        name, extension = sync_photos.get_name_and_extension(photo=MockPhoto(), file_size="original_alt")
        self.assertEqual(name, "mock_filename")
        self.assertEqual(extension, "xed")

    def test_get_max_threads_photos(self):
        """Test that get_max_threads returns reasonable values for photos."""
        config = read_config(config_path=tests.CONFIG_PATH)
        max_threads = sync_photos.get_max_threads(config)
        self.assertIsInstance(max_threads, int)
        self.assertGreater(max_threads, 0)
        self.assertLessEqual(max_threads, 8)

    def test_collect_photo_for_download_valid_photo(self):
        """Test collecting photo for download - valid photo."""
        files = set()

        # Create a mock photo with minimal required attributes
        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}  # Add size field
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()

        download_info = sync_photos.collect_photo_for_download(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            files=files,
            folder_format=None,
        )

        self.assertIsNotNone(download_info)
        self.assertEqual(download_info["photo"], photo)
        self.assertEqual(download_info["file_size"], "original")
        self.assertTrue(download_info["photo_path"].endswith(".jpg"))
        # Collection no longer claims ownership: the path is added to ``files``
        # only after the write verifies, so cleanup cannot protect a file that
        # was never written.
        self.assertEqual(len(files), 0)

    def test_collect_photo_for_download_missing_version(self):
        """Test collecting photo for download - missing file size version."""
        files = set()

        # Create a mock photo with minimal required attributes
        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}  # Only has original, not nonexistent_size
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()

        download_info = sync_photos.collect_photo_for_download(
            photo=photo,
            file_size="nonexistent_size",  # This size doesn't exist
            destination_path=self.destination_path,
            files=files,
            folder_format=None,
        )

        self.assertIsNone(download_info)

    def test_collect_photo_for_download_existing_photo(self):
        """Test collecting photo for download - photo already exists."""
        files = set()

        # Create a mock photo with minimal required attributes
        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}  # Add size field
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()

        # Create the photo file first to simulate existing file
        photo_path = sync_photos.generate_file_name(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            folder_format=None,
        )
        os.makedirs(os.path.dirname(photo_path), exist_ok=True)
        with open(photo_path, "wb") as f:
            f.write(b"A" * 1000)  # Write same content size as mock

        # Set modification time to match photo
        local_modified_time = photo.added_date.replace(tzinfo=UTC).timestamp()
        os.utime(photo_path, (local_modified_time, local_modified_time))

        download_info = sync_photos.collect_photo_for_download(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            files=files,
            folder_format=None,
        )

        self.assertIsNone(download_info)  # Should be None since photo exists

    def test_download_photo_task_success(self):
        """Test successful photo download task."""

        # Create a mock photo with minimal required attributes and download method
        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": len(b"fake photo data")}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

            def download(self, file_size, **kwargs):
                # Return a mock response with raw attribute
                class MockResponse:
                    def __init__(self):
                        import io

                        self.raw = io.BytesIO(b"fake photo data")

                return MockResponse()

        photo = MockPhoto()
        photo_path = sync_photos.generate_file_name(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            folder_format=None,
        )

        download_info = {
            "photo": photo,
            "file_size": "original",
            "photo_path": photo_path,
        }

        result = sync_photos.download_photo_task(download_info)
        self.assertTrue(result)
        self.assertTrue(os.path.exists(photo_path))

    def test_download_photo_task_failure(self):
        """Test failed photo download task."""
        download_info = {
            "photo": None,  # Invalid photo
            "file_size": "original",
            "photo_path": "/invalid/path/photo.jpg",
        }

        result = sync_photos.download_photo_task(download_info)
        self.assertFalse(result)

    @patch("src.photo_download_manager.get_max_threads_for_download")
    def test_sync_album_parallel_downloads(self, mock_get_max_threads):
        """Test sync_album with parallel downloads."""
        mock_get_max_threads.return_value = 2  # Use smaller thread pool for testing

        album = self.service.photos.albums["All Photos"]
        config = read_config(config_path=tests.CONFIG_PATH)

        result = sync_photos.sync_album(
            album=album,
            destination_path=self.destination_path,
            file_sizes=["original"],
            extensions=None,
            files=set(),
            folder_format=None,
            config=config,
        )

        self.assertTrue(result)
        mock_get_max_threads.assert_called()

        # Verify some photos were processed
        self.assertTrue(os.path.exists(self.destination_path))
        downloaded_files = list(Path(self.destination_path).glob("**/*.JPG"))
        self.assertGreater(len(downloaded_files), 0)

    def test_thread_safe_photo_file_operations(self):
        """Test that photo file set operations are thread-safe."""
        import threading
        import time

        from src.photo_download_manager import files_lock

        files = set()
        results = []

        def add_photo_files(start_num, count):
            for i in range(start_num, start_num + count):
                with files_lock:
                    files.add(f"photo_{i}.jpg")
                    # Capture the length inside the lock for thread safety
                    results.append(len(files))
                time.sleep(0.001)  # Small delay to increase chance of race conditions

        # Create multiple threads that add files concurrently
        threads = []
        thread_count = 3
        files_per_thread = 5
        for i in range(thread_count):
            thread = threading.Thread(target=add_photo_files, args=(i * files_per_thread, files_per_thread))
            threads.append(thread)
            thread.start()

        # Wait for all threads to complete
        for thread in threads:
            thread.join()

        # Verify all files were added correctly
        expected_total = thread_count * files_per_thread
        self.assertEqual(len(files), expected_total)  # 3 threads × 5 files each

        # Verify all expected files are present
        for i in range(expected_total):
            self.assertIn(f"photo_{i}.jpg", files)

    @patch("src.photo_download_manager.execute_download_task")
    @patch("src.photo_download_manager.collect_download_task")
    def test_process_photo_with_none_files(self, mock_collect_task, mock_execute_task):
        """Test process_photo function with None files parameter."""
        from src.photo_download_manager import DownloadTaskInfo

        # Create a mock photo with minimal required attributes
        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()

        # Mock successful task
        mock_task = DownloadTaskInfo(photo, "original", "test_path.jpg")
        mock_collect_task.return_value = mock_task
        mock_execute_task.return_value = True

        # This tests the process_photo function with files=None
        result = sync_photos.process_photo(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            files=None,  # This triggers files=None behavior
            folder_format=None,
        )

        # Should return True even with None files
        self.assertTrue(result)

    @patch("src.photo_download_manager.execute_download_task")
    @patch("src.photo_download_manager.collect_download_task")
    def test_process_photo_old_function(self, mock_collect_task, mock_execute_task):
        """Test the old process_photo function for coverage."""
        from src.photo_download_manager import DownloadTaskInfo

        # Create a mock photo with minimal required attributes
        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()
        files = set()

        # Mock successful task
        mock_task = DownloadTaskInfo(photo, "original", "test_path.jpg")
        mock_collect_task.return_value = mock_task
        mock_execute_task.return_value = True

        # This tests the process_photo function
        result = sync_photos.process_photo(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            files=files,
            folder_format=None,
        )

        # Should return True and the files set should be handled by collect_download_task
        self.assertTrue(result)
        mock_collect_task.assert_called_once()
        mock_execute_task.assert_called_once_with(mock_task)

    def test_download_photo_task_exception(self):
        """Test download_photo_task with exception handling."""
        # Create a mock download task that will cause an exception
        download_task = {
            "photo": None,  # This will cause an exception
            "file_size": "original",
            "photo_path": "/some/path/photo.jpg",
        }

        result = sync_photos.download_photo_task(download_task)
        self.assertFalse(result)  # Should return False on exception

    def test_sync_album_with_download_exceptions(self):
        """Test sync_album with download tasks that raise exceptions."""
        from unittest.mock import patch

        # Mock a situation where execute_parallel_downloads raises an exception
        with patch("src.album_sync_orchestrator.execute_parallel_downloads") as mock_execute:
            mock_execute.side_effect = RuntimeError("Photo download failed")

            album = self.service.photos.albums["All Photos"]
            config = read_config(config_path=tests.CONFIG_PATH)

            # The exception should be raised since sync_album doesn't handle it
            with self.assertRaises(RuntimeError):
                sync_photos.sync_album(
                    album=album,
                    destination_path=self.destination_path,
                    file_sizes=["original"],
                    extensions=None,
                    files=set(),
                    folder_format=None,
                    config=config,
                )

            # Verify the exception handler was triggered
            mock_execute.assert_called()

    def test_collect_photo_download_tasks_skips_photo_with_invalid_base64(self):
        """Test that photos with invalid base64-encoded filenames are skipped gracefully.

        Regression test for: binascii.Error: Invalid base64-encoded string:
        number of data characters (25) cannot be 1 more than a multiple of 4
        """
        import binascii

        from src.album_sync_orchestrator import _collect_photo_download_tasks

        class MockBadPhoto:
            """Intentionally attribute-free; the patched collect_download_task raises binascii.Error for it."""

        class MockGoodPhoto:
            def __init__(self):
                import datetime

                self.filename = "good_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "good_photo_id"

        class MockAlbum:
            def __iter__(self):
                return iter([MockBadPhoto(), MockGoodPhoto()])

        album = MockAlbum()

        # Simulate collect_download_task raising binascii.Error for the bad photo
        # (as icloudpy does when photo.versions triggers filename base64 decoding)
        error_msg = (
            "Invalid base64-encoded string: number of data characters "
            "(25) cannot be 1 more than a multiple of 4"
        )

        def collect_side_effect(photo, *args, **kwargs):
            if isinstance(photo, MockBadPhoto):
                raise binascii.Error(error_msg)
            return None  # Good photo already exists, skip

        with patch("src.album_sync_orchestrator.collect_download_task",
                   side_effect=collect_side_effect) as mock_collect:
            with self.assertLogs("root", level="WARNING") as log_ctx:
                tasks = []
                for photo in album:
                    tasks.extend(
                        _collect_photo_download_tasks(
                            photo,
                            self.destination_path,
                            ["original"],
                            None,
                            set(),
                            None,
                            None,
                        ),
                    )

        # The bad photo should be skipped; no tasks should be collected
        self.assertEqual(tasks, [])
        # Both photos were attempted
        self.assertEqual(mock_collect.call_count, 2)
        # A warning should have been logged for the bad photo
        self.assertTrue(any(error_msg in msg for msg in log_ctx.output))

    def test_collect_photo_download_tasks_id_also_raises(self):
        """Test _collect_photo_download_tasks when photo.id also raises (unknown id fallback)."""
        import binascii

        from src.album_sync_orchestrator import _collect_photo_download_tasks

        class MockBadPhotoNoId:
            """Photo where both collect_download_task and .id raise."""

        error_msg = "bad base64"

        def collect_side_effect(photo, *args, **kwargs):
            raise binascii.Error(error_msg)

        with patch("src.album_sync_orchestrator.collect_download_task",
                   side_effect=collect_side_effect):
            with self.assertLogs("root", level="WARNING") as log_ctx:
                tasks = _collect_photo_download_tasks(
                    photo=MockBadPhotoNoId(),
                    destination_path=self.destination_path,
                    file_sizes=["original"],
                    extensions=None,
                    files=set(),
                    folder_format=None,
                    hardlink_registry=None,
                )

        self.assertEqual(tasks, [])
        # Warning should mention <unknown> since photo.id raises
        self.assertTrue(any("<unknown>" in msg for msg in log_ctx.output))

    @patch("src.album_sync_orchestrator.execute_parallel_downloads")
    def test_sync_album_download_returns_false(self, mock_execute_downloads):
        """Test sync_album when download tasks return False."""
        # Mock to return (0, 1) indicating 0 successful, 1 failed
        mock_execute_downloads.return_value = (0, 1)

        album = self.service.photos.albums["All Photos"]
        config = read_config(config_path=tests.CONFIG_PATH)

        result = sync_photos.sync_album(
            album=album,
            destination_path=self.destination_path,
            file_sizes=["original"],
            extensions=None,
            files=set(),
            folder_format=None,
            config=config,
        )

        # Should complete successfully even when downloads fail
        self.assertTrue(result)
        mock_execute_downloads.assert_called()

    def test_parallel_vs_sequential_photo_performance(self):
        """Test and verify parallel photo downloads provide performance improvement."""
        import time
        from unittest.mock import patch

        # Create mock download tasks that simulate time-consuming photo downloads
        def mock_slow_photo_download(download_task):
            time.sleep(0.01)  # Simulate 10ms download time
            return True

        # Create a mock album with multiple photos
        album = self.service.photos.albums["All Photos"]
        config = read_config(config_path=tests.CONFIG_PATH)

        # Test sequential downloads (max_threads=1)
        with (
            patch("src.config_parser.get_app_max_threads", return_value=1),
            patch("src.sync_photos.download_photo_task", side_effect=mock_slow_photo_download),
        ):
            start_time = time.time()
            sync_photos.sync_album(
                album=album,
                destination_path=self.destination_path,
                file_sizes=["original"],
                extensions=None,
                files=set(),
                folder_format=None,
                config=config,
            )
            sequential_time = time.time() - start_time

        # Test parallel downloads (max_threads=4)
        with (
            patch("src.config_parser.get_app_max_threads", return_value=4),
            patch("src.sync_photos.download_photo_task", side_effect=mock_slow_photo_download),
        ):
            start_time = time.time()
            sync_photos.sync_album(
                album=album,
                destination_path=self.destination_path,
                file_sizes=["original"],
                extensions=None,
                files=set(),
                folder_format=None,
                config=config,
            )
            parallel_time = time.time() - start_time

        # Verify parallel downloads are faster (with some tolerance for test variance)
        # Parallel should be at least 10% faster than sequential (lenient for CI)
        improvement_ratio = sequential_time / parallel_time if parallel_time > 0 else 1.0

        # Log the performance improvement for verification
        print("\nPhoto Performance Test Results:")
        print(f"Sequential time: {sequential_time:.3f}s")
        print(f"Parallel time: {parallel_time:.3f}s")
        print(f"Performance improvement: {improvement_ratio:.2f}x faster")

        # Only assert if we have meaningful timing data
        if sequential_time > 0.001 and parallel_time > 0.001:
            self.assertGreaterEqual(
                improvement_ratio,
                0.9,  # Very lenient - just verify it's not significantly slower
                f"Parallel photo downloads ({parallel_time:.3f}s) should not be significantly slower than sequential ({sequential_time:.3f}s)",
            )

    @patch("src.photo_download_manager.execute_download_task")
    @patch("src.photo_download_manager.collect_download_task")
    def test_process_photo_success_path(self, mock_collect_task, mock_execute_task):
        """Test process_photo successful execution."""
        # Configure mocks: collect succeeds, execute succeeds
        from src.photo_download_manager import DownloadTaskInfo

        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": "1000"}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()
        files = set()

        # Mock collect_download_task to return a task
        mock_task = DownloadTaskInfo(photo, "original", "test_path.jpg")
        mock_collect_task.return_value = mock_task
        mock_execute_task.return_value = True

        # Call process_photo which should return True
        result = sync_photos.process_photo(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            files=files,
            folder_format=None,
        )

        # Should return True for successful processing
        self.assertTrue(result)
        mock_collect_task.assert_called_once()
        mock_execute_task.assert_called_once_with(mock_task)

    @patch("src.photo_download_manager.collect_download_task")
    def test_process_photo_photo_exists(self, mock_collect_task):
        """Test process_photo when photo already exists to cover line 175."""
        # Mock collect_download_task to return None (photo exists)
        mock_collect_task.return_value = None

        # Create a mock photo with minimal required attributes
        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": "1000"}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()
        files = set()

        # Call process_photo which should return False (line 175)
        result = sync_photos.process_photo(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            files=files,
            folder_format=None,
        )

        # Should return False since collect_download_task returns None (photo exists)
        self.assertFalse(result)

    @patch("src.sync_photos.download_photo")
    def test_download_photo_task_exception_handling(self, mock_download_photo):
        """Test download_photo_task exception handling to cover lines 221-223."""
        # Configure mock to raise an exception
        mock_download_photo.side_effect = Exception("Test photo download error")

        # Create a mock photo with minimal required attributes
        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": "1000"}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()
        photo_path = os.path.join(self.destination_path, "test_photo.jpg")

        task_info = {
            "photo": photo,
            "file_size": "original",
            "photo_path": photo_path,
            "files": set(),
        }

        # Call download_photo_task which should catch the exception and return False
        result = sync_photos.download_photo_task(task_info)

        # Should return False due to exception
        self.assertFalse(result)
        mock_download_photo.assert_called_once()

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_sync_photos_hardlinks(self, mock_read_config, mock_service, mock_get_username, mock_get_password):
        """Test for successful hard link creation for duplicate photos with parallel downloads."""
        mock_service = self.service
        config = self.config.copy()
        config["photos"]["destination"] = self.destination_path
        config["photos"]["filters"]["libraries"] = ["PrimarySync"]
        config["photos"]["all_albums"] = True
        config["photos"]["use_hardlinks"] = True
        # Remove album filters to sync all albums
        config["photos"]["filters"]["albums"] = None
        mock_read_config.return_value = config

        # Sync photos with hard links enabled
        result = sync_photos.sync_photos(config=config, photos=mock_service.photos)
        self.assertIsInstance(result, tuple)

        # Check if "All Photos" directory exists
        all_photos_path = os.path.join(self.destination_path, "All Photos")
        self.assertTrue(os.path.isdir(all_photos_path))

        # Check if other album directories exist
        album_1_path = os.path.join(self.destination_path, "album-1")
        album_2_path = os.path.join(self.destination_path, "album 2")
        self.assertTrue(os.path.isdir(album_1_path))
        self.assertTrue(os.path.isdir(album_2_path))

        # Find a file that should be duplicated across albums
        duplicate_files = glob.glob(f"{self.destination_path}/**/IMG_3328*original*", recursive=True)
        self.assertGreater(len(duplicate_files), 1, "Should have duplicate files across albums")

        # Check that all duplicate files have the same inode (hard linked)
        inodes = set()
        link_counts = set()
        for file_path in duplicate_files:
            file_stat = os.stat(file_path)
            inodes.add(file_stat.st_ino)
            link_counts.add(file_stat.st_nlink)

        # All files should have the same inode (hard linked)
        self.assertEqual(len(inodes), 1, "All duplicate files should share the same inode")

        # All files should have the same link count
        self.assertEqual(len(link_counts), 1, "All duplicate files should have the same link count")

        # Link count should equal the number of duplicate files
        expected_link_count = len(duplicate_files)
        actual_link_count = list(link_counts)[0]
        self.assertEqual(
            actual_link_count,
            expected_link_count,
            f"Link count should be {expected_link_count}, got {actual_link_count}",
        )

        LOGGER.info(f"Hard link test passed: {len(duplicate_files)} files share 1 inode, saving storage space")

    def test_create_hardlink_failure(self):
        """Test create_hardlink function when it fails."""
        from src.sync_photos import create_hardlink

        # Test with invalid source path (should fail)
        result = create_hardlink("/nonexistent/source.jpg", "/tmp/dest.jpg")  # nosec B108 -- never created: the source does not exist
        self.assertFalse(result)

    def test_collect_photo_with_hardlink_source(self):
        """Test collect_photo_for_download with hardlink registry."""
        from src.sync_photos import collect_photo_for_download

        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()
        files = set()

        # Create a source file for hardlink
        source_path = os.path.join(self.destination_path, "source_photo.jpg")
        os.makedirs(os.path.dirname(source_path), exist_ok=True)
        with open(source_path, "wb") as f:
            f.write(b"test photo data")

        # Create hardlink registry with existing source
        hardlink_registry = {"test_photo_id_original": source_path}

        download_info = collect_photo_for_download(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            files=files,
            folder_format=None,
            hardlink_registry=hardlink_registry,
        )

        # Should return download info with hardlink_source set
        self.assertIsNotNone(download_info)
        self.assertEqual(download_info["hardlink_source"], source_path)
        self.assertEqual(download_info["hardlink_registry"], hardlink_registry)

    def test_download_photo_task_with_hardlink_success(self):
        """Test download_photo_task with successful hardlink creation."""
        from src.sync_photos import download_photo_task

        # Create a source file for hardlink
        source_path = os.path.join(self.destination_path, "source_photo.jpg")
        os.makedirs(os.path.dirname(source_path), exist_ok=True)
        with open(source_path, "wb") as f:
            f.write(b"test photo data")

        # Create destination path
        dest_path = os.path.join(self.destination_path, "dest_photo.jpg")

        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()
        hardlink_registry = {}

        download_info = {
            "photo": photo,
            "file_size": "original",
            "photo_path": dest_path,
            "hardlink_source": source_path,
            "hardlink_registry": hardlink_registry,
        }

        result = download_photo_task(download_info)

        # Should succeed via hardlink
        self.assertTrue(result)
        self.assertTrue(os.path.exists(dest_path))

        # Verify it's a hardlink (same inode)
        self.assertEqual(os.stat(source_path).st_ino, os.stat(dest_path).st_ino)

    def test_download_photo_task_hardlink_fallback_to_download(self):
        """Test download_photo_task falls back to download when hardlink fails."""
        from src.sync_photos import download_photo_task

        # Use invalid source path to force hardlink failure
        source_path = "/nonexistent/source_photo.jpg"
        dest_path = os.path.join(self.destination_path, "dest_photo.jpg")

        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": len(b"fake photo data")}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

            def download(self, file_size, **kwargs):
                # Return a mock response with raw attribute
                class MockResponse:
                    def __init__(self):
                        import io

                        self.raw = io.BytesIO(b"fake photo data")

                return MockResponse()

        photo = MockPhoto()
        hardlink_registry = {}

        download_info = {
            "photo": photo,
            "file_size": "original",
            "photo_path": dest_path,
            "hardlink_source": source_path,  # Invalid source
            "hardlink_registry": hardlink_registry,
        }

        result = download_photo_task(download_info)

        # Should succeed via download fallback
        self.assertTrue(result)
        self.assertTrue(os.path.exists(dest_path))

        # Verify file was downloaded (not hardlinked)
        with open(dest_path, "rb") as f:
            content = f.read()
            self.assertEqual(content, b"fake photo data")

    @patch("src.photo_download_manager.execute_download_task")
    @patch("src.photo_download_manager.collect_download_task")
    def test_process_photo_hardlink_success(self, mock_collect_task, mock_execute_task):
        """Test process_photo with successful hardlink creation."""
        from src.photo_download_manager import DownloadTaskInfo

        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()
        files = set()

        # Create source file for hardlink
        source_path = os.path.join(self.destination_path, "source_photo.jpg")
        os.makedirs(os.path.dirname(source_path), exist_ok=True)
        with open(source_path, "wb") as f:
            f.write(b"test photo data")

        hardlink_registry = {"test_photo_id_original": source_path}

        # Mock task with hardlink source
        mock_task = DownloadTaskInfo(photo, "original", "test_path.jpg", hardlink_source=source_path)
        mock_collect_task.return_value = mock_task
        mock_execute_task.return_value = True

        result = sync_photos.process_photo(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            files=files,
            folder_format=None,
            hardlink_registry=hardlink_registry,
        )

        # Should succeed via hardlink
        self.assertTrue(result)
        mock_collect_task.assert_called_once()
        mock_execute_task.assert_called_once_with(mock_task)

    @patch("src.photo_download_manager.execute_download_task")
    @patch("src.photo_download_manager.collect_download_task")
    def test_process_photo_hardlink_failure_fallback(self, mock_collect_task, mock_execute_task):
        """Test process_photo fallback to download when hardlink fails."""
        from src.photo_download_manager import DownloadTaskInfo

        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()
        files = set()

        # Create source file for hardlink
        source_path = os.path.join(self.destination_path, "source_photo.jpg")
        hardlink_registry = {"test_photo_id_original": source_path}

        # Mock task with hardlink source that will fail but download will succeed
        mock_task = DownloadTaskInfo(photo, "original", "test_path.jpg", hardlink_source=source_path)
        mock_collect_task.return_value = mock_task
        mock_execute_task.return_value = True  # Execute succeeds after hardlink failure

        result = sync_photos.process_photo(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            files=files,
            folder_format=None,
            hardlink_registry=hardlink_registry,
        )

        # Should succeed via download fallback
        self.assertTrue(result)
        mock_collect_task.assert_called_once()
        mock_execute_task.assert_called_once_with(mock_task)

    @patch("src.photo_download_manager.execute_download_task")
    @patch("src.photo_download_manager.collect_download_task")
    def test_process_photo_with_hardlink_registry_no_existing(self, mock_collect_task, mock_execute_task):
        """Test process_photo with hardlink registry but no existing photo."""
        from src.photo_download_manager import DownloadTaskInfo

        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()
        files = set()
        hardlink_registry = {}  # Empty registry

        # Mock task with no hardlink source
        mock_task = DownloadTaskInfo(photo, "original", "test_path.jpg")
        mock_collect_task.return_value = mock_task
        mock_execute_task.return_value = True

        result = sync_photos.process_photo(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            files=files,
            folder_format=None,
            hardlink_registry=hardlink_registry,
        )

        # Should succeed via download and register the photo
        self.assertTrue(result)
        mock_collect_task.assert_called_once()
        mock_execute_task.assert_called_once_with(mock_task)
        # Verify photo was registered in legacy format
        self.assertIn("test_photo_id_original", hardlink_registry)

    @patch("src.photo_download_manager.execute_download_task")
    @patch("src.photo_download_manager.collect_download_task")
    def test_process_photo_download_fails(self, mock_collect_task, mock_execute_task):
        """Test process_photo when download_photo returns False."""
        from src.photo_download_manager import DownloadTaskInfo

        class MockPhoto:
            def __init__(self):
                import datetime

                self.filename = "test_photo.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}
                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
                self.id = "test_photo_id"

        photo = MockPhoto()
        files = set()

        # Mock task that fails to execute
        mock_task = DownloadTaskInfo(photo, "original", "test_path.jpg")
        mock_collect_task.return_value = mock_task
        mock_execute_task.return_value = False  # Download fails

        result = sync_photos.process_photo(
            photo=photo,
            file_size="original",
            destination_path=self.destination_path,
            files=files,
            folder_format=None,
            hardlink_registry=None,
        )

        # Should return False when download fails
        self.assertFalse(result)
        mock_collect_task.assert_called_once()
        mock_execute_task.assert_called_once_with(mock_task)

    def test_hardlink_registry_clear(self):
        """Test clearing the hardlink registry."""
        from src.hardlink_registry import HardlinkRegistry

        registry = HardlinkRegistry()
        registry.register_photo_path("photo1", "original", "/path/to/photo1.jpg")
        registry.register_photo_path("photo2", "medium", "/path/to/photo2.jpg")

        # Verify registry has entries
        self.assertEqual(registry.get_registry_size(), 2)

        # Clear the registry
        registry.clear()

        # Verify registry is empty
        self.assertEqual(registry.get_registry_size(), 0)

    def test_legacy_wrapper_functions(self):
        """Test the legacy wrapper functions for coverage."""

        # Test photo_wanted wrapper
        class MockPhoto:
            def __init__(self):
                self.filename = "test.jpg"

        photo = MockPhoto()
        result = sync_photos.photo_wanted(photo, [".jpg", ".png"])
        self.assertTrue(result)

        # Test generate_file_name wrapper
        photo.id = "test_id"
        import datetime

        photo.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)
        path = sync_photos.generate_file_name(photo, "original", self.destination_path, None)
        self.assertIsInstance(path, str)
        self.assertTrue(path.endswith(".jpg"))

    def test_legacy_photo_exists_wrapper(self):
        """Test the legacy photo_exists wrapper function."""

        class MockPhoto:
            def __init__(self):
                self.filename = "test.jpg"
                self.versions = {"original": {"type": "jpeg", "size": 1000}}

        photo = MockPhoto()

        # Mock the underlying function
        with patch("src.photo_file_utils.check_photo_exists") as mock_check:
            mock_check.return_value = True
            result = sync_photos.photo_exists(photo, "original", "/path/to/photo.jpg")
            self.assertTrue(result)
            mock_check.assert_called_once()

    def test_legacy_create_hardlink_wrapper(self):
        """Test the legacy create_hardlink wrapper function."""
        with patch("src.photo_file_utils.create_hardlink") as mock_create:
            mock_create.return_value = True
            result = sync_photos.create_hardlink("/source/path", "/dest/path")
            self.assertTrue(result)
            mock_create.assert_called_once_with("/source/path", "/dest/path")

    def test_sync_album_with_hardlink_registry_conversion(self):
        """Test sync_album with hardlink registry conversion."""
        album = self.service.photos.albums["All Photos"]
        config = read_config(config_path=tests.CONFIG_PATH)

        # Create legacy hardlink registry
        hardlink_registry = {
            "photo1_original": "/path/to/photo1.jpg",
            "photo2_medium": "/path/to/photo2.jpg",
            "invalid_key": "/path/to/invalid.jpg",  # Key without underscore
        }

        with patch("src.sync_photos.sync_album_photos") as mock_sync:
            mock_sync.return_value = True

            result = sync_photos.sync_album(
                album=album,
                destination_path=self.destination_path,
                file_sizes=["original"],
                extensions=None,
                files=set(),
                folder_format=None,
                hardlink_registry=hardlink_registry,
                config=config,
            )

            self.assertTrue(result)
            mock_sync.assert_called_once()

            # Verify the hardlink registry was converted and passed
            call_args = mock_sync.call_args
            converted_registry = call_args.kwargs["hardlink_registry"]
            self.assertIsNotNone(converted_registry)

    def test_sync_album_legacy_registry_update_path(self):
        """Test sync_album legacy registry update path."""
        album = self.service.photos.albums["All Photos"]
        config = read_config(config_path=tests.CONFIG_PATH)

        # Create legacy hardlink registry
        hardlink_registry = {}

        with patch("src.album_sync_orchestrator.sync_album_photos") as mock_sync:
            mock_sync.return_value = True

            result = sync_photos.sync_album(
                album=album,
                destination_path=self.destination_path,
                file_sizes=["original"],
                extensions=None,
                files=set(),
                folder_format=None,
                hardlink_registry=hardlink_registry,
                config=config,
            )

            self.assertTrue(result)

    def test_photo_download_manager_edge_cases(self):
        """Test photo download manager edge cases for coverage."""
        from src.photo_download_manager import generate_photo_path

        class MockPhoto:
            def __init__(self):
                self.filename = "test.jpg"
                self.id = "test_id"
                import datetime

                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)

        photo = MockPhoto()

        # Test generate_photo_path with existing file that needs normalization
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            # Mock os.path.isfile to simulate the normalization case (line 107)
            with patch("src.photo_download_manager.os.path.isfile") as mock_isfile:
                mock_isfile.return_value = True
                with patch("src.photo_download_manager.rename_legacy_file_if_exists") as mock_rename:
                    path = generate_photo_path(photo, "original", tmpdir, None)
                    self.assertIsInstance(path, str)
                    # Verify rename was called for the normalization case
                    self.assertTrue(mock_rename.called)

    def test_execute_download_task_exception_handling(self):
        """Test execute_download_task exception handling."""
        from src.photo_download_manager import DownloadTaskInfo, execute_download_task

        class MockPhoto:
            def __init__(self):
                self.filename = "test.jpg"
                self.id = "test_id"

        photo = MockPhoto()
        task_info = DownloadTaskInfo(photo, "original", "/invalid/path/photo.jpg")

        # Mock download_photo_from_server to raise an exception
        with patch("src.photo_download_manager.download_photo_from_server") as mock_download:
            mock_download.side_effect = Exception("Download failed")

            result = execute_download_task(task_info)
            self.assertFalse(result)

    def test_execute_parallel_downloads_empty_tasks(self):
        """Test execute_parallel_downloads with empty task list."""
        from src.photo_download_manager import execute_parallel_downloads

        config = {"app": {"max_threads": 4}}
        successful, failed = execute_parallel_downloads([], config)

        self.assertEqual(successful, 0)
        self.assertEqual(failed, 0)

    def test_execute_parallel_downloads_exception_handling(self):
        """Test execute_parallel_downloads with future exceptions."""
        from concurrent.futures import Future

        from src.photo_download_manager import DownloadTaskInfo, execute_parallel_downloads

        class MockPhoto:
            def __init__(self):
                self.filename = "test.jpg"
                self.id = "test_id"

        photo = MockPhoto()
        task_info = DownloadTaskInfo(photo, "original", "/test/path/photo.jpg")

        config = {"app": {"max_threads": 1}}

        # Mock ThreadPoolExecutor to return a future that raises an exception
        with patch("src.photo_download_manager.ThreadPoolExecutor") as mock_executor_class:
            mock_executor = mock_executor_class.return_value.__enter__.return_value

            # Create a mock future that raises an exception
            mock_future = Future()
            mock_future.set_exception(Exception("Future exception"))

            mock_executor.submit.return_value = mock_future

            successful, failed = execute_parallel_downloads([task_info], config)

            # Should handle the exception and count as failed
            self.assertEqual(successful, 0)
            self.assertEqual(failed, 1)

    def test_rename_legacy_file_if_exists(self):
        """Test rename_legacy_file_if_exists function."""
        import tempfile

        from src.photo_file_utils import rename_legacy_file_if_exists

        with tempfile.TemporaryDirectory() as tmpdir:
            old_path = os.path.join(tmpdir, "old_file.jpg")
            new_path = os.path.join(tmpdir, "new_file.jpg")

            # Create the old file
            with open(old_path, "w") as f:
                f.write("test content")

            # Rename it
            rename_legacy_file_if_exists(old_path, new_path)

            # Verify old file is gone and new file exists
            self.assertFalse(os.path.exists(old_path))
            self.assertTrue(os.path.exists(new_path))

            # Test with non-existent file (should not raise exception)
            rename_legacy_file_if_exists("/non/existent/file.jpg", "/another/path.jpg")

    def test_download_photo_from_server_object_not_found_exception(self):
        """Test download_photo_from_server with ObjectNotFoundException."""
        import tempfile
        from unittest.mock import Mock

        from src.photo_file_utils import download_photo_from_server

        with tempfile.TemporaryDirectory() as tmpdir:
            destination_path = os.path.join(tmpdir, "test_photo.jpg")

            # Mock photo that raises ObjectNotFoundException
            mock_photo = Mock()
            mock_photo.download.side_effect = Exception("ObjectNotFoundException: Could not find document (NOT_FOUND)")

            # Test the enhanced error handling
            result = download_photo_from_server(mock_photo, "original", destination_path)
            self.assertFalse(result)

    def test_download_photo_from_server_http_410_error_with_retry(self):
        """Test download_photo_from_server with HTTP 410 error and successful retry."""
        import datetime
        import tempfile
        from io import BytesIO
        from unittest.mock import MagicMock, Mock

        from src.photo_file_utils import download_photo_from_server

        with tempfile.TemporaryDirectory() as tmpdir:
            destination_path = os.path.join(tmpdir, "test_photo.jpg")

            # Mock photo that first raises 410 error, then succeeds
            mock_photo = Mock()
            mock_photo._versions = {"original": {"url": "http://expired.url"}}  # noqa: SLF001

            # First call raises 410, second call succeeds
            mock_response = MagicMock()
            mock_response.raw = BytesIO(b"fake image data")

            # Use side_effect to simulate first failure then success
            call_count = [0]

            def download_side_effect(*args, **kwargs):
                call_count[0] += 1
                if call_count[0] == 1:
                    raise Exception("Gone (410)")  # noqa: EM101
                # Second call succeeds
                return mock_response

            mock_photo.download.side_effect = download_side_effect
            mock_photo.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)

            # Test that download succeeds after retry
            result = download_photo_from_server(mock_photo, "original", destination_path)
            self.assertTrue(result)
            self.assertEqual(mock_photo.download.call_count, 2)
            # Verify file was created and mtime is set correctly
            self.assertTrue(os.path.exists(destination_path))
            expected_mtime = datetime.datetime(2021, 1, 1, 12, 0, 0, tzinfo=datetime.UTC).timestamp()
            self.assertAlmostEqual(os.path.getmtime(destination_path), expected_mtime, delta=1)

    def test_download_photo_from_server_http_410_error_max_retries_exceeded(self):
        """Test download_photo_from_server with HTTP 410 error exceeding max retries."""
        import tempfile
        from unittest.mock import Mock

        from src.photo_file_utils import download_photo_from_server

        with tempfile.TemporaryDirectory() as tmpdir:
            destination_path = os.path.join(tmpdir, "test_photo.jpg")

            # Mock photo that always raises 410 error
            mock_photo = Mock()
            mock_photo._versions = {"original": {"url": "http://expired.url"}}  # noqa: SLF001
            mock_photo.download.side_effect = Exception("Gone (410)")  # noqa: EM101

            # Test that download fails after max retries
            result = download_photo_from_server(mock_photo, "original", destination_path, max_retries=1)
            self.assertFalse(result)
            self.assertEqual(mock_photo.download.call_count, 2)  # Initial attempt + 1 retry

    def test_download_photo_from_server_http_410_error_without_versions_attribute(self):
        """Test download_photo_from_server with HTTP 410 error when photo has no _versions attribute."""
        import datetime
        import tempfile
        from io import BytesIO
        from unittest.mock import MagicMock, Mock

        from src.photo_file_utils import download_photo_from_server

        with tempfile.TemporaryDirectory() as tmpdir:
            destination_path = os.path.join(tmpdir, "test_photo.jpg")

            # Mock photo without _versions attribute that first raises 410 error, then succeeds
            mock_photo = Mock(spec=["download", "added_date"])

            # First call raises 410, second call succeeds
            mock_response = MagicMock()
            mock_response.raw = BytesIO(b"fake image data")

            call_count = [0]

            def download_side_effect(*args, **kwargs):
                call_count[0] += 1
                if call_count[0] == 1:
                    raise Exception("Gone (410)")  # noqa: EM101
                return mock_response

            mock_photo.download.side_effect = download_side_effect
            mock_photo.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)

            # Test that download succeeds even without _versions attribute
            result = download_photo_from_server(mock_photo, "original", destination_path)
            self.assertTrue(result)
            self.assertEqual(mock_photo.download.call_count, 2)
            # Verify file was created and mtime is set correctly
            self.assertTrue(os.path.exists(destination_path))
            expected_mtime = datetime.datetime(2021, 1, 1, 12, 0, 0, tzinfo=datetime.UTC).timestamp()
            self.assertAlmostEqual(os.path.getmtime(destination_path), expected_mtime, delta=1)

    def test_download_photo_from_server_http_410_error_zero_retries(self):
        """Test download_photo_from_server with HTTP 410 error and max_retries=0."""
        import tempfile
        from unittest.mock import Mock

        from src.photo_file_utils import download_photo_from_server

        with tempfile.TemporaryDirectory() as tmpdir:
            destination_path = os.path.join(tmpdir, "test_photo.jpg")

            # Mock photo that raises 410 error
            mock_photo = Mock()
            mock_photo._versions = {"original": {"url": "http://expired.url"}}  # noqa: SLF001
            mock_photo.download.side_effect = Exception("Gone (410)")  # noqa: EM101

            # Test that download fails immediately with max_retries=0
            result = download_photo_from_server(mock_photo, "original", destination_path, max_retries=0)
            self.assertFalse(result)
            self.assertEqual(mock_photo.download.call_count, 1)  # Only initial attempt, no retries

    def test_download_photo_from_server_negative_max_retries_clamped_to_zero(self):
        """Test download_photo_from_server with negative max_retries is clamped to 0."""
        import tempfile
        from unittest.mock import Mock

        from src.photo_file_utils import download_photo_from_server

        with tempfile.TemporaryDirectory() as tmpdir:
            destination_path = os.path.join(tmpdir, "test_photo.jpg")

            # Mock photo that raises 410 error
            mock_photo = Mock()
            mock_photo.download.side_effect = Exception("Gone (410)")  # noqa: EM101

            # Negative max_retries should be clamped to 0 — only one attempt is made
            result = download_photo_from_server(mock_photo, "original", destination_path, max_retries=-5)
            self.assertFalse(result)
            self.assertEqual(mock_photo.download.call_count, 1)  # Only initial attempt, no retries

    def test_refresh_photo_download_url_success(self):
        """Test _refresh_photo_download_url successfully refreshes master record."""
        from unittest.mock import MagicMock, Mock

        from src.photo_file_utils import _refresh_photo_download_url

        mock_photo = Mock()
        mock_photo._master_record = {  # noqa: SLF001
            "recordName": "test-record-123",
            "recordType": "CPLMaster",
            "fields": {},
        }
        mock_photo._versions = {"original": {"url": "http://expired.url"}}  # noqa: SLF001

        # Mock service with required attributes
        mock_service = Mock()
        mock_service._service_endpoint = "https://cv.icloud.com"  # noqa: SLF001
        mock_service.zone_id = {"zoneName": "PrimarySync"}  # noqa: SLF001
        mock_service.params = {"auth": "token"}  # noqa: SLF001
        mock_photo._service = mock_service  # noqa: SLF001

        # Mock API response with fresh record
        fresh_record = {
            "recordName": "test-record-123",
            "recordType": "CPLMaster",
            "fields": {
                "resOriginalRes": {
                    "value": {
                        "downloadURL": "https://fresh-url.example.com/photo.jpg",
                        "size": 12345,
                    },
                },
            },
        }
        mock_response = MagicMock()
        mock_response.json.return_value = {"records": [fresh_record]}
        mock_service.session.post.return_value = mock_response

        result = _refresh_photo_download_url(mock_photo)

        self.assertTrue(result)
        # The lookup POST is bounded: a stalled connection must not hang the worker
        self.assertEqual(mock_service.session.post.call_args[1]["timeout"], DEFAULT_REQUEST_TIMEOUT_SEC)
        # Verify master record was updated
        self.assertEqual(mock_photo._master_record, fresh_record)  # noqa: SLF001
        # Verify _versions was cleared
        self.assertIsNone(mock_photo._versions)  # noqa: SLF001
        # Verify API was called
        mock_service.session.post.assert_called_once()

    def test_refresh_photo_download_url_missing_master_record(self):
        """Test _refresh_photo_download_url when photo has no _master_record."""
        from unittest.mock import Mock

        from src.photo_file_utils import _refresh_photo_download_url

        # Photo without _master_record attribute
        mock_photo = Mock(spec=["_service"])
        result = _refresh_photo_download_url(mock_photo)
        self.assertFalse(result)

    def test_refresh_photo_download_url_missing_record_name(self):
        """Test _refresh_photo_download_url when _master_record has no recordName."""
        from unittest.mock import Mock

        from src.photo_file_utils import _refresh_photo_download_url

        mock_photo = Mock()
        mock_photo._master_record = {"recordType": "CPLMaster"}  # No recordName  # noqa: SLF001
        result = _refresh_photo_download_url(mock_photo)
        self.assertFalse(result)

    def test_refresh_photo_download_url_missing_service(self):
        """Test _refresh_photo_download_url when photo has no _service."""
        from unittest.mock import Mock

        from src.photo_file_utils import _refresh_photo_download_url

        mock_photo = Mock(spec=["_master_record"])
        mock_photo._master_record = {"recordName": "test-123", "recordType": "CPLMaster"}  # noqa: SLF001
        result = _refresh_photo_download_url(mock_photo)
        self.assertFalse(result)

    def test_refresh_photo_download_url_missing_service_attributes(self):
        """Test _refresh_photo_download_url when service is missing required attributes."""
        from unittest.mock import Mock

        from src.photo_file_utils import _refresh_photo_download_url

        mock_photo = Mock()
        mock_photo._master_record = {"recordName": "test-123", "recordType": "CPLMaster"}  # noqa: SLF001
        # Service missing zone_id (not in spec)
        mock_service = Mock(spec=["_service_endpoint", "session", "params"])
        mock_service._service_endpoint = "https://cv.icloud.com"  # noqa: SLF001
        mock_service.params = {"auth": "token"}  # noqa: SLF001
        mock_photo._service = mock_service  # noqa: SLF001
        result = _refresh_photo_download_url(mock_photo)
        self.assertFalse(result)

    def test_refresh_photo_download_url_api_failure(self):
        """Test _refresh_photo_download_url when API call raises exception."""
        from unittest.mock import Mock

        from src.photo_file_utils import _refresh_photo_download_url

        mock_photo = Mock()
        mock_photo._master_record = {"recordName": "test-123", "recordType": "CPLMaster"}  # noqa: SLF001

        mock_service = Mock()
        mock_service._service_endpoint = "https://cv.icloud.com"  # noqa: SLF001
        mock_service.zone_id = {"zoneName": "PrimarySync"}  # noqa: SLF001
        mock_service.params = {"auth": "token"}  # noqa: SLF001
        mock_service.session.post.side_effect = ConnectionError("Network error")  # noqa: SLF001
        mock_photo._service = mock_service  # noqa: SLF001

        result = _refresh_photo_download_url(mock_photo)
        self.assertFalse(result)

    def test_refresh_photo_download_url_record_not_in_response(self):
        """Test _refresh_photo_download_url when requested record is not in API response."""
        from unittest.mock import MagicMock, Mock

        from src.photo_file_utils import _refresh_photo_download_url

        mock_photo = Mock()
        mock_photo._master_record = {"recordName": "test-123", "recordType": "CPLMaster"}  # noqa: SLF001

        mock_service = Mock()
        mock_service._service_endpoint = "https://cv.icloud.com"  # noqa: SLF001
        mock_service.zone_id = {"zoneName": "PrimarySync"}  # noqa: SLF001
        mock_service.params = {"auth": "token"}  # noqa: SLF001
        mock_photo._service = mock_service  # noqa: SLF001

        # API returns a different record
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "records": [{"recordName": "different-record", "recordType": "CPLMaster", "fields": {}}],
        }
        mock_service.session.post.return_value = mock_response

        result = _refresh_photo_download_url(mock_photo)
        self.assertFalse(result)

    def test_refresh_photo_download_url_empty_records(self):
        """Test _refresh_photo_download_url when API returns empty records list."""
        from unittest.mock import MagicMock, Mock

        from src.photo_file_utils import _refresh_photo_download_url

        mock_photo = Mock()
        mock_photo._master_record = {"recordName": "test-123", "recordType": "CPLMaster"}  # noqa: SLF001

        mock_service = Mock()
        mock_service._service_endpoint = "https://cv.icloud.com"  # noqa: SLF001
        mock_service.zone_id = {"zoneName": "PrimarySync"}  # noqa: SLF001
        mock_service.params = {"auth": "token"}  # noqa: SLF001
        mock_photo._service = mock_service  # noqa: SLF001

        mock_response = MagicMock()
        mock_response.json.return_value = {"records": []}
        mock_service.session.post.return_value = mock_response

        result = _refresh_photo_download_url(mock_photo)
        self.assertFalse(result)

    def test_refresh_photo_download_url_error_record_is_not_accepted(self):
        """CloudKit reports a failed lookup as a record in the ``records``
        array carrying the requested recordName and a ``serverErrorCode``
        instead of ``fields``. Matching on recordName alone therefore accepts
        an error payload as a fresh master record: the refresh reports
        success, and the retrying download then raises KeyError('fields')
        deep inside icloudpy, which surfaces as an unexplained
        "Failed to download <path>: 'fields'"."""
        from unittest.mock import MagicMock, Mock

        from src.photo_file_utils import _refresh_photo_download_url

        original_record = {
            "recordName": "test-123",
            "recordType": "CPLMaster",
            "fields": {"resOriginalRes": {"value": {"size": 1}}},
        }
        mock_photo = Mock()
        mock_photo._master_record = original_record  # noqa: SLF001
        mock_photo._versions = {"original": {"url": "http://expired.url"}}  # noqa: SLF001

        mock_service = Mock()
        mock_service._service_endpoint = "https://cv.icloud.com"  # noqa: SLF001
        mock_service.zone_id = {"zoneName": "PrimarySync"}  # noqa: SLF001
        mock_service.params = {"auth": "token"}  # noqa: SLF001
        mock_photo._service = mock_service  # noqa: SLF001

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "records": [
                {
                    "recordName": "test-123",
                    "reason": "Record not found",
                    "serverErrorCode": "NOT_FOUND",
                },
            ],
        }
        mock_service.session.post.return_value = mock_response

        result = _refresh_photo_download_url(mock_photo)

        self.assertFalse(result)
        # The usable record must survive a failed refresh -- overwriting it
        # with the error payload is what turns a clean "could not refresh"
        # into a KeyError on the next download attempt.
        self.assertEqual(mock_photo._master_record, original_record)  # noqa: SLF001

    def test_refresh_photo_download_url_record_without_fields_is_not_accepted(self):
        """Same guard, minimal shape: any record lacking ``fields`` is unusable
        as a master record regardless of why it came back that way."""
        from unittest.mock import MagicMock, Mock

        from src.photo_file_utils import _refresh_photo_download_url

        mock_photo = Mock()
        mock_photo._master_record = {"recordName": "test-123", "fields": {}}  # noqa: SLF001

        mock_service = Mock()
        mock_service._service_endpoint = "https://cv.icloud.com"  # noqa: SLF001
        mock_service.zone_id = {"zoneName": "PrimarySync"}  # noqa: SLF001
        mock_service.params = {"auth": "token"}  # noqa: SLF001
        mock_photo._service = mock_service  # noqa: SLF001

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "records": [{"recordName": "test-123", "recordType": "CPLMaster"}],
        }
        mock_service.session.post.return_value = mock_response

        self.assertFalse(_refresh_photo_download_url(mock_photo))

    def _refresh_photo_with_response(self, response_records, original_record):
        """Build a photo whose lookup returns ``response_records``."""
        from unittest.mock import MagicMock, Mock

        mock_photo = Mock()
        mock_photo._master_record = original_record  # noqa: SLF001
        mock_photo._versions = {"original": {"url": "http://expired.url"}}  # noqa: SLF001
        mock_service = Mock()
        mock_service._service_endpoint = "https://cv.icloud.com"  # noqa: SLF001
        mock_service.zone_id = {"zoneName": "PrimarySync"}  # noqa: SLF001
        mock_service.params = {"auth": "token"}  # noqa: SLF001
        mock_photo._service = mock_service  # noqa: SLF001
        mock_response = MagicMock()
        mock_response.json.return_value = {"records": response_records}
        mock_service.session.post.return_value = mock_response
        return mock_photo

    def test_refresh_photo_download_url_empty_fields_is_not_accepted(self):
        """An empty ``fields`` is as unusable as a missing one: icloudpy builds
        versions by testing ``f"{prefix}Res" in fields``, so an empty dict
        yields no versions, ``download()`` returns None and the caller
        dereferences ``.raw`` on it. Accepting it would also discard the
        still-valid master record, poisoning the asset for the rest of the
        sync."""
        from src.photo_file_utils import _refresh_photo_download_url

        original = {
            "recordName": "test-123",
            "fields": {"resOriginalRes": {"value": {"size": 1}}},
        }
        photo = self._refresh_photo_with_response(
            [{"recordName": "test-123", "fields": {}}], original,
        )

        self.assertFalse(_refresh_photo_download_url(photo))
        self.assertEqual(photo._master_record, original)  # noqa: SLF001
        self.assertEqual(photo._versions, {"original": {"url": "http://expired.url"}})  # noqa: SLF001

    def test_refresh_failure_reasons_distinguish_error_from_empty(self):
        """An error payload and a structurally empty record are different
        faults; the recorded reason must say which one happened."""
        from unittest.mock import patch

        from src.photo_file_utils import _refresh_photo_download_url

        original = {"recordName": "test-123", "fields": {"resOriginalRes": {"value": {"size": 1}}}}
        cases = [
            (
                [{"recordName": "test-123", "serverErrorCode": "NOT_FOUND", "reason": "gone"}],
                "CloudKit error NOT_FOUND: gone",
            ),
            (
                [{"recordName": "test-123", "serverErrorCode": "ACCESS_DENIED"}],
                "CloudKit error ACCESS_DENIED: no reason given",
            ),
            (
                [{"recordName": "test-123", "fields": {}}],
                "record came back with no usable fields",
            ),
        ]
        for records, reason in cases:
            photo = self._refresh_photo_with_response(records, dict(original))
            with patch("src.photo_file_utils._note_refresh_failure") as noted:
                self.assertFalse(_refresh_photo_download_url(photo))
            noted.assert_called_once_with("test-123", reason)

    def test_refresh_photo_download_url_server_error_code_wins_over_fields(self):
        """``serverErrorCode`` is what actually marks the payload as an error,
        so a record carrying one is rejected even if fields came back too."""
        from src.photo_file_utils import _refresh_photo_download_url

        original = {
            "recordName": "test-123",
            "fields": {"resOriginalRes": {"value": {"size": 1}}},
        }
        photo = self._refresh_photo_with_response(
            [{
                "recordName": "test-123",
                "serverErrorCode": "NOT_FOUND",
                "fields": {"resOriginalRes": {"value": {"size": 2}}},
            }],
            original,
        )

        self.assertFalse(_refresh_photo_download_url(photo))
        self.assertEqual(photo._master_record, original)  # noqa: SLF001

    def test_refresh_photo_download_url_uses_records_lookup(self):
        """Test _refresh_photo_download_url calls records/lookup, not records/query.

        CPLMaster is not a query-indexable CloudKit type, so records/query fails
        every time with "Type is not marked indexable: CPLMaster (BAD_REQUEST)".
        """
        import json
        from unittest.mock import MagicMock, Mock

        from src.photo_file_utils import _refresh_photo_download_url

        mock_photo = Mock()
        mock_photo._master_record = {"recordName": "test-123", "recordType": "CPLMaster"}  # noqa: SLF001

        mock_service = Mock()
        mock_service._service_endpoint = "https://cv.icloud.com"  # noqa: SLF001
        mock_service.zone_id = {"zoneName": "PrimarySync"}  # noqa: SLF001
        mock_service.params = {"auth": "token"}  # noqa: SLF001
        mock_photo._service = mock_service  # noqa: SLF001

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "records": [
                {"recordName": "test-123", "fields": {"resOriginalRes": {"value": {"size": 1}}}},
            ],
        }
        mock_service.session.post.return_value = mock_response

        self.assertTrue(_refresh_photo_download_url(mock_photo))

        called_url = mock_service.session.post.call_args[0][0]
        self.assertIn("/records/lookup?", called_url)
        self.assertNotIn("/records/query", called_url)

        body = json.loads(mock_service.session.post.call_args[1]["data"])
        self.assertEqual(body["records"], [{"recordName": "test-123"}])
        self.assertNotIn("query", body)
        self.assertEqual(body["zoneID"], {"zoneName": "PrimarySync"})

    def test_refresh_failure_streak_escalates_to_warning(self):
        """Test repeated refresh failures escalate from DEBUG to WARNING."""
        from unittest.mock import Mock, patch

        from src import photo_file_utils

        mock_photo = Mock(spec=["_service"])

        with (
            patch.object(photo_file_utils, "_consecutive_refresh_failures", 0),
            patch.object(photo_file_utils.LOGGER, "warning") as mock_warning,
        ):
            for _ in range(photo_file_utils._REFRESH_FAILURE_WARN_INTERVAL - 1):  # noqa: SLF001
                self.assertFalse(photo_file_utils._refresh_photo_download_url(mock_photo))  # noqa: SLF001
            mock_warning.assert_not_called()

            # The Nth consecutive failure escalates
            self.assertFalse(photo_file_utils._refresh_photo_download_url(mock_photo))  # noqa: SLF001
            mock_warning.assert_called_once()
            self.assertIn("failed", mock_warning.call_args[0][0])

    def test_refresh_success_resets_failure_streak(self):
        """Test a successful refresh clears the consecutive-failure counter."""
        from unittest.mock import MagicMock, Mock, patch

        from src import photo_file_utils

        failing_photo = Mock(spec=["_service"])

        mock_photo = Mock()
        mock_photo._master_record = {"recordName": "test-123"}  # noqa: SLF001
        mock_service = Mock()
        mock_service._service_endpoint = "https://cv.icloud.com"  # noqa: SLF001
        mock_service.zone_id = {"zoneName": "PrimarySync"}  # noqa: SLF001
        mock_service.params = {"auth": "token"}  # noqa: SLF001
        mock_photo._service = mock_service  # noqa: SLF001
        mock_response = MagicMock()
        mock_response.json.return_value = {
            "records": [
                {"recordName": "test-123", "fields": {"resOriginalRes": {"value": {"size": 1}}}},
            ],
        }
        mock_service.session.post.return_value = mock_response

        with (
            patch.object(photo_file_utils, "_consecutive_refresh_failures", 0),
            patch.object(photo_file_utils.LOGGER, "warning") as mock_warning,
        ):
            for _ in range(photo_file_utils._REFRESH_FAILURE_WARN_INTERVAL - 1):  # noqa: SLF001
                photo_file_utils._refresh_photo_download_url(failing_photo)  # noqa: SLF001

            self.assertTrue(photo_file_utils._refresh_photo_download_url(mock_photo))  # noqa: SLF001

            # Streak reset, so the next failure must not trip the warning
            self.assertFalse(photo_file_utils._refresh_photo_download_url(failing_photo))  # noqa: SLF001
            mock_warning.assert_not_called()

    @patch("src.photo_file_utils._refresh_photo_download_url")
    def test_download_photo_from_server_410_calls_refresh(self, mock_refresh):
        """Test that download_photo_from_server calls _refresh_photo_download_url on 410."""
        import datetime
        import tempfile
        from io import BytesIO
        from unittest.mock import MagicMock, Mock

        from src.photo_file_utils import download_photo_from_server

        with tempfile.TemporaryDirectory() as tmpdir:
            destination_path = os.path.join(tmpdir, "test_photo.jpg")

            mock_photo = Mock()
            mock_photo._versions = {"original": {"url": "http://expired.url"}}  # noqa: SLF001

            mock_response = MagicMock()
            mock_response.raw = BytesIO(b"fake image data")

            call_count = [0]

            def download_side_effect(*args, **kwargs):
                call_count[0] += 1
                if call_count[0] == 1:
                    raise Exception("Gone (410)")  # noqa: EM101
                return mock_response

            mock_photo.download.side_effect = download_side_effect
            mock_photo.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)

            # Make refresh return True (simulates successful refresh)
            mock_refresh.return_value = True

            result = download_photo_from_server(mock_photo, "original", destination_path)
            self.assertTrue(result)
            # Verify refresh was called on 410
            mock_refresh.assert_called_once_with(mock_photo, timeout=DEFAULT_REQUEST_TIMEOUT_SEC)

    @patch("src.photo_file_utils._refresh_photo_download_url")
    def test_download_photo_from_server_410_refresh_failure_still_retries(self, mock_refresh):
        """Test that download retries even when _refresh_photo_download_url fails."""
        import datetime
        import tempfile
        from io import BytesIO
        from unittest.mock import MagicMock, Mock

        from src.photo_file_utils import download_photo_from_server

        with tempfile.TemporaryDirectory() as tmpdir:
            destination_path = os.path.join(tmpdir, "test_photo.jpg")

            mock_photo = Mock()
            mock_photo._versions = {"original": {"url": "http://expired.url"}}  # noqa: SLF001

            mock_response = MagicMock()
            mock_response.raw = BytesIO(b"fake image data")

            call_count = [0]

            def download_side_effect(*args, **kwargs):
                call_count[0] += 1
                if call_count[0] == 1:
                    raise Exception("Gone (410)")  # noqa: EM101
                return mock_response

            mock_photo.download.side_effect = download_side_effect
            mock_photo.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)

            # Make refresh return False (simulates refresh failure)
            mock_refresh.return_value = False

            result = download_photo_from_server(mock_photo, "original", destination_path)
            # Should still succeed because download_photo_from_server retries regardless
            self.assertTrue(result)
            mock_refresh.assert_called_once_with(mock_photo, timeout=DEFAULT_REQUEST_TIMEOUT_SEC)

    def test_generate_photo_path_different_normalization(self):
        """Test generate_photo_path with different normalization (line 107)."""
        from src.photo_download_manager import generate_photo_path

        class MockPhoto:
            def __init__(self):
                self.filename = "test.jpg"
                self.id = "test_id"
                import datetime

                self.added_date = datetime.datetime(2021, 1, 1, 12, 0, 0)

        photo = MockPhoto()

        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            # Mock the condition where final_file_path != normalized_path (line 107)
            with patch("src.photo_download_manager.os.path.isfile") as mock_isfile:
                mock_isfile.return_value = True
                with patch("src.photo_download_manager.rename_legacy_file_if_exists") as mock_rename:
                    # Mock normalize_file_path to return a different path
                    with patch("src.photo_download_manager.normalize_file_path") as mock_normalize:
                        mock_normalize.return_value = "/different/path.jpg"
                        generate_photo_path(photo, "original", tmpdir, None)
                        # Should have called rename for the normalization case
                        self.assertTrue(mock_rename.called)

    def test_execute_download_task_hardlink_failure_fallback(self):
        """Test execute_download_task hardlink failure fallback (line 180)."""
        from src.hardlink_registry import HardlinkRegistry
        from src.photo_download_manager import DownloadTaskInfo, execute_download_task

        class MockPhoto:
            def __init__(self):
                self.filename = "test.jpg"
                self.id = "test_id"

        photo = MockPhoto()
        registry = HardlinkRegistry()
        task_info = DownloadTaskInfo(
            photo,
            "original",
            "/test/path.jpg",
            hardlink_source="/source/path.jpg",
            hardlink_registry=registry,
        )

        # Mock hardlink creation to fail, download to succeed
        with patch("src.photo_download_manager.create_hardlink") as mock_hardlink:
            mock_hardlink.return_value = False  # Hardlink fails
            with patch("src.photo_download_manager.download_photo_from_server") as mock_download:
                mock_download.return_value = True  # Download succeeds

                result = execute_download_task(task_info)

                self.assertTrue(result)
                mock_hardlink.assert_called_once()
                mock_download.assert_called_once()

    def test_execute_parallel_downloads_future_exception_detailed(self):
        """Test execute_parallel_downloads with future exceptions."""
        from concurrent.futures import Future

        from src.photo_download_manager import DownloadTaskInfo, execute_parallel_downloads

        class MockPhoto:
            def __init__(self):
                self.filename = "test.jpg"
                self.id = "test_id"

        photo = MockPhoto()
        task_info = DownloadTaskInfo(photo, "original", "/test/path.jpg")

        config = {"app": {"max_threads": 1}}

        # Mock ThreadPoolExecutor to simulate future exception
        with patch("src.photo_download_manager.ThreadPoolExecutor") as mock_executor_class:
            mock_executor = mock_executor_class.return_value.__enter__.return_value

            # Create a future that will raise an exception
            mock_future = Future()
            mock_future.set_exception(RuntimeError("Future processing error"))

            mock_executor.submit.return_value = mock_future

            successful, failed = execute_parallel_downloads([task_info], config)

            # Should count the exception as a failure
            self.assertEqual(successful, 0)
            self.assertEqual(failed, 1)

    def test_execute_parallel_downloads_future_returns_false(self):
        """Test execute_parallel_downloads when future.result() returns False (line 241)."""
        from concurrent.futures import Future

        from src.photo_download_manager import DownloadTaskInfo, execute_parallel_downloads

        class MockPhoto:
            def __init__(self):
                self.filename = "test.jpg"
                self.id = "test_id"

        photo = MockPhoto()
        task_info = DownloadTaskInfo(photo, "original", "/test/path.jpg")

        config = {"app": {"max_threads": 1}}

        # Mock ThreadPoolExecutor where future.result() returns False
        with patch("src.photo_download_manager.ThreadPoolExecutor") as mock_executor_class:
            mock_executor = mock_executor_class.return_value.__enter__.return_value

            # Create a future that returns False (download failed)
            mock_future = Future()
            mock_future.set_result(False)

            mock_executor.submit.return_value = mock_future

            successful, failed = execute_parallel_downloads([task_info], config)

            # Should count the False result as a failure (covers line 241)
            self.assertEqual(successful, 0)
            self.assertEqual(failed, 1)

    def test_url_encoded_photo_filename_decoding(self):
        """Test that URL-encoded photo filenames are properly decoded."""
        from unittest.mock import MagicMock
        from urllib.parse import unquote

        from src.photo_path_utils import get_photo_name_and_extension

        # Create a mock photo with URL-encoded filename
        # This simulates photos like "Erhö+3,0+%.jpg" coming from iCloud as
        # "Erho%CC%88+3%2C0+%25.jpg"
        url_encoded_filename = "Photo-Erho%CC%88+3%2C0+%25.jpg"
        expected_decoded_filename = unquote(url_encoded_filename)  # "Photo-Erhö+3,0+%.jpg"

        mock_photo = MagicMock()
        mock_photo.filename = url_encoded_filename

        # Get the name and extension
        name, extension = get_photo_name_and_extension(mock_photo, "original")

        # Verify the filename was decoded
        reconstructed_filename = f"{name}.{extension}"
        self.assertEqual(reconstructed_filename, expected_decoded_filename)

        # Verify no URL encoding artifacts remain
        self.assertNotIn("%CC%88", name)
        self.assertNotIn("%2C", name)
        self.assertNotIn("%25", name)

    def test_sync_all_photos_first_handles_none_return(self):
        """Test _sync_all_photos_first_for_hardlinks when sync_album_photos returns None (defensive path)."""
        from src.sync_photos import _sync_all_photos_first_for_hardlinks

        mock_photos = self.service.photos
        filters = {
            "file_sizes": ["original"],
            "extensions": None,
        }
        config = read_config(config_path=tests.CONFIG_PATH)

        # Mock sync_album_photos to return None (simulates invalid args scenario)
        with patch("src.sync_photos.sync_album_photos", return_value=None):
            result = _sync_all_photos_first_for_hardlinks(
                photos=mock_photos,
                libraries=["PrimarySync"],
                destination_path=self.destination_path,
                filters=filters,
                files=set(),
                folder_format=None,
                hardlink_registry=None,
                config=config,
            )
        # Should return (0, 0) when sync_album_photos returns None
        self.assertEqual(result, (0, 0))

    def test_sync_all_photos_in_library_handles_none_return(self):
        """Test _sync_all_photos_in_library when sync_album_photos returns None (defensive path)."""
        from src.sync_photos import _sync_all_photos_in_library

        mock_photos = self.service.photos
        filters = {
            "file_sizes": ["original"],
            "extensions": None,
        }
        config = read_config(config_path=tests.CONFIG_PATH)

        # Mock sync_album_photos to return None (simulates invalid args scenario)
        with patch("src.sync_photos.sync_album_photos", return_value=None):
            result = _sync_all_photos_in_library(
                photos=mock_photos,
                library="PrimarySync",
                destination_path=self.destination_path,
                filters=filters,
                files=set(),
                folder_format=None,
                hardlink_registry=None,
                config=config,
            )
        # Should return (0, 0) when sync_album_photos returns None
        self.assertEqual(result, (0, 0))


class TestObsoleteDeleteLimit(unittest.TestCase):
    """Cleanup is the only destructive step in a sync, and it infers
    deletions from the absence of a path in the tracked-file set -- so any
    bug that leaves paths untracked reads as "the server dropped these" and
    is acted on at full speed. A real incident removed 185,207 files in one
    pass this way."""

    @patch(target="keyring.get_password", return_value=data.VALID_PASSWORD)
    @patch(target="src.config_parser.get_username", return_value=data.AUTHENTICATED_USER)
    @patch("icloudpy.ICloudPyService")
    @patch("src.read_config")
    def test_a_mass_deletion_is_refused_through_sync_photos(
        self, mock_read_config, mock_service, mock_get_username, mock_get_password,
    ):
        """End to end rather than against remove_obsolete_files directly.

        The unit tests prove the limit arithmetic; this proves the limit is
        actually reached from a real sync -- that the config value is read,
        threaded to cleanup, and applied to the destination the run wrote to.
        A limit that works in isolation but is never passed through would pass
        every other test in this class.
        """
        service = data.ICloudPyServiceMock(
            data.AUTHENTICATED_USER, data.VALID_PASSWORD,
        )
        config = read_config(config_path=tests.CONFIG_PATH)
        destination = tests.PHOTOS_DIR
        config["photos"]["destination"] = destination
        config["photos"]["filters"]["libraries"] = ["PrimarySync"]
        config["photos"]["remove_obsolete"] = True
        config["photos"]["obsolete_delete_limit_percent"] = 25
        mock_read_config.return_value = config

        # Populate the destination, then sync: none of these are on the
        # server, so every one is obsolete -- far past any sane limit.
        os.makedirs(destination, exist_ok=True)
        strays = [Path(destination, f"stray{i}.jpg") for i in range(40)]
        for stray in strays:
            stray.write_text("x")

        with self.assertLogs(level="ERROR") as captured:
            sync_photos.sync_photos(config=config, photos=service.photos)

        self.assertTrue(
            any("Refusing to remove" in line for line in captured.output),
            "cleanup should have refused rather than deleted",
        )
        for stray in strays:
            self.assertTrue(stray.is_file(), f"{stray} was deleted despite the limit")

    def tearDown(self) -> None:
        if os.path.exists(tests.PHOTOS_DIR):
            shutil.rmtree(tests.PHOTOS_DIR)

    def _tree(self, base, n):
        for i in range(n):
            Path(base, f"f{i}.jpg").write_text("x")
        return {str(Path(base, f"f{i}.jpg").absolute()) for i in range(n)}

    def test_a_mass_deletion_is_refused_and_nothing_is_removed(self):
        from src.photo_cleanup_utils import remove_obsolete_files

        with tempfile.TemporaryDirectory() as base:
            all_files = self._tree(base, 100)
            tracked = set(list(all_files)[:50])  # 50% would be deleted
            removed = remove_obsolete_files(base, tracked, limit_percent=25)
            self.assertEqual(removed, set())
            self.assertEqual(len(list(Path(base).glob("*.jpg"))), 100)

    def test_an_ordinary_deletion_still_happens(self):
        from src.photo_cleanup_utils import remove_obsolete_files

        with tempfile.TemporaryDirectory() as base:
            all_files = self._tree(base, 100)
            tracked = set(list(all_files)[:95])  # 5% obsolete
            removed = remove_obsolete_files(base, tracked, limit_percent=25)
            self.assertEqual(len(removed), 5)
            self.assertEqual(len(list(Path(base).glob("*.jpg"))), 95)

    def test_the_limit_can_be_disabled(self):
        from src.photo_cleanup_utils import remove_obsolete_files

        with tempfile.TemporaryDirectory() as base:
            self._tree(base, 20)
            removed = remove_obsolete_files(base, set(), limit_percent=0)
            self.assertEqual(len(removed), 20)

    def test_excluded_names_do_not_count_toward_the_limit(self):
        """The mount marker is never deletable, so it must not tip the
        balance into a refusal either."""
        from src.photo_cleanup_utils import remove_obsolete_files

        with tempfile.TemporaryDirectory() as base:
            all_files = self._tree(base, 100)
            Path(base, ".mounted").write_text("")
            tracked = set(list(all_files)[:95])
            removed = remove_obsolete_files(
                base, tracked, exclude_filenames={".mounted"}, limit_percent=25,
            )
            self.assertEqual(len(removed), 5)
            self.assertTrue(Path(base, ".mounted").is_file())


class TestBrokenLibraryDoesNotStopTheOthers(unittest.TestCase):
    """An account can be shown libraries it never created -- zones left
    behind by Apple's own backend migrations -- and some answer every query
    with ZONE_NOT_FOUND or BAD_REQUEST. One of those used to abort the whole
    photos pass, so libraries later in the list never synced at all."""

    def _photos(self, names):
        from unittest.mock import MagicMock

        photos = MagicMock()
        photos.libraries = {n: MagicMock(indexing_state="FINISHED") for n in names}
        return photos

    def test_zone_faults_are_inside_the_isolated_exception_set(self):
        """Pins the dependency the handler relies on, instead of trusting that
        the mock-driven test above happens to raise the right type.

        Apple reports an unreadable zone as ICloudPyServiceNotActivatedException.
        _LIBRARY_FAULTS names its base, ICloudPyAPIResponseException, so the
        subclass is caught in production. If a future icloudpy re-parents it,
        this fails here rather than a real library silently aborting a sync.
        """
        from icloudpy import exceptions

        from src.sync_photos import _LIBRARY_FAULTS

        zone_fault = exceptions.ICloudPyServiceNotActivatedException("ZONE_NOT_FOUND", "x")
        self.assertIsInstance(zone_fault, _LIBRARY_FAULTS)
        self.assertTrue(
            issubclass(
                exceptions.ICloudPyServiceNotActivatedException,
                exceptions.ICloudPyAPIResponseException,
            ),
        )

    def test_a_failing_library_does_not_prevent_the_next_one(self):
        from unittest.mock import patch

        from icloudpy import exceptions

        from src import sync_photos

        seen = []

        def fake(photos, library, *a, **k):
            seen.append(library)
            if library.startswith("BrokenZone"):
                msg = "ZONE_NOT_FOUND"
                raise exceptions.ICloudPyServiceNotActivatedException(msg)
            return (5, 0)

        failed = set()
        with patch.object(sync_photos, "_sync_all_photos_in_library", side_effect=fake):
            ok, bad = sync_photos._sync_albums_by_configuration(  # noqa: SLF001
                self._photos(["SharedSync-A", "BrokenZone-1", "PrimarySync"]),
                ["SharedSync-A", "BrokenZone-1", "PrimarySync"],
                False,
                "/dest",
                {"albums": None, "file_sizes": ["original"], "extensions": None},
                set(),
                "%Y/%m",
                None,
                {},
                failed_libraries=failed,
            )
        # PrimarySync is last; before the fix it was never reached.
        self.assertEqual(seen, ["SharedSync-A", "BrokenZone-1", "PrimarySync"])
        self.assertEqual(ok, 10)
        self.assertEqual(failed, {"BrokenZone-1"})

    def test_a_failed_library_is_never_cleaned_up(self):
        """The data-loss guard: a library that could not be read contributes
        nothing to ``files``, so cleaning it would delete every local copy."""
        from unittest.mock import patch

        from src import sync_photos

        cleaned = []
        tmp = tempfile.mkdtemp()
        cfg = {
            "app": {"root": "/icloud"},
            "photos": {
                "destination": "photos",
                "remove_obsolete": True,
                "library_destinations": {"PrimarySync": "Personal", "Broken": "Shared"},
            },
        }

        def fake_albums(*a, **k):
            k["failed_libraries"].add("Broken")
            return (1, 0)

        with (
            patch.object(sync_photos, "_sync_albums_by_configuration", side_effect=fake_albums),
            patch.object(sync_photos, "remove_obsolete_files", side_effect=lambda d, f, **k: cleaned.append(d)),
            patch.object(sync_photos.config_parser, "prepare_photos_destination", return_value=tmp),
        ):
            sync_photos.sync_photos(config=cfg, photos=self._photos(["PrimarySync", "Broken"]))

        self.assertTrue(any("Personal" in c for c in cleaned), "healthy library should still be cleaned")
        self.assertFalse(any("Shared" in c for c in cleaned), "failed library must never be cleaned")

    def test_shared_destination_skips_cleanup_entirely_on_any_failure(self):
        """Without per-library destinations, ``files`` cannot attribute a path
        to a library, so one failure makes the whole set unusable."""
        from unittest.mock import patch

        from src import sync_photos

        cleaned = []
        tmp = tempfile.mkdtemp()
        cfg = {
            "app": {"root": "/icloud"},
            "photos": {"destination": "photos", "remove_obsolete": True},
        }

        def fake_albums(*a, **k):
            k["failed_libraries"].add("Broken")
            return (1, 0)

        with (
            patch.object(sync_photos, "_sync_albums_by_configuration", side_effect=fake_albums),
            patch.object(sync_photos, "remove_obsolete_files", side_effect=lambda d, f, **k: cleaned.append(d)),
            patch.object(sync_photos.config_parser, "prepare_photos_destination", return_value=tmp),
        ):
            sync_photos.sync_photos(config=cfg, photos=self._photos(["PrimarySync", "Broken"]))

        self.assertEqual(cleaned, [], "a failure must disable cleanup for the shared destination")

    def test_hardlink_pass_survives_a_broken_library(self):
        """The 'All Photos' pre-pass walks libraries too, so it needs the
        same isolation -- otherwise a library that faults mid-album kills the
        run before the main album sync ever starts."""
        from unittest.mock import MagicMock, patch

        from icloudpy import exceptions

        from src import sync_photos

        photos = MagicMock()
        lib = MagicMock()
        lib.albums = {"All Photos": MagicMock()}
        photos.libraries = {"PrimarySync": lib}

        error = exceptions.ICloudPyAPIResponseException("Index has invalid data")
        failed = set()
        with (
            patch.object(sync_photos, "sync_album_photos", side_effect=error),
            patch.object(sync_photos, "_library_destination", return_value="/dest"),
        ):
            ok, bad = sync_photos._sync_all_photos_first_for_hardlinks(  # noqa: SLF001
                photos,
                ["PrimarySync"],
                "/dest",
                {"file_sizes": ["original"], "extensions": None},
                set(),
                "%Y/%m",
                None,
                {},
                failed_libraries=failed,
            )
        self.assertEqual((ok, bad), (0, 0))
        self.assertEqual(failed, {"PrimarySync"})

    def test_an_unmapped_library_never_cleans_the_shared_root(self):
        """A library with no library_destinations entry falls through to the
        photos root, which holds every other library's tree. Cleaning it on
        that library's behalf would delete all of them -- including trees
        this container does not own."""
        from unittest.mock import patch

        from src import sync_photos

        cleaned = []
        tmp = tempfile.mkdtemp()
        cfg = {
            "app": {"root": "/icloud"},
            "photos": {
                "destination": "photos",
                "remove_obsolete": True,
                # NewZone deliberately absent from the mapping.
                "library_destinations": {"PrimarySync": "Personal"},
            },
        }
        with (
            patch.object(sync_photos, "_sync_albums_by_configuration", return_value=(1, 0)),
            patch.object(sync_photos, "remove_obsolete_files", side_effect=lambda d, f, **k: cleaned.append(d)),
            patch.object(sync_photos.config_parser, "prepare_photos_destination", return_value=tmp),
        ):
            sync_photos.sync_photos(config=cfg, photos=self._photos(["PrimarySync", "NewZone"]))

        self.assertTrue(any("Personal" in c for c in cleaned), "mapped library still cleaned")
        self.assertNotIn(tmp, cleaned, "the shared root must never be cleaned per-library")

    def test_each_library_reports_its_own_start_and_outcome(self):
        """One pass-wide timestamp cannot express 'this library is fine, that
        one is failing' -- which is how a broken library stayed invisible."""
        from unittest.mock import call, patch

        from icloudpy import exceptions

        from src import sync_photos

        def fake(photos, library, *a, **k):
            if library.startswith("BrokenZone"):
                msg = "ZONE_NOT_FOUND"
                raise exceptions.ICloudPyServiceNotActivatedException(msg)
            return (7, 1)

        libs = ["PrimarySync", "BrokenZone-1"]
        with (
            patch.object(sync_photos, "_sync_all_photos_in_library", side_effect=fake),
            patch.object(sync_photos, "_signal_library") as signal,
        ):
            sync_photos._sync_albums_by_configuration(  # noqa: SLF001
                self._photos(libs), libs, False, "/dest",
                {"albums": None, "file_sizes": ["original"], "extensions": None},
                set(), "%Y/%m", None, {}, failed_libraries=set(),
            )

        signal.assert_has_calls([
            call("record_library_started", "PrimarySync"),
            call("record_library_finished", "PrimarySync", ok=True, downloaded=7, skipped=1),
            call("record_library_started", "BrokenZone-1"),
        ], any_order=False)
        failed = [c for c in signal.call_args_list if c.kwargs.get("ok") is False]
        self.assertEqual(len(failed), 1)
        self.assertIn("ZONE_NOT_FOUND", failed[0].kwargs["error"])

    def test_a_dashboard_write_failure_never_breaks_the_sync(self):
        """Reporting progress is never worth failing a sync over."""
        from unittest.mock import patch

        from src import sync_photos, web_signals

        with patch.object(
            web_signals, "record_library_started", side_effect=OSError("disk full"),
        ):
            # Must not raise.
            sync_photos._signal_library("record_library_started", "PrimarySync")  # noqa: SLF001


class TestCollisionDoesNotOrphanTheFileItPreserves(unittest.TestCase):
    """The collision branch exists to "preserve both photos". Obsolete-file
    cleanup deletes anything absent from the tracked-file set, so unless the
    collided-with file is tracked, the same run writes the suffix copy and
    then deletes the file it just refused to overwrite.

    On a library with many repeated filenames this is not an edge case: it
    removed 185,207 files in a single pass on a real 400k-file library, and
    the next pass re-downloaded them, because freeing the plain path flips
    the collision outcome back."""

    def _photo(self, name="IMG_0001.HEIC", size=100):
        from unittest.mock import MagicMock

        photo = MagicMock()
        photo.filename = name
        photo.id = "ABC123"
        photo.versions = {"original": {"size": size}}
        return photo

    def test_the_collided_with_file_stays_tracked(self):
        from unittest.mock import patch

        from src import photo_download_manager as m

        with tempfile.TemporaryDirectory() as base:
            plain = os.path.join(base, "IMG_0001.HEIC")
            Path(plain).write_text("someone else's photo")
            suffix = os.path.join(base, "IMG_0001__original__X.HEIC")
            files = set()
            with (
                patch.object(m, "generate_photo_path", return_value=plain),
                patch.object(m, "get_default_filename_format", return_value="simple"),
                patch.object(m, "get_file_format", return_value=None),
                patch.object(m, "create_folder_path_if_needed", return_value=base),
                patch.object(m, "generate_photo_filename_with_metadata", return_value="IMG_0001__original__X.HEIC"),
                patch("src.photo_file_utils.check_photo_exists", return_value=False),
            ):
                task = m.collect_download_task(
                    self._photo(), "original", base, files, None, None,
                )
            # The on-disk file is verified to exist, so it is owned immediately.
            self.assertIn(plain, files, "the preserved file must not be left untracked")
            # The suffix path is not owned until its own transfer verifies.
            self.assertNotIn(suffix, files)

            # A verified write grants ownership, so cleanup keeps it.
            self.assertIsNotNone(task)
            task.files = files
            with patch.object(m, "download_photo_from_server", return_value=True):
                self.assertTrue(m.execute_download_task(task))
            self.assertIn(suffix, files)

    def test_an_in_flight_collision_does_not_re_add_the_path(self):
        """A queued path is a claim, not ownership: nothing is on disk and no
        write has verified, so ``files`` stays empty and cleanup can still
        remove a file that never materialised."""
        from unittest.mock import patch

        from src import photo_download_manager as m

        with tempfile.TemporaryDirectory() as base:
            plain = os.path.join(base, "IMG_0001.HEIC")  # deliberately absent
            suffix = os.path.join(base, "IMG_0001__original__X.HEIC")
            files: set[str] = set()
            claims = {plain}
            with (
                patch.object(m, "generate_photo_path", return_value=plain),
                patch.object(m, "get_default_filename_format", return_value="simple"),
                patch.object(m, "get_file_format", return_value=None),
                patch.object(m, "create_folder_path_if_needed", return_value=base),
                patch.object(m, "generate_photo_filename_with_metadata", return_value="IMG_0001__original__X.HEIC"),
                patch("src.photo_file_utils.check_photo_exists", return_value=False),
            ):
                task = m.collect_download_task(
                    self._photo(), "original", base, files, None, None, claims,
                )
            self.assertIsNotNone(task)
            self.assertEqual(len(files), 0)
            self.assertIn(suffix, claims)


class TestWrongContentAtThePlainPathDoesNotChurn(unittest.TestCase):
    """The real-world shape of the incident: a file sits at the expected path
    whose bytes belong to a different variant (a HEIC still saved under a
    .MOV name by an older release). Its size never matches, so the collision
    fires on every single pass, forever -- no number of syncs repairs a wrong
    extension. Before the fix that meant: exile the photo to a suffix, leave
    the plain path untracked, let cleanup delete it, re-download it next pass,
    repeat. 185,207 files in one pass on a real library."""

    def test_the_mismatched_file_survives_repeated_passes(self):
        from unittest.mock import MagicMock, patch

        from src import photo_download_manager as m
        from src.photo_cleanup_utils import remove_obsolete_files

        with tempfile.TemporaryDirectory() as base:
            plain = os.path.join(base, "IMG_5921.MOV")
            Path(plain).write_text("HEIC bytes under a .MOV name")
            suffix = os.path.join(base, "IMG_5921__live_video_original__X.MOV")

            photo = MagicMock()
            photo.filename = "IMG_5921.MOV"
            photo.id = "ID1"
            photo.versions = {"live_video_original": {"size": 3954138}}

            for _pass in range(3):
                files: set[str] = set()
                with (
                    patch.object(m, "generate_photo_path", return_value=plain),
                    patch.object(m, "get_default_filename_format", return_value="simple"),
                    patch.object(m, "get_file_format", return_value=None),
                    patch.object(m, "create_folder_path_if_needed", return_value=base),
                    patch.object(
                        m, "generate_photo_filename_with_metadata",
                        return_value=os.path.basename(suffix),
                    ),
                    patch("src.photo_file_utils.check_photo_exists", return_value=False),
                ):
                    task = m.collect_download_task(
                        photo, "live_video_original", base, files, None, None,
                    )
                Path(suffix).write_text("the real video")
                self.assertIsNotNone(task)
                task.files = files
                with patch.object(m, "download_photo_from_server", return_value=True):
                    m.execute_download_task(task)
                removed = remove_obsolete_files(base, files)
                self.assertEqual(
                    removed, set(), f"pass {_pass}: cleanup deleted a preserved file",
                )
                self.assertTrue(Path(plain).is_file(), f"pass {_pass}: plain path lost")


class TestSelfHealMustNotEatTheStill(unittest.TestCase):
    """The Live Photo self-heal builds its candidate from the still's own
    extension. Under a naming scheme that keeps the photo's filename, that
    candidate IS the still's correct path -- so the "repair" renames the
    still onto the video's path, and os.rename replaces its target, so the
    real video is destroyed too. No deletion is logged, the still is gone,
    and the .MOV now holds image bytes."""

    def _photo(self):
        from unittest.mock import MagicMock

        photo = MagicMock()
        photo.filename = "IMG_5878.HEIC"
        photo.id = "ATgry"
        photo.versions = {
            "original": {"size": 111, "type": "public.heic"},
            "live_video_original": {"size": 222, "type": "com.apple.quicktime-movie"},
        }
        photo.added_date = None
        return photo

    def test_simple_naming_leaves_both_files_intact(self):
        from unittest.mock import patch

        from src import photo_download_manager as m
        from src.photo_path_utils import set_default_filename_format

        with tempfile.TemporaryDirectory() as base:
            # folder_format puts files in a date subdirectory, so the library
            # base and the photo's folder are different -- as in any real
            # configuration.
            folder = os.path.join(base, "2026", "08")
            os.makedirs(folder)
            still = Path(folder, "IMG_5878.HEIC")
            video = Path(folder, "IMG_5878.MOV")
            still.write_text("the still")
            video.write_text("the video")

            set_default_filename_format("simple")
            try:
                with patch.object(m, "create_folder_path_if_needed", return_value=folder):
                    m.generate_photo_path(self._photo(), "live_video_original", base, "%Y/%m")
            finally:
                set_default_filename_format("metadata")

            self.assertTrue(still.is_file(), "the still was renamed away")
            self.assertEqual(still.read_text(), "the still")
            self.assertEqual(video.read_text(), "the video", "the video was overwritten")

    def test_a_genuinely_mislabeled_video_is_still_healed(self):
        """Under metadata naming the two paths cannot coincide, so the repair
        this exists for must keep working."""
        from unittest.mock import patch

        from src import photo_download_manager as m
        from src.photo_path_utils import generate_photo_filename_with_metadata

        with tempfile.TemporaryDirectory() as base:
            folder = os.path.join(base, "2026", "08")
            os.makedirs(folder)
            photo = self._photo()
            correct = generate_photo_filename_with_metadata(photo, "live_video_original")
            mislabeled = Path(folder, os.path.splitext(correct)[0] + ".HEIC")
            # Must be the length CloudKit reports, or the heal correctly
            # refuses to touch it.
            mislabeled.write_bytes(b"v" * photo.versions["live_video_original"]["size"])

            with patch.object(m, "create_folder_path_if_needed", return_value=folder):
                out = m.generate_photo_path(photo, "live_video_original", base, "%Y/%m")

            self.assertFalse(mislabeled.is_file(), "mislabeled file was not healed")
            self.assertTrue(Path(out).is_file())
            self.assertEqual(len(Path(out).read_bytes()), 222)

    def test_a_wrong_length_file_is_never_renamed(self):
        """os.rename replaces its target, so an unverified rename destroys two
        files at once. CloudKit reports the video's length; a file of some
        other length is not the video, whatever it is named."""
        from unittest.mock import patch

        from src import photo_download_manager as m
        from src.photo_path_utils import generate_photo_filename_with_metadata

        with tempfile.TemporaryDirectory() as base:
            folder = os.path.join(base, "2026", "08")
            os.makedirs(folder)
            photo = self._photo()
            correct = generate_photo_filename_with_metadata(photo, "live_video_original")
            impostor = Path(folder, os.path.splitext(correct)[0] + ".HEIC")
            impostor.write_bytes(b"x" * 999)  # not the video's 222 bytes

            with patch.object(m, "create_folder_path_if_needed", return_value=folder):
                out = m.generate_photo_path(photo, "live_video_original", base, "%Y/%m")

            self.assertTrue(impostor.is_file(), "a wrong-length file was renamed")
            self.assertFalse(Path(out).exists())

    def test_a_flat_layout_without_folder_format_also_survives(self):
        """With no folder_format the destination and the photo's folder are
        the same directory, so the "legacy" flat paths are identical to the
        still's current one -- the earlier renames hit it too."""
        from unittest.mock import patch

        from src import photo_download_manager as m
        from src.photo_path_utils import set_default_filename_format

        with tempfile.TemporaryDirectory() as base:
            still = Path(base, "IMG_5878.HEIC")
            video = Path(base, "IMG_5878.MOV")
            still.write_text("the still")
            video.write_text("the video")

            set_default_filename_format("simple")
            try:
                with patch.object(m, "create_folder_path_if_needed", return_value=base):
                    m.generate_photo_path(self._photo(), "live_video_original", base, None)
            finally:
                set_default_filename_format("metadata")

            self.assertTrue(still.is_file(), "the still was renamed away")
            self.assertEqual(video.read_text(), "the video", "the video was overwritten")


class TestPhotoDownloadTimeout(unittest.TestCase):
    """A download with no timeout blocks its worker thread forever."""

    def test_the_timeout_reaches_the_download_call(self):
        from unittest.mock import MagicMock, patch

        from src.photo_file_utils import download_photo_from_server

        photo = MagicMock()
        photo.download.return_value.raw = StringIO("")
        with tempfile.TemporaryDirectory() as d:
            with patch("shutil.copyfileobj"):
                download_photo_from_server(
                    photo, "original", os.path.join(d, "x.jpg"), timeout=77,
                )
        self.assertEqual(photo.download.call_args.kwargs["timeout"], 77)

    def test_the_configured_timeout_reaches_every_task(self):
        from src import photo_download_manager as m

        tasks = [
            m.DownloadTaskInfo(photo=object(), file_size="original", photo_path="/a"),
            m.DownloadTaskInfo(photo=object(), file_size="original", photo_path="/b"),
        ]
        cfg = {"photos": {"request_timeout": 45}, "app": {}}
        from unittest.mock import patch

        with patch.object(m, "ThreadPoolExecutor", side_effect=RuntimeError("stop")):
            try:
                m.execute_parallel_downloads(tasks, cfg)
            except RuntimeError:
                pass
        self.assertEqual([t.timeout for t in tasks], [45, 45])


class TestDownloadIsVerifiedBeforeItCountsAsThePhoto(unittest.TestCase):
    """A download used to be written straight to its final path and trusted.

    A transfer that failed partway left its partial file where the photo
    belongs, and anything reading the library (an Immich external library, a
    backup) took it for the photo. One that finished with the wrong body was
    recorded as downloaded. And a failed re-download destroyed the good copy
    that was there before, because the file was truncated before the new one
    existed.
    """

    class _Photo:
        def __init__(self, body, declared=None, fail_after=None):
            self._body = body
            self._fail_after = fail_after
            size = len(body) if declared is None else declared
            self.versions = {"original": {"type": "jpeg", "size": size}}
            import datetime

            self.added_date = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)

        def download(self, file_size, **kwargs):
            import io

            body, fail_after = self._body, self._fail_after

            class _Raw(io.BytesIO):
                def read(self, n=-1):
                    if fail_after is None:
                        return super().read(n)
                    if self.tell() >= fail_after:
                        msg = "peer went away mid-transfer"
                        raise ConnectionResetError(msg)
                    room = fail_after - self.tell()
                    return super().read(room if n is None or n < 0 else min(n, room))

            class _Resp:
                raw = _Raw(body)

            return _Resp()

    def _download(self, photo, dest):
        from src.photo_file_utils import download_photo_from_server

        return download_photo_from_server(photo, "original", dest)

    def test_a_complete_download_lands_at_the_photos_path(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "IMG_0001.JPG")
            self.assertTrue(self._download(self._Photo(b"real photo bytes"), dest))
            self.assertEqual(Path(dest).read_bytes(), b"real photo bytes")
            self.assertFalse(os.path.exists(dest + ".part"))

    def test_a_short_download_fails_and_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "IMG_0002.JPG")
            self.assertFalse(self._download(self._Photo(b"short", declared=5000), dest))
            self.assertFalse(os.path.exists(dest), "a short body must not be recorded as the photo")
            self.assertFalse(os.path.exists(dest + ".part"))

    def test_a_transfer_cut_off_partway_leaves_nothing_at_the_photos_path(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "IMG_0003.MOV")
            photo = self._Photo(b"x" * 4096, fail_after=1024)
            self.assertFalse(self._download(photo, dest))
            self.assertFalse(os.path.exists(dest), "the partial file was left where the photo belongs")
            self.assertFalse(os.path.exists(dest + ".part"))

    def test_a_failed_redownload_keeps_the_copy_that_was_there(self):
        with tempfile.TemporaryDirectory() as d:
            dest = os.path.join(d, "IMG_0004.JPG")
            Path(dest).write_bytes(b"the good copy from last sync")
            self.assertFalse(self._download(self._Photo(b"short", declared=5000), dest))
            self.assertEqual(Path(dest).read_bytes(), b"the good copy from last sync")

    def test_a_version_with_no_declared_size_is_not_second_guessed(self):
        from src.photo_file_utils import _declared_size

        class NoSize:
            versions = {"original": {"type": "jpeg"}}

        self.assertIsNone(_declared_size(NoSize(), "original"))
        self.assertIsNone(_declared_size(object(), "original"))

        class Garbage:
            versions = {"original": {"size": "not-a-number"}}

        self.assertIsNone(_declared_size(Garbage(), "original"))


class TestUnlistedLibraryIsAFailureNotACrash(unittest.TestCase):
    """``filters.libraries`` can name a library Apple no longer lists -- a
    Shared Library that was left, say. Looking it up raised a KeyError
    outside the per-library isolation, so Photos stopped for every library
    each cycle and the dashboard never said why."""

    def _config(self, base, *, destinations=None):
        photos = {
            "destination": base,
            "remove_obsolete": True,
            "filters": {"libraries": ["Gone", "PrimarySync"], "file_sizes": ["original"]},
        }
        if destinations:
            photos["library_destinations"] = destinations
        return {"photos": photos}

    def _photos(self):
        from unittest.mock import MagicMock

        photos = MagicMock()
        # A finished index, so cleanup is up to the library list alone.
        photos.libraries = {"PrimarySync": MagicMock(indexing_state="FINISHED")}
        return photos

    def _run(self, config, photos):
        seen = []

        def fake(photos, library, *a, **k):
            # Looks the library up the way the real sync does.
            photos.libraries[library]  # noqa: B018
            seen.append(library)
            return (3, 0)

        base = config["photos"]["destination"]
        with (
            patch.object(sync_photos.config_parser, "prepare_photos_destination", return_value=base),
            patch.object(sync_photos, "_sync_all_photos_in_library", side_effect=fake),
            patch.object(sync_photos, "remove_obsolete_files") as remove,
            patch.object(sync_photos, "_signal_library") as signal,
        ):
            result = sync_photos.sync_photos(config=config, photos=photos)
        return result, seen, remove, signal

    def test_the_listed_libraries_still_sync(self):
        with tempfile.TemporaryDirectory() as base:
            result, seen, _, _ = self._run(self._config(base), self._photos())
        self.assertEqual(seen, ["PrimarySync"])
        self.assertEqual(result, (3, 0))

    def test_the_dashboard_says_why(self):
        with tempfile.TemporaryDirectory() as base:
            _, _, _, signal = self._run(self._config(base), self._photos())
        signal.assert_any_call(
            "record_library_finished",
            "Gone",
            ok=False,
            error="Apple does not list this library",
        )

    def test_a_shared_destination_is_not_cleaned(self):
        with tempfile.TemporaryDirectory() as base:
            _, _, remove, _ = self._run(self._config(base), self._photos())
        remove.assert_not_called()

    def test_only_the_unlisted_library_is_kept_out_of_cleanup(self):
        with tempfile.TemporaryDirectory() as base:
            config = self._config(base, destinations={"Gone": "gone", "PrimarySync": "mine"})
            _, _, remove, _ = self._run(config, self._photos())
        self.assertEqual([c.args[0] for c in remove.call_args_list], [os.path.join(base, "mine")])

    def test_a_listing_that_fails_leaves_each_library_to_fail_on_its_own(self):
        from unittest.mock import MagicMock, PropertyMock

        from icloudpy import exceptions

        photos = MagicMock()
        type(photos).libraries = PropertyMock(side_effect=exceptions.ICloudPyAPIResponseException("down", 503))
        self.assertEqual(sync_photos._listed_libraries(photos, ["Gone", "PrimarySync"], set()), ["Gone", "PrimarySync"])  # noqa: SLF001
