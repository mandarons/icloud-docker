"""Tests for a member's day folders in local time, deletes that follow
iCloud, and where the household page says the Shared Library lives."""

import contextvars
import datetime
import os
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import tests  # noqa: F401 - sets ENV_CONFIG_FILE_PATH via tests/__init__
from src import accounts, config_parser, member_report, photo_adopt, sync_photos, web, web_signals
from src.photo_path_utils import FOLDER_TZ, folder_date, resolve_folder_path
from tests.test_photo_adopt import MEMBER, UTC, _config, _Dirs, _photo, _write

# 02:00 UTC on the 3rd is the evening of the 2nd in California.
EVENING = datetime.datetime(2024, 5, 3, 2, 0, tzinfo=UTC)


def _in_zone(zone, fn, *args):
    """Run ``fn`` with FOLDER_TZ set, leaving this thread's value alone."""

    def run():
        FOLDER_TZ.set(zone)
        return fn(*args)

    return contextvars.copy_context().run(run)


class TestFolderTimezone(unittest.TestCase):
    def test_setting(self):
        for value, expected in (
            (None, None),
            ("", None),
            (False, None),
            ("local", "local"),
            (" Local ", "local"),
            ("America/Los_Angeles", "America/Los_Angeles"),
            ("Mars/Olympus", None),
            ("../etc", None),
        ):
            photos = {} if value is None else {"folder_timezone": value}
            self.assertEqual(config_parser.get_photos_folder_timezone({"photos": photos}), expected, value)

    def test_folder_named_in_the_zone(self):
        photo = _photo("IMG_1.HEIC", 1, created=EVENING)
        self.assertEqual(resolve_folder_path("b", "%Y/%m/%d", photo), os.path.join("b", "2024/05/03"))
        self.assertEqual(
            _in_zone("America/Los_Angeles", resolve_folder_path, "b", "%Y/%m/%d", photo),
            os.path.join("b", "2024/05/02"),
        )
        self.assertIs(folder_date(photo), EVENING)

    def test_local_is_the_containers_tz(self):
        photo = _photo("IMG_1.HEIC", 1, created=EVENING)
        with patch.dict(os.environ, {"TZ": "America/Los_Angeles"}):
            time.tzset()
            try:
                self.assertEqual(_in_zone("local", folder_date, photo).day, 2)
            finally:
                os.environ.pop("TZ")
                time.tzset()
        time.tzset()

    def test_each_pass_keeps_its_own_zone(self):
        """A member's pass on its own thread never changes the main account's folders."""
        seen = []

        def member_pass():
            sync_photos.apply_naming_settings({"photos": {"folder_timezone": "America/Los_Angeles"}})
            seen.append(FOLDER_TZ.get())

        thread = threading.Thread(target=member_pass)
        thread.start()
        thread.join()
        self.assertEqual(seen, ["America/Los_Angeles"])
        self.assertIsNone(FOLDER_TZ.get())


class TestOldTree(_Dirs):
    def test_old_tree_in_utc_days_is_still_found(self):
        """Neighbouring days are taken in the same zone as the expected one."""
        path = _write(os.path.join(self.root, "2024", "05", "03", "IMG_1.HEIC"), 7)
        found = _in_zone(
            "America/Los_Angeles",
            photo_adopt.Adopter().find,
            _photo("IMG_1.HEIC", 7, created=EVENING),
            "original",
            self.root,
            "%Y/%m/%d",
        )
        self.assertEqual(found, path)


class _Album(list):
    title = "All Photos"
    subalbums = ()


class _Library:
    indexing_state = "FINISHED"

    def __init__(self, photos):
        self.all = _Album(photos)


