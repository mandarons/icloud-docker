"""Tests for a household member's settings, folder safety and own state file."""

import json
import os

import tests  # noqa: F401 - sets ENV_CONFIG_FILE_PATH via tests/__init__
from src import accounts, web_signals
from tests.test_photo_adopt import MAIN, MEMBER, _config, _Dirs


class TestMemberConfig(_Dirs):
    def test_defaults(self):
        config = _config(self.root)
        member = accounts.member_config(config, accounts.Account("member", MEMBER))
        self.assertEqual(member["drive"]["destination"], "drive/member")
        self.assertNotIn("accounts", member)
        self.assertEqual(
            member["app"]["credentials"],
            {"username": MEMBER, "retry_login_interval": 600},
        )
        photos = member["photos"]
        # The personal library fills the member's folder.
        self.assertEqual(photos["destination"], "photos/member")
        self.assertNotIn("library_destinations", photos)
        self.assertEqual(photos["filters"]["libraries"], ["PrimarySync"])
        self.assertNotIn("albums", photos["filters"])
        self.assertFalse(photos["remove_obsolete"])
        self.assertFalse(photos["all_albums"])
        self.assertEqual(photos["filename_format"], "simple")
        self.assertEqual(member[accounts.SPACE_KEY], "member")
        # The shared config is untouched.
        self.assertEqual(config["app"]["credentials"]["username"], MAIN)
        self.assertEqual(config["photos"]["filters"]["albums"], ["Trip"])
        self.assertEqual(config["photos"]["destination"], "photos")
        self.assertNotIn(accounts.SPACE_KEY, config)

    def test_a_folder_of_its_own_and_the_configured_destinations(self):
        config = _config(self.root, {"id": "member", "folder": "Member"})
        config["photos"]["destination"] = "pics/"
        config["drive"]["destination"] = "files"
        member = accounts.member_config(config, accounts.Account("member", MEMBER, folder="Member"))
        self.assertEqual(member["photos"]["destination"], "pics/Member")
        self.assertEqual(member["drive"]["destination"], "files/Member")
        bare = accounts.member_config({"photos": None, "drive": {}}, accounts.Account("member", MEMBER))
        self.assertEqual(bare["photos"]["destination"], "photos/member")
        self.assertEqual(bare["drive"]["destination"], "drive/member")

    def test_overrides_and_ignored_keys(self):
        entry = {
            "id": "member",
            "photos": {
                "library_destinations": {"PrimarySync": "Member"},
                "folder_format": "%Y/%m/%d",
                "all_folder": "",
                "adopt": "icloudpd",
                "filename_format": "metadata",
            },
        }
        with self.assertLogs(accounts.LOGGER, level="WARNING") as logs:
            member = accounts.member_config(_config(self.root, entry), accounts.Account("member", MEMBER))
        photos = member["photos"]
        self.assertNotIn("library_destinations", photos)
        self.assertEqual(photos["folder_format"], "%Y/%m/%d")
        self.assertEqual(photos["all_folder"], "")
        self.assertEqual(photos["adopt"], "icloudpd")
        self.assertEqual(photos["filename_format"], "simple")
        self.assertIn("filename_format", "\n".join(logs.output))
        self.assertIn("library_destinations", "\n".join(logs.output))

    def test_shared_albums_are_the_main_accounts(self):
        config = _config(self.root, {"id": "member", "username": MEMBER, "folder": "shared albums"})
        self.assertEqual([a.id for a in accounts.get_accounts(config)], ["member"])
        config["photos"]["shared_albums"] = True
        self.assertIn("folder", accounts.get_blocked(config)["member"])
        member = accounts.member_config(config, accounts.Account("member", MEMBER))
        self.assertNotIn("shared_albums", member["photos"])
        self.assertTrue(config["photos"]["shared_albums"])

    def test_sparse_config(self):
        config = {
            "app": {"credentials": "junk"},
            "photos": None,
            "accounts": [{"id": "member", "photos": "junk"}],
        }
        member = accounts.member_config(config, accounts.Account("member", MEMBER))
        self.assertEqual(member["app"]["credentials"], {"username": MEMBER})
        self.assertEqual(member["photos"]["filters"], {"libraries": ["PrimarySync"]})
        self.assertEqual(accounts._entry(None, "member"), {})  # noqa: SLF001