class TestDeletesFollowICloud(_Dirs):
    """The first pass over an adopted tree, with ``remove_obsolete`` on."""

    def _member(self, **photos):
        entry = {
            "id": "member",
            "photos": {
                "folder_format": "%Y/%m/%d",
                "all_folder": "",
                "adopt": "icloudpd",
                "folder_timezone": "America/Los_Angeles",
                "remove_obsolete": True,
                **photos,
            },
        }
        return accounts.member_config(_config(self.root, entry), accounts.Account("member", MEMBER))

    def _tree(self):
        self.base = os.path.join(self.root, "photos", "member")
        self.day = os.path.join(self.base, "2024", "05", "02")
        _write(os.path.join(self.base, ".mounted"), 0)
        for name, size in (("IMG_1.HEIC", 100), ("IMG_1_HEVC.MOV", 200), ("IMG_2-100.HEIC", 100), ("IMG_3.HEIC", 100)):
            _write(os.path.join(self.day, name), size)
        _write(os.path.join(self.day, "deleted-in-icloud.JPG"), 5)

    def _photos(self):
        photos = MagicMock()
        photos.libraries = {
            "PrimarySync": _Library(
                [
                    _photo("IMG_1.HEIC", 100, created=EVENING, video_size=200, record="a"),
                    _photo("IMG_2.HEIC", 100, created=EVENING, record="b"),
                    _photo("IMG_3.HEIC", 100, created=EVENING, record="c"),
                ],
            ),
        }
        return photos

    def _first_pass(self, member):
        report = _in_zone(None, member_report.build, self._photos(), member)
        token = photo_adopt.ADOPTER.set(photo_adopt.Adopter("icloudpd"))
        try:
            contextvars.copy_context().run(sync_photos.sync_photos, member, self._photos())
        finally:
            photo_adopt.ADOPTER.reset(token)
        return report

    def test_only_what_left_icloud_is_deleted(self):
        self._tree()
        report = self._first_pass(self._member())
        self.assertEqual((report["on_disk"], report["old_name"], report["download"]), (2, 2, 0))
        self.assertEqual(report["unclaimed"], 1)
        self.assertTrue(report["deletes"])
        self.assertFalse(report["over_limit"])
        # What the report promised is what happened.
        self.assertEqual(
            sorted(os.listdir(self.day)),
            ["IMG_1.HEIC", "IMG_1_HEVC.MOV", "IMG_2-100.HEIC", "IMG_3.HEIC"],
        )
        self.assertTrue(os.path.exists(os.path.join(self.base, ".mounted")))
        # Filed in local days: no UTC-day folder was made beside the old one.
        self.assertEqual(os.listdir(os.path.join(self.base, "2024", "05")), ["02"])

    def test_the_walk_says_how_far_it_got(self):
        self._tree()
        heard = []
        with patch.object(member_report, "PROGRESS_EVERY", 2):
            _in_zone(None, member_report.build, self._photos(), self._member(), lambda *a: heard.append(a))
        self.assertEqual(heard, [(2, 3)])

    def test_progress_without_a_count_from_apple(self):
        class Uncounted(_Album):
            def __len__(self):
                raise RuntimeError

        self._tree()
        photos = self._photos()
        photos.libraries["PrimarySync"].all = Uncounted(photos.libraries["PrimarySync"].all)
        heard = []
        with patch.object(member_report, "PROGRESS_EVERY", 1):
            _in_zone(None, member_report.build, photos, self._member(), lambda *a: heard.append(a))
        self.assertEqual(heard, [(1, None), (2, None), (3, None)])

    def test_over_the_limit_deletes_nothing(self):
        self._tree()
        report = self._first_pass(self._member(obsolete_delete_limit_percent=10))
        self.assertTrue(report["over_limit"])
        self.assertEqual(report["limit"], 10)
        self.assertIn("deleted-in-icloud.JPG", os.listdir(self.day))


class TestSharedLibraryFolder(unittest.TestCase):
    def test_where_the_main_account_keeps_it(self):
        def photos(mapping=None, libraries=None):
            section = {"destination": "/photos/"}
            if mapping is not None:
                section["library_destinations"] = mapping
            if libraries is not None:
                section["filters"] = {"libraries": libraries}
            return {"photos": section}

        for config, expected in (
            (None, None),
            ({}, None),
            ({"photos": "junk"}, None),
            (photos(), "photos"),
            (photos({"PrimarySync": "Me", "SharedLibrary": "Shared"}), "photos/Shared"),
            (photos({"SharedSync-ABC": "Shared/SharedSync-ABC"}), "photos/Shared"),
            (photos({"SharedSync-ABC": "SharedSync-ABC"}), "photos"),
            (photos({"PrimarySync": "Me"}, ["PrimarySync"]), None),
            (photos({"SharedLibrary": "Family"}, ["PrimarySync", "SharedLibrary"]), "photos/Family"),
        ):
            self.assertEqual(accounts.shared_library_folder(config), expected, config)


class TestHouseholdPage(_Dirs):
    def _page(self, config, **member):
        for service in ("photos", "drive"):
            _write(os.path.join(self.root, service, ".mounted"), 0)
        with web_signals.as_account("member"):
            web_signals.record_member(**member)
        with patch.object(web, "_load_current_config", return_value=config):
            client = web.create_app(testing=True).test_client()
            return client.get("/household/member").get_data(as_text=True)

    def _signed_in(self):
        _write(os.path.join(accounts.cookie_directory("member"), "membersession"), 1)

    def test_says_where_the_shared_library_is(self):
        config = _config(self.root, {"id": "member", "username": MEMBER})
        config["photos"]["library_destinations"] = {"PrimarySync": "{folder}", "SharedLibrary": "{folder}/Shared"}
        page = self._page(config)
        self.assertIn("In the main account's backup, so it isn't copied twice", page)
        self.assertIn("photos/main/Shared", page)
        config["photos"]["filters"]["libraries"] = ["PrimarySync"]
        page = self._page(config)
        self.assertIn("Not backed up", page)
        self.assertIn("Photos and iCloud Drive.", page)

    def test_says_when_the_member_owns_a_shared_library(self):
        config = _config(self.root, {"id": "member", "username": MEMBER})
        page = self._page(config, shared_library="Shared", shared_zone="SharedSync-1")
        self.assertIn("Starts with the next backup", page)
        self.assertIn("photos/member/Shared", page)
        with web_signals.as_account("member"):
            web_signals.record_library_finished("SharedSync-1", ok=True)
        page = self._page(config)
        self.assertIn("Backed up just now", page.replace("Just now", "just now"))
        self.assertNotIn("copied twice", page)

    def test_shows_the_main_accounts_backup_of_it_as_theirs(self):
        config = _config(self.root, {"id": "member", "username": MEMBER})
        config["photos"]["library_destinations"] = {"PrimarySync": "{folder}", "SharedLibrary": "{folder}/Shared"}
        web_signals.record_library_finished("SharedSync-1", ok=True)
        page = self._page(config, shared_by="the main account", shared_owner="", shared_zone="SharedSync-1")
        self.assertIn("with the main account's photos, so it isn't copied twice", page)
        self.assertIn("Backed up just now", page.replace("Just now", "just now"))
        self.assertIn("photos/main/Shared", page)
        web_signals.record_library_finished("SharedSync-1", ok=False, error="boom")
        self.assertIn("The last backup of it failed", self._page(config))
        web_signals.record_library_started("SharedSync-1")
        self.assertIn("Backing up now", self._page(config))

    def test_shows_another_members_backup_of_it_as_theirs(self):
        config = _config(self.root, {"id": "member", "username": MEMBER})
        config["accounts"].append({"id": "alex", "username": "alex@example.com"})
        with web_signals.as_account("alex"):
            web_signals.record_member(shared_library="Shared", shared_zone="SharedSync-1")
            web_signals.record_library_finished("SharedSync-1", ok=True)
        page = self._page(config, shared_by="Alex", shared_owner="alex", shared_zone="SharedSync-1")
        self.assertIn("with Alex's photos", page)
        self.assertIn("Backed up just now", page.replace("Just now", "just now"))
        self.assertIn("photos/alex/Shared", page)

    def test_an_owner_who_left_is_not_shown(self):
        config = _config(self.root, {"id": "member", "username": MEMBER})
        config["photos"]["filters"]["libraries"] = ["PrimarySync"]
        page = self._page(config, shared_by="Gone", shared_owner="gone", shared_zone="SharedSync-1")
        self.assertNotIn("Gone", page)
        self.assertIn("Not backed up", page)

    def test_report_says_what_will_be_deleted(self):
        self._signed_in()
        config = _config(self.root, {"id": "member", "username": MEMBER})
        report = {
            "assets": 3,
            "on_disk": 1,
            "old_name": 1,
            "download": 1,
            "download_by_year": {"2026": 1},
            "unclaimed": 4,
            "folder": "Member",
            "samples": {},
            "deletes": True,
            "over_limit": False,
            "limit": 25,
        }
        page = self._page(config, status="review", report=report)
        self.assertIn("Ready to start", page)
        self.assertIn(
            "4 files here aren't in iCloud. Start backup deletes them, and later deletes in iCloud follow.",
            page,
        )
        page = self._page(config, report={**report, "over_limit": True})
        self.assertIn("Too many to delete (over 25%), so they're kept.", page)
        self.assertNotIn("Start backup deletes them", page)
        page = self._page(config, report={**report, "deletes": False})
        self.assertIn("4 files here aren't in iCloud. They're kept.", page)