class TestIdentity(_Dirs):
    def test_slug(self):
        for text, expected in (
            ("Eric", "eric"),
            ("Zoë O'Brien", "zoe-o-brien"),
            ("  --a.b--  ", "a-b"),
            ("x" * 40, "x" * 32),
            ("x" * 31 + "-y", "x" * 31),
            ("日本", "me"),
            ("", "me"),
        ):
            self.assertEqual(accounts.slug(text), expected, text)

    def test_the_main_id_and_folder(self):
        config = _config(self.root)
        self.assertEqual((accounts.primary_id(config), accounts.primary_folder(config)), ("main", "main"))
        config["app"]["credentials"]["username"] = "Jo.Doe+x@example.com"
        self.assertEqual(accounts.primary_id(config), "jo-doe-x")
        config["app"]["credentials"]["name"] = "Jo Doe"
        self.assertEqual(accounts.primary_id(config), "jo-doe")
        self.assertEqual(accounts.primary_folder(config), "jo-doe")
        config["app"]["credentials"]["folder"] = "Jo's Stuff"
        self.assertEqual(accounts.primary_folder(config), "Jo's Stuff")
        self.assertEqual(accounts.primary_id(None), "me")
        self.assertEqual(accounts.primary_id({"app": {"credentials": "junk"}}), "me")

    def test_a_bad_main_folder_falls_back_to_the_id(self):
        config = _config(self.root)
        for bad in ("a/b", ".hidden", "..", "x" * 65, "a\\b"):
            config["app"]["credentials"]["folder"] = bad
            with self.assertLogs(accounts.LOGGER, "WARNING") as logs:
                self.assertEqual(accounts.primary_folder(config), "main", bad)
            self.assertIn("app.credentials.folder", logs.output[0])

    def test_folder_problems(self):
        self.assertIsNone(accounts.folder_problem("Alex"))
        self.assertIn("empty", accounts.folder_problem("  "))
        self.assertIn("slashes", accounts.folder_problem("a/b"))
        self.assertIn("dot", accounts.folder_problem(".a"))
        self.assertIn("64", accounts.folder_problem("x" * 65))

    def test_an_entrys_folder_defaults_to_its_id(self):
        config = _config(self.root, {"id": "member", "username": MEMBER})
        self.assertEqual(accounts.get_accounts(config)[0].folder, "member")
        config["accounts"][0]["folder"] = " Member "
        self.assertEqual(accounts.get_accounts(config)[0].folder, "Member")


class TestCollisions(_Dirs):
    def _config(self, *entries):
        config = _config(self.root)
        del config["photos"]["library_destinations"]
        config["accounts"] = list(entries)
        return config

    def test_no_clash(self):
        config = self._config({"id": "alex"}, {"id": "sam", "folder": "Sam"})
        self.assertEqual([a.id for a in accounts.get_accounts(config)], ["alex", "sam"])
        self.assertEqual(accounts.get_blocked(config), {})

    def test_a_member_with_the_main_accounts_id(self):
        config = self._config({"id": "main"}, {"id": "sam"})
        with self.assertLogs(accounts.LOGGER, "WARNING") as logs:
            self.assertEqual([a.id for a in accounts.get_accounts(config)], ["sam"])
        self.assertIn("app.credentials.name", logs.output[0])
        self.assertIn("app.credentials.name", accounts.get_blocked(config)["main"])
        # Naming the main account frees the id.
        config["app"]["credentials"]["name"] = "me"
        self.assertEqual([a.id for a in accounts.get_accounts(config)], ["main", "sam"])

    def test_a_folder_that_is_the_main_accounts_or_a_members(self):
        config = self._config(
            {"id": "alex", "folder": "MAIN"},
            {"id": "sam", "folder": "Shared"},
            {"id": "kim", "folder": "shared"},
        )
        with self.assertLogs(accounts.LOGGER, "WARNING"):
            self.assertEqual([a.id for a in accounts.get_accounts(config)], ["sam"])
        blocked = accounts.get_blocked(config)
        self.assertIn("the main account's", blocked["alex"])
        self.assertIn("already sam's", blocked["kim"])
        self.assertIn("Set folder", blocked["kim"])

    def test_a_folder_the_main_account_points_a_library_at(self):
        config = self._config({"id": "alex"}, {"id": "sam", "folder": "shared"})
        config["photos"]["library_destinations"] = {"PrimarySync": "{folder}", "SharedLibrary": "Shared/lib"}
        with self.assertLogs(accounts.LOGGER, "WARNING"):
            self.assertEqual([a.id for a in accounts.get_accounts(config)], ["alex"])
        self.assertIn("main account keeps a library", accounts.get_blocked(config)["sam"])

    def test_a_folder_that_cannot_be_one(self):
        config = self._config({"id": "alex", "folder": "a/b"})
        with self.assertLogs(accounts.LOGGER, "WARNING"):
            self.assertEqual(accounts.get_accounts(config), [])
        self.assertIn("one name", accounts.get_blocked(config)["alex"])

    def test_the_same_name_in_two_unicode_forms_is_one_folder(self):
        config = self._config({"id": "alex", "folder": "Zo\u00eb"}, {"id": "sam", "folder": "Zoe\u0308"})
        with self.assertLogs(accounts.LOGGER, "WARNING"):
            self.assertEqual([a.id for a in accounts.get_accounts(config)], ["alex"])

    def test_not_a_list_and_nothing_to_read(self):
        with self.assertLogs(accounts.LOGGER, "WARNING"):
            self.assertEqual(accounts.get_blocked({"accounts": "junk"}), {})
        self.assertEqual(accounts.get_blocked({"accounts": []}), {})
        self.assertFalse(accounts.household_mode({"accounts": []}))
        self.assertTrue(accounts.household_mode(self._config({"id": "alex"})))