class TestSpaceRootCleanup(_Dirs):
    """A library mapped to the root of an account's space cleans the root, not the folders beside it."""

    def _config(self, mapping, household=True, **photos):
        space = os.path.join(self.root, "photos", "main")
        config = {
            "app": {"root": self.root},
            "photos": {
                "destination": "photos/main",
                "remove_obsolete": True,
                "obsolete_delete_limit_percent": 0,
                "library_destinations": mapping,
                **photos,
            },
        }
        if household:
            config[accounts.SPACE_KEY] = "main"
        return config, space

    def _run(self, config, libraries, tracked=(), indexing=()):
        def albums(_photos, _libraries, _all, _dest, _filters, files, *_a, **_k):
            files.update(tracked)
            return 1, 0

        photos = MagicMock()
        photos.libraries = {name: MagicMock() for name in libraries}
        config["photos"]["filters"] = {"libraries": list(libraries)}
        with (
            patch.object(sync_photos, "_sync_albums_by_configuration", side_effect=albums),
            patch.object(sync_photos, "_libraries_still_indexing", return_value=set(indexing)),
        ):
            sync_photos.sync_photos(config=config, photos=photos)

    def _tree(self, space):
        for name in ("2024/kept.jpg", "2024/gone.jpg", "Shared/theirs.jpg", "Shared/2025/theirs-too.jpg"):
            _write(os.path.join(space, name), 5)
        return os.path.join(space, "2024", "kept.jpg")

    def test_the_root_is_cleaned_but_not_the_other_librarys_folder(self):
        config, space = self._config({"PrimarySync": "", "SharedLibrary": "Shared"})
        kept = self._tree(space)
        self._run(config, ["PrimarySync"], tracked={kept})
        self.assertTrue(os.path.exists(kept))
        self.assertFalse(os.path.exists(os.path.join(space, "2024", "gone.jpg")))
        # The Shared Library was not part of this run (and is not tracked);
        # its folder is mapped, so it is left alone.
        self.assertTrue(os.path.exists(os.path.join(space, "Shared", "theirs.jpg")))
        self.assertTrue(os.path.exists(os.path.join(space, "Shared", "2025", "theirs-too.jpg")))

    def test_the_root_is_cleaned_once_for_two_libraries_stored_there(self):
        config, space = self._config({"PrimarySync": "", "Other": ""})
        kept = self._tree(space)
        with patch.object(sync_photos, "remove_obsolete_files", wraps=sync_photos.remove_obsolete_files) as clean:
            self._run(config, ["PrimarySync", "Other"], tracked={kept})
        clean.assert_called_once()
        self.assertFalse(os.path.exists(os.path.join(space, "2024", "gone.jpg")))

    def test_a_library_stored_at_the_root_that_is_indexing_skips_the_root(self):
        config, space = self._config({"PrimarySync": "", "Other": ""})
        kept = self._tree(space)
        with self.assertLogs(sync_photos.LOGGER, "WARNING") as logs:
            self._run(config, ["PrimarySync", "Other"], tracked={kept}, indexing={"Other"})
        self.assertTrue(os.path.exists(os.path.join(space, "2024", "gone.jpg")))
        self.assertIn("could not be read, or is still being indexed", "\n".join(logs.output))

    def test_an_unmapped_library_still_never_cleans_the_root(self):
        config, space = self._config({"PrimarySync": "Mine"})
        self._tree(space)
        with self.assertLogs(sync_photos.LOGGER, "WARNING") as logs:
            self._run(config, ["Unmapped"])
        self.assertTrue(os.path.exists(os.path.join(space, "2024", "gone.jpg")))
        self.assertIn("no library_destinations entry", "\n".join(logs.output))

    def test_without_a_space_cleanup_is_as_it_was(self):
        # Additive: a config without accounts: keeps today's walk, with no
        # folders left out and none of the new root checks.
        config, space = self._config({"PrimarySync": "", "SharedLibrary": "Shared"}, household=False)
        kept = self._tree(space)
        with patch.object(sync_photos, "remove_obsolete_files") as clean:
            self._run(config, ["PrimarySync"], tracked={kept})
        clean.assert_called_once()
        self.assertIsNone(clean.call_args.kwargs["exclude_dirs"])
        self.assertIsNone(clean.call_args.kwargs["recycle_bin"])

    def test_a_mapping_outside_or_at_the_folder_is_not_a_folder_to_leave_alone(self):
        self.assertEqual(
            sync_photos._nested_directories(  # noqa: SLF001
                "/d/main",
                "/d",
                {"A": "main", "B": "other", "C": "main/Shared", "D": "main/x/y/"},
            ),
            {"/d/main/Shared", "/d/main/x/y"},
        )

    def _root_config(self, mapping):
        # The main account with paths from the photos root: the destination is the root.
        config = {
            "app": {"root": self.root},
            "photos": {
                "destination": "photos",
                "remove_obsolete": True,
                "obsolete_delete_limit_percent": 0,
                "library_destinations": mapping,
            },
            accounts.ROOT_KEY: "main",
        }
        return config, os.path.join(self.root, "photos")

    def test_a_library_inside_the_main_folder_is_left_alone_by_its_cleanup(self):
        config, root = self._root_config({"PrimarySync": "main", "SharedLibrary": "main/Shared"})
        kept = self._tree(os.path.join(root, "main"))
        self._run(config, ["PrimarySync"], tracked={kept})
        self.assertFalse(os.path.exists(os.path.join(root, "main", "2024", "gone.jpg")))
        self.assertTrue(os.path.exists(os.path.join(root, "main", "Shared", "theirs.jpg")))

    def test_a_library_beside_the_folders_is_cleaned_in_its_own_folder(self):
        config, root = self._root_config({"PrimarySync": "main", "SharedLibrary": "Shared"})
        kept = self._tree(os.path.join(root, "main"))
        _write(os.path.join(root, "Shared", "old.jpg"), 5)
        _write(os.path.join(root, "someone", "theirs.jpg"), 5)
        bin_ = MagicMock()
        with (
            patch.object(sync_photos.recycle_bin, "from_config", return_value=bin_),
            patch.object(sync_photos, "remove_obsolete_files") as clean,
        ):
            self._run(config, ["PrimarySync", "SharedSync-ABC"], tracked={kept})
        self.assertEqual(
            sorted(c.args[0] for c in clean.call_args_list),
            [os.path.join(root, "Shared"), os.path.join(root, "main")],
        )
        # The bin files each under its folder from the root: no account folder in front.
        self.assertEqual(sorted(c.args[0] for c in bin_.within.call_args_list), ["Shared", "main"])
        self.assertTrue(os.path.exists(os.path.join(root, "someone", "theirs.jpg")))

    def test_two_libraries_in_one_folder_wait_for_each_other(self):
        config, root = self._root_config({"PrimarySync": "main", "Other": "main"})
        kept = self._tree(os.path.join(root, "main"))
        with self.assertLogs(sync_photos.LOGGER, "WARNING") as logs:
            self._run(config, ["PrimarySync", "Other"], tracked={kept}, indexing={"Other"})
        self.assertTrue(os.path.exists(os.path.join(root, "main", "2024", "gone.jpg")))
        self.assertIn("could not be read, or is still being indexed", "\n".join(logs.output))

    def test_an_unmapped_library_is_kept_in_the_main_folder_and_never_cleaned(self):
        config, root = self._root_config({"PrimarySync": "main"})
        kept = self._tree(os.path.join(root, "main"))
        seen = {}

        def albums(_photos, _libraries, _all, _dest, _filters, files, *_a, **kwargs):
            seen.update(kwargs["library_destinations"])
            files.add(kept)
            return 1, 0

        photos = MagicMock()
        photos.libraries = {"PrimarySync": MagicMock(), "Mystery": MagicMock()}
        config["photos"]["filters"] = {"libraries": ["PrimarySync", "Mystery"]}
        with (
            patch.object(sync_photos, "_sync_albums_by_configuration", side_effect=albums),
            patch.object(sync_photos, "_libraries_still_indexing", return_value=set()),
            self.assertLogs(sync_photos.LOGGER, "WARNING") as logs,
        ):
            sync_photos.sync_photos(config=config, photos=photos)
        self.assertEqual(seen, {"PrimarySync": "main", "Mystery": os.path.join("main", "Mystery")})
        self.assertIn("kept in main/Mystery and never cleaned", "\n".join(logs.output))
        self.assertFalse(os.path.exists(os.path.join(root, "main", "2024", "gone.jpg")))
        mapping = {"PrimarySync": "main"}
        self.assertEqual(sync_photos._household_fallback({}, ["Mystery"], mapping), (mapping, {}))  # noqa: SLF001

    def test_the_recycle_bin_files_each_account_under_its_own_folder(self):
        config, space = self._config({"PrimarySync": "", "SharedLibrary": "Shared"})
        self._tree(space)
        bin_ = MagicMock()
        with (
            patch.object(sync_photos.recycle_bin, "from_config", return_value=bin_),
            patch.object(sync_photos, "remove_obsolete_files") as clean,
        ):
            self._run(config, ["PrimarySync"])
        bin_.within.assert_called_once_with("main")
        self.assertIs(clean.call_args.kwargs["recycle_bin"], bin_.within.return_value)
        # One destination, no mapping: the whole space, still under its folder.
        config["photos"]["library_destinations"] = {}
        bin_.reset_mock()
        with (
            patch.object(sync_photos.recycle_bin, "from_config", return_value=bin_),
            patch.object(sync_photos, "remove_obsolete_files"),
        ):
            self._run(config, ["PrimarySync"])
        bin_.within.assert_called_once_with("main")


class TestExcludedFolders(unittest.TestCase):
    def test_excluded_folders_are_neither_removed_nor_counted(self):
        import shutil
        import tempfile

        from src.photo_cleanup_utils import remove_obsolete_files

        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        for name in ("a.jpg", "gone.jpg", "Shared/x.jpg", "Shared/y.jpg", "Shared/z.jpg", "Sharedness/q.jpg"):
            _write(os.path.join(root, name), 1)
        kept = {os.path.join(root, "a.jpg")}
        # 2 of 3 counted files would be removed; with Shared counted it is 5 of 6.
        removed = remove_obsolete_files(root, kept, limit_percent=70, exclude_dirs={os.path.join(root, "Shared")})
        self.assertEqual(
            sorted(os.path.relpath(p, root) for p in removed),
            ["Sharedness/q.jpg", "gone.jpg"],
        )
        self.assertTrue(os.path.exists(os.path.join(root, "Shared", "x.jpg")))