class TestPrimaryConfig(_Dirs):
    def _moved(self, folder="main"):
        with open(accounts.move_marker_path(), "w", encoding="utf-8") as f:
            json.dump({"moved": True, "folder": folder, "at": 1}, f)

    def test_without_accounts_nothing_changes(self):
        config = _config(self.root)
        del config["accounts"]
        self._moved()
        self.assertIs(accounts.primary_config(config), config)
        self.assertIsNone(accounts.primary_config(None))
        self.assertEqual(accounts.marker_dir(config, "/x/photos", "photos"), "/x/photos")

    def test_unmoved_means_unchanged(self):
        config = _config(self.root)
        del config["photos"]["library_destinations"]
        self.assertIs(accounts.primary_config(config), config)
        self._moved("someone-else")
        # Moved into another folder: held, not synced at the old root.
        held = accounts.primary_config(config)
        self.assertEqual(held[accounts.HOLD_KEY], "someone-else")
        self.assertEqual(held["photos"]["destination"], "photos")

    def test_moved_puts_everything_inside_its_folder(self):
        config = _config(self.root)
        del config["photos"]["library_destinations"]
        config["photos"]["destination"] = "pics"
        del config["drive"]["destination"]
        self._moved()
        effective = accounts.primary_config(config)
        self.assertEqual(effective["photos"]["destination"], "pics/main")
        self.assertEqual(effective["drive"]["destination"], "drive/main")
        self.assertEqual(effective[accounts.SPACE_KEY], "main")
        self.assertNotIn(accounts.ROOT_KEY, effective)
        self.assertEqual(config["photos"]["destination"], "pics")
        self.assertNotIn(accounts.SPACE_KEY, config)
        self.assertEqual(accounts.marker_dir(effective, "/x/pics/main", "photos"), "/x/pics")
        self.assertEqual(accounts.marker_dir(effective, "/x/drive/main", "drive"), "/x/drive")

    def _mapped(self, mapping):
        config = _config(self.root)
        config["photos"]["library_destinations"] = mapping
        return config

    def test_mapped_paths_start_at_the_photos_root(self):
        config = self._mapped({"PrimarySync": "{folder}", "SharedLibrary": "Shared", "Other": "{id}/Other/"})
        config["photos"]["destination"] = "pics"
        self._moved()
        effective = accounts.primary_config(config)
        self.assertEqual(
            effective["photos"]["library_destinations"],
            {"PrimarySync": "main", "SharedLibrary": "Shared", "Other": "main/Other"},
        )
        self.assertEqual(effective["photos"]["destination"], "pics")
        self.assertEqual(effective[accounts.ROOT_KEY], "main")
        self.assertEqual(accounts.marker_dir(effective, "/x/pics", "photos"), "/x/pics")
        # Drive is in the folder, with its marker at the top.
        self.assertEqual(effective["drive"]["destination"], "drive/main")
        self.assertEqual(effective[accounts.SPACE_KEY], "main")
        self.assertEqual(accounts.marker_dir(effective, "/x/drive/main", "drive"), "/x/drive")
        self.assertEqual(config["photos"]["library_destinations"]["PrimarySync"], "{folder}")

    def test_until_the_move_is_done_a_mapped_account_is_untouched(self):
        config = self._mapped({"PrimarySync": "", "SharedLibrary": "Shared"})
        self.assertIs(accounts.primary_config(config), config)

    def test_a_folder_name_can_be_a_path_from_the_root(self):
        config = self._mapped({"PrimarySync": "{folder}", "SharedLibrary": "{folder}/Shared", "x": "Albums"})
        self.assertEqual(accounts.outside_folders(config), {"main", "Albums"})
        self._moved()
        effective = accounts.primary_config(config)
        self.assertEqual(accounts.shared_library_folder(effective), "photos/main/Shared")
        self.assertEqual(accounts.outside_folders({"photos": None}), set())
        self.assertEqual(accounts.outside_folders({"photos": {"library_destinations": ["junk"]}}), set())

    def test_a_shared_library_the_mapping_doesnt_name_is_in_the_main_folder(self):
        self._moved()
        effective = accounts.primary_config(self._mapped({"PrimarySync": "{folder}"}))
        self.assertEqual(accounts.shared_library_folder(effective), "photos/main")

    def test_an_empty_path_or_a_dot_is_the_main_folder(self):
        config = self._mapped({"PrimarySync": "", "Other": " . ", "SharedLibrary": "shared"})
        self._moved()
        effective = accounts.primary_config(config)
        self.assertEqual(
            effective["photos"]["library_destinations"],
            {"PrimarySync": "main", "Other": "main", "SharedLibrary": "shared"},
        )

    def test_a_path_that_cannot_be_one_goes_in_the_main_folder(self):
        bad = {"A": "/abs", "B": "..", "C": "../up", "D": "{folder}/../..", "E": "{folder}/..", "G": "x/../y"}
        config = self._mapped(bad)
        self._moved()
        self.assertEqual(accounts.outside_folders(config), {"main", "y"})
        with self.assertLogs(accounts.LOGGER, "ERROR") as logs:
            effective = accounts.primary_config(config)
        paths = effective["photos"]["library_destinations"]
        self.assertEqual({k: v for k, v in paths.items() if k != "G"}, {k: f"main/{k}" for k in "ABCDE"})
        self.assertEqual(paths["G"], "y")
        self.assertEqual(len(logs.output), 5)
        self.assertIn("Paths start at the photos folder", logs.output[0])

    def test_a_section_the_config_lacks_stays_off(self):
        config = _config(self.root)
        del config["drive"]
        config["photos"] = None
        self._moved()
        self._moved()
        effective = accounts.primary_config(config)
        self.assertNotIn("drive", effective)
        self.assertEqual(effective["photos"], {"destination": "photos/main"})

    def test_the_main_accounts_passes_check_the_marker_at_the_top(self):
        self._passes_check_the_marker(mapped=False)

    def test_the_marker_is_at_the_photos_folder_itself_when_libraries_are_mapped(self):
        self._passes_check_the_marker(mapped=True)

    def _passes_check_the_marker(self, mapped):
        from unittest.mock import MagicMock, patch

        from src import sync
        from tests.test_photo_adopt import _write

        config = _config(self.root)
        if not mapped:
            del config["photos"]["library_destinations"]
        config["photos"]["require_mount_marker"] = True
        config["drive"]["require_mount_marker"] = True
        self._moved()
        effective = accounts.primary_config(config)
        state = sync.SyncState()
        with (
            patch("src.sync.sync_photos.sync_photos", return_value=(0, 0)) as photos,
            patch("src.sync.sync_drive.sync_drive", return_value=set()) as drive,
        ):
            # Missing marker: both skip, even with the folder in place.
            self.assertIsNone(sync._perform_photos_sync(effective, MagicMock(), state, 60))  # noqa: SLF001
            self.assertIsNone(sync._perform_drive_sync(effective, MagicMock(), state, 60))  # noqa: SLF001
            photos.assert_not_called()
            _write(os.path.join(self.root, "photos", sync.config_parser.get_mount_marker_filename(effective)), 0)
            _write(os.path.join(self.root, "drive", sync.config_parser.get_mount_marker_filename(effective)), 0)
            self.assertIsNotNone(sync._perform_photos_sync(effective, MagicMock(), state, 60))  # noqa: SLF001
            self.assertIsNotNone(sync._perform_drive_sync(effective, MagicMock(), state, 60))  # noqa: SLF001
            photos.assert_called_once()
            drive.assert_called_once()
        self.assertEqual(os.path.isdir(os.path.join(self.root, "photos", "main")), not mapped)

    def test_the_marker(self):
        self.assertFalse(accounts.move_done("main"))
        for junk in ("not json", "[1]"):
            with open(accounts.move_marker_path(), "w", encoding="utf-8") as f:
                f.write(junk)
            self.assertFalse(accounts.move_done("main"), junk)
        self._moved()
        self.assertTrue(accounts.move_done("main"))
        self.assertFalse(accounts.move_done("other"))


class TestMemberState(_Dirs):
    def test_member_file_is_separate(self):
        web_signals.record_sync_completion("photos", files_downloaded=5)
        with web_signals.as_account("member"):
            self.assertEqual(web_signals.get_sync_state("photos"), {})
            web_signals.record_member(status="ok", detail="fine")
            web_signals.record_member(detail=None, report={"a": 1})
            self.assertEqual(web_signals.get_member(), {"status": "ok", "report": {"a": 1}})
            self.assertTrue(os.path.isfile(os.path.join(self.dir, "accounts", "member", "state.json")))
        self.assertEqual(web_signals.get_member(), {})
        self.assertEqual(web_signals.get_sync_state("photos")["files_downloaded"], 5)
        self.assertIsNone(web_signals.ACCOUNT.get())

    def test_junk_member_entry(self):
        with web_signals.as_account("member"):
            web_signals._save_state({"_member": "junk"})  # noqa: SLF001
            self.assertEqual(web_signals.get_member(), {})
            web_signals.record_member(status="ok")
            self.assertEqual(web_signals.get_member(), {"status": "ok"})
