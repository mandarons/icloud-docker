"""Tests for the one-time move of the main account's files into its own folder."""

import json
import os
from unittest.mock import MagicMock, patch

import tests  # noqa: F401 - sets ENV_CONFIG_FILE_PATH via tests/__init__
from src import accounts, household_move, member_sync, sync, web_signals
from tests.test_photo_adopt import MAIN, MEMBER, _Dirs, _write


def _config(root, **extra):
    config = {
        "app": {"root": root, "credentials": {"username": MAIN}},
        "photos": {"destination": "photos", "sync_interval": -1},
        "drive": {"destination": "drive", "sync_interval": -1},
        "accounts": [{"id": "alex", "username": MEMBER}],
    }
    config.update(extra)
    return config


class _Move(_Dirs):
    def setUp(self):
        super().setUp()
        self.photos = os.path.join(self.root, "photos")
        self.drive = os.path.join(self.root, "drive")
        self.config = _config(self.root)

    def _old_install(self):
        _write(os.path.join(self.photos, ".mounted"), 0)
        _write(os.path.join(self.drive, ".mounted"), 0)
        _write(os.path.join(self.photos, "All Photos", "2024", "05", "IMG_1.HEIC"), 10)
        _write(os.path.join(self.photos, "All Photos", "2024", "06", "IMG_2.HEIC"), 20)
        _write(os.path.join(self.photos, "Shared", "x.jpg"), 5)
        _write(os.path.join(self.photos, "loose.txt"), 1)
        _write(os.path.join(self.drive, "Docs", "a", "b.txt"), 3)

    def _marker(self):
        with open(accounts.move_marker_path(), encoding="utf-8") as f:
            return json.load(f)

    def _progress(self):
        with open(household_move._progress_path(), encoding="utf-8") as f:  # noqa: SLF001
            return json.load(f)


class TestState(_Move):
    def test_off_without_members(self):
        self.assertEqual(household_move.state(None), "off")
        del self.config["accounts"]
        self._old_install()
        self.assertEqual(household_move.state(self.config), "off")
        self.assertFalse(os.path.exists(accounts.move_marker_path()))

    def test_a_fresh_install_is_done_at_once(self):
        _write(os.path.join(self.photos, ".mounted"), 0)
        _write(os.path.join(self.drive, ".mounted"), 0)
        os.makedirs(os.path.join(self.photos, "alex"))
        os.makedirs(os.path.join(self.photos, "@eaDir"))
        os.makedirs(os.path.join(self.drive, "#recycle"))
        _write(os.path.join(self.photos, ".uuid"), 1)
        self.assertEqual(household_move.state(self.config), "done")
        self.assertEqual(self._marker()["folder"], "main")
        self.assertTrue(self._marker()["moved"])
        self.assertEqual(household_move.state(self.config), "done")

    def _never_marked(self, expected):
        self.assertEqual(household_move.state(self.config), "unavailable")
        self.assertIn(expected, household_move.unavailable(self.config))
        self.assertFalse(os.path.exists(accounts.move_marker_path()))

    def _require_markers(self):
        for service in ("photos", "drive"):
            self.config[service]["require_mount_marker"] = True

    def test_a_folder_a_library_points_at_stays(self):
        self.config["photos"]["library_destinations"] = {"PrimarySync": "{folder}", "SharedLibrary": "Shared"}
        self._old_install()
        moving = {e["service"]: e for e in household_move.plan(self.config)}
        # All Photos and loose.txt move; Shared stays where it is.
        self.assertEqual((moving["photos"]["folders"], moving["photos"]["files"]), (1, 1))

    def test_a_folder_not_made_yet_is_empty(self):
        # A fresh install hasn't created them; the first sync would write to
        # the old root and then need a move.
        self.assertIsNone(household_move.unavailable(self.config))
        self.assertEqual(household_move.state(self.config), "done")
        self.assertTrue(self._marker()["moved"])

    def test_a_missing_folder_is_not_empty_when_a_mount_marker_is_required(self):
        self._require_markers()
        self._never_marked("photos doesn't exist yet, and its mount marker is required")

    def test_an_unreadable_folder_is_never_taken_for_an_empty_one(self):
        os.makedirs(self.photos)
        os.makedirs(self.drive)
        real = os.scandir

        def deny(path):
            if os.fspath(path) == self.drive:
                raise PermissionError(13, "Permission denied")
            return real(path)

        with patch.object(os, "scandir", side_effect=deny):
            self._never_marked("drive can't be read")
        self.assertEqual(household_move.state(self.config), "done")

    def test_a_folder_without_a_required_mount_marker_is_never_taken_for_an_empty_one(self):
        os.makedirs(self.photos)
        os.makedirs(self.drive)
        self._require_markers()
        self._never_marked("photos has no .mounted file")
        _write(os.path.join(self.photos, ".mounted"), 0)
        self._never_marked("drive has no .mounted file")
        _write(os.path.join(self.drive, ".mounted"), 0)
        self.assertEqual(household_move.state(self.config), "done")

    def test_a_folder_without_a_marker_nobody_requires_is_empty(self):
        os.makedirs(self.photos)
        os.makedirs(self.drive)
        self.assertEqual(household_move.state(self.config), "done")

    def test_an_old_install_needs_the_move(self):
        self._old_install()
        self.assertEqual(household_move.state(self.config), "needed")
        household_move.request()
        self.assertEqual(household_move.state(self.config), "requested")
        self.assertFalse(os.path.exists(accounts.move_marker_path()))

    def test_what_would_move(self):
        self._old_install()
        # Account folders (any case) stay, wherever they came from.
        os.makedirs(os.path.join(self.photos, "ALEX"))
        os.makedirs(os.path.join(self.photos, "main"))
        os.makedirs(os.path.join(self.photos, "@eaDir"))
        self.assertEqual(
            household_move.plan(self.config),
            [
                {"service": "photos", "from": "photos", "to": "photos/main", "folders": 2, "files": 1},
                {"service": "drive", "from": "drive", "to": "drive/main", "folders": 1, "files": 0},
            ],
        )
        del self.config["drive"]
        self.assertEqual([p["service"] for p in household_move.plan(self.config)], ["photos"])

    def test_a_missing_folder_has_nothing_to_move(self):
        self.assertEqual(household_move.plan(self.config), [])

    def test_a_changed_folder_setting_after_the_move(self):
        self._old_install()
        household_move.request()
        household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "done")
        self.config["app"]["credentials"]["folder"] = "Eric"
        self.assertEqual(household_move.state(self.config), "renamed")
        self.assertEqual(
            household_move.renamed_message(self.config),
            "Rename photos/main to photos/Eric by hand, or set folder back to main",
        )
        # The main account's passes wait until the setting is put right.
        held = accounts.primary_config(self.config)
        self.assertEqual(held[accounts.HOLD_KEY], "main")
        self.assertEqual(held["photos"]["destination"], "photos")
        self.assertNotIn(accounts.HOLD_KEY, self.config)
        self.config["app"]["credentials"]["folder"] = "main"
        self.assertIsNone(household_move.renamed_message(self.config))
        self.assertNotIn(accounts.HOLD_KEY, accounts.primary_config(self.config))

    def test_the_rename_message_names_the_drive_when_there_is_no_photos(self):
        self._old_install()
        household_move.request()
        household_move.run(self.config)
        del self.config["photos"]
        self.config["app"]["credentials"]["folder"] = "Eric"
        self.assertIn("Rename drive/main to drive/Eric", household_move.renamed_message(self.config))


class TestRun(_Move):
    def test_nothing_happens_without_a_request(self):
        self._old_install()
        household_move.run(self.config)
        household_move.run(None)
        self.assertTrue(os.path.exists(os.path.join(self.photos, "loose.txt")))
        self.assertFalse(os.path.exists(accounts.move_marker_path()))

    def test_the_move_is_a_rename_into_the_folder(self):
        self._old_install()
        os.makedirs(os.path.join(self.photos, "alex"))
        inode = os.stat(os.path.join(self.photos, "All Photos")).st_ino
        household_move.request()
        with self.assertLogs(household_move.LOGGER, "INFO") as logs:
            household_move.run(self.config)
        space = os.path.join(self.photos, "main")
        self.assertEqual(os.stat(os.path.join(space, "All Photos")).st_ino, inode)
        for name in ("All Photos/2024/05/IMG_1.HEIC", "All Photos/2024/06/IMG_2.HEIC", "Shared/x.jpg", "loose.txt"):
            self.assertTrue(os.path.isfile(os.path.join(space, name)), name)
        self.assertTrue(os.path.isfile(os.path.join(self.drive, "main", "Docs", "a", "b.txt")))
        # Left at the top: the mount marker and the other accounts' folders.
        self.assertEqual(sorted(os.listdir(self.photos)), [".mounted", "alex", "main"])
        self.assertEqual(sorted(os.listdir(self.drive)), [".mounted", "main"])
        self.assertEqual(self._marker()["folder"], "main")
        self.assertFalse(os.path.exists(household_move.request_path()))
        self.assertFalse(os.path.exists(household_move._progress_path()))  # noqa: SLF001
        self.assertIn("4 top-level entries", logs.output[0])
        self.assertEqual(household_move.state(self.config), "done")
        # And from now on the main account works inside its folder.
        effective = accounts.primary_config(self.config)
        self.assertEqual(effective["photos"]["destination"], "photos/main")
        self.assertEqual(effective["drive"]["destination"], "drive/main")

    def test_shared_albums_stay_at_the_top_when_they_are_backed_up(self):
        self._old_install()
        album = os.path.join("Shared Albums", "Beach Week", "IMG_1.JPG")
        _write(os.path.join(self.photos, album), 5)
        self.config["photos"]["shared_albums"] = True
        household_move.request()
        household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "done")
        self.assertEqual(sorted(os.listdir(self.photos)), [".mounted", "Shared Albums", "main"])
        self.assertTrue(os.path.isfile(os.path.join(self.photos, album)))

    def test_photos_already_where_the_paths_say_stay_and_only_drive_moves(self):
        self.config["photos"]["library_destinations"] = {"PrimarySync": "Robin", "SharedLibrary": "Shared"}
        self._old_install()
        os.rename(os.path.join(self.photos, "All Photos"), os.path.join(self.photos, "Robin"))
        os.unlink(os.path.join(self.photos, "loose.txt"))
        self.assertEqual([e["service"] for e in household_move.plan(self.config)], ["drive"])
        household_move.request()
        household_move.run(self.config)
        self.assertEqual(sorted(os.listdir(self.photos)), [".mounted", "Robin", "Shared"])
        self.assertTrue(os.path.isfile(os.path.join(self.drive, "main", "Docs", "a", "b.txt")))
        self.assertEqual(household_move.state(self.config), "done")
        effective = accounts.primary_config(self.config)
        self.assertEqual(effective["photos"]["destination"], "photos")
        self.assertEqual(effective["drive"]["destination"], "drive/main")

    def test_an_install_mapped_to_the_root_moves_its_tree_in_and_shared_stays(self):
        self.config["photos"]["library_destinations"] = {"PrimarySync": "", "SharedLibrary": "Shared"}
        self._old_install()
        inode = os.stat(os.path.join(self.photos, "All Photos")).st_ino
        household_move.request()
        household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "done")
        self.assertEqual(sorted(os.listdir(self.photos)), [".mounted", "Shared", "main"])
        self.assertEqual(os.stat(os.path.join(self.photos, "main", "All Photos")).st_ino, inode)
        self.assertTrue(os.path.isfile(os.path.join(self.photos, "Shared", "x.jpg")))
        effective = accounts.primary_config(self.config)
        self.assertEqual(effective["photos"]["library_destinations"], {"PrimarySync": "main", "SharedLibrary": "Shared"})

    def test_a_mapped_account_with_nothing_to_move_switches_over_at_once(self):
        self.config["photos"]["library_destinations"] = {"PrimarySync": "", "SharedLibrary": "Shared"}
        del self.config["drive"]
        _write(os.path.join(self.photos, ".mounted"), 0)
        _write(os.path.join(self.photos, "main", "2024", "a.jpg"), 1)
        _write(os.path.join(self.photos, "Shared", "x.jpg"), 5)
        _write(os.path.join(self.photos, "@eaDir", "t"), 1)
        os.makedirs(os.path.join(self.photos, "alex"))
        self.assertIs(accounts.primary_config(self.config), self.config)
        household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "done")
        effective = accounts.primary_config(self.config)
        self.assertEqual(effective["photos"]["library_destinations"], {"PrimarySync": "main", "SharedLibrary": "Shared"})
        self.assertEqual(effective["photos"]["destination"], "photos")

    def test_a_library_already_in_the_main_folder_takes_the_rest_in(self):
        self.config["photos"]["library_destinations"] = {"PrimarySync": "{folder}", "SharedLibrary": "Shared"}
        self._old_install()
        _write(os.path.join(self.photos, "main", "2024", "a.jpg"), 1)
        household_move.request()
        household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "done")
        self.assertEqual(sorted(os.listdir(self.photos)), [".mounted", "Shared", "main"])
        self.assertTrue(os.path.isfile(os.path.join(self.photos, "main", "loose.txt")))
        self.assertTrue(os.path.isfile(os.path.join(self.photos, "main", "2024", "a.jpg")))

    def test_a_target_that_already_has_files_is_refused(self):
        self._old_install()
        _write(os.path.join(self.photos, "main", "mine.jpg"), 1)
        household_move.request()
        with self.assertLogs(household_move.LOGGER, "ERROR"):
            household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "error")
        self.assertIn("photos/main already has files", household_move.last_error())
        self.assertIn("Set folder", household_move.last_error())
        self.assertTrue(os.path.exists(os.path.join(self.photos, "loose.txt")))
        self.assertFalse(os.path.exists(household_move.request_path()))
        self.assertFalse(os.path.exists(accounts.move_marker_path()))

    def test_a_file_where_the_folder_goes_is_refused(self):
        self._old_install()
        os.remove(os.path.join(self.photos, "loose.txt"))
        _write(os.path.join(self.photos, "main"), 1)
        # The file itself stays put as an account folder name; it is not in the way of anything but the move.
        household_move.request()
        with self.assertLogs(household_move.LOGGER, "ERROR"):
            household_move.run(self.config)
        self.assertIn("has a file named main", household_move.last_error())

    def test_a_name_in_both_places_is_refused_on_a_retry(self):
        self._old_install()
        household_move.request()
        with patch.object(os, "rename", side_effect=[None, OSError(28, "No space left on device")]):
            with self.assertLogs(household_move.LOGGER, "ERROR"):
                household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "error")
        # Something else put a same-named folder into the target meanwhile.
        _write(os.path.join(self.photos, "main", "Shared", "other.jpg"), 1)
        household_move.request()
        with self.assertLogs(household_move.LOGGER, "ERROR"):
            household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "error")
        self.assertIn("Shared is in both photos and main", household_move.last_error())

    def test_an_error_midway_stops_and_a_retry_resumes(self):
        self._old_install()
        household_move.request()
        real = os.rename
        calls = []

        def flaky(source, target):
            calls.append(source)
            if len(calls) == 2:
                raise OSError(28, "No space left on device")
            return real(source, target)

        with patch.object(os, "rename", side_effect=flaky), self.assertLogs(household_move.LOGGER, "ERROR"):
            household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "error")
        self.assertIn("No space left on device", household_move.last_error())
        self.assertFalse(os.path.exists(household_move.request_path()))
        self.assertFalse(os.path.exists(accounts.move_marker_path()))
        space = os.path.join(self.photos, "main")
        moved = os.listdir(space)
        self.assertEqual(len(moved), 1)
        # Nothing runs again until someone asks; a member sees why it waits.
        household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "error")
        # The retry resumes: what moved stays, the rest follows.
        household_move.request()
        self.assertEqual(household_move.state(self.config), "requested")
        self.assertEqual(self._progress()["folder"], "main")
        household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "done")
        self.assertEqual(sorted(os.listdir(space)), ["All Photos", "Shared", "loose.txt"])
        self.assertTrue(os.path.isfile(os.path.join(self.drive, "main", "Docs", "a", "b.txt")))
        self.assertIsNone(household_move.last_error())

    def test_an_error_on_the_drive_after_photos_moved(self):
        self._old_install()
        household_move.request()
        real = os.rename

        def flaky(source, target):
            if source.startswith(self.drive):
                raise OSError(16, "Resource busy")
            return real(source, target)

        with patch.object(os, "rename", side_effect=flaky), self.assertLogs(household_move.LOGGER, "ERROR"):
            household_move.run(self.config)
        self.assertIn("couldn't move Docs: Resource busy", household_move.last_error())

    def test_a_folder_that_cannot_be_made(self):
        self._old_install()
        household_move.request()
        real = os.makedirs

        def refuse(path, *args, **kwargs):
            if os.path.basename(path) == "main":
                raise OSError(13, "Permission denied")
            return real(path, *args, **kwargs)

        with patch.object(os, "makedirs", side_effect=refuse), self.assertLogs(household_move.LOGGER, "ERROR"):
            household_move.run(self.config)
        self.assertIn("couldn't move main: Permission denied", household_move.last_error())

    def test_a_move_waits_for_a_folder_that_isnt_mounted(self):
        self._old_install()
        self.config["drive"]["require_mount_marker"] = True
        os.remove(os.path.join(self.drive, ".mounted"))
        household_move.request()
        with self.assertLogs(household_move.LOGGER, "WARNING") as logs:
            household_move.run(self.config)
        self.assertIn("drive has no .mounted file", logs.output[0])
        self.assertTrue(os.path.exists(os.path.join(self.photos, "loose.txt")))
        self.assertTrue(os.path.exists(household_move.request_path()))
        _write(os.path.join(self.drive, ".mounted"), 0)
        household_move.run(self.config)
        self.assertEqual(household_move.state(self.config), "done")

    def test_a_stale_request_is_dropped(self):
        self._old_install()
        household_move.request()
        household_move.run(self.config)
        household_move.request()
        household_move.run(self.config)
        self.assertFalse(os.path.exists(household_move.request_path()))
        household_move.request()
        del self.config["accounts"]
        household_move.run(self.config)
        self.assertFalse(os.path.exists(household_move.request_path()))

    def test_junk_progress_is_ignored(self):
        for junk in ("not json", "[1]"):
            with open(household_move._progress_path(), "w", encoding="utf-8") as f:  # noqa: SLF001
                f.write(junk)
            self.assertIsNone(household_move.last_error())

    def test_no_progress_file_to_clear(self):
        household_move._remove(os.path.join(self.dir, "nothing"))  # noqa: SLF001
        household_move.request()
        self.assertTrue(os.path.exists(household_move.request_path()))


class TestMembersWait(_Move):
    def _status(self):
        with web_signals.as_account("alex"):
            return web_signals.get_member()

    def _run(self):
        member_sync.run_member(self.config, accounts.Account("alex", MEMBER))
        return self._status()

    def test_until_the_move_is_done(self):
        self._old_install()
        state = self._run()
        self.assertEqual(state["status"], "blocked")
        self.assertEqual(state["detail"], "Waiting for the main account's files to move into photos/main.")
        household_move.request()
        self.assertEqual(self._run()["detail"], "Waiting for the main account's files to move into photos/main.")
        self.assertFalse(os.path.exists(os.path.join(self.photos, "alex")))

    def test_with_the_reason_a_move_stopped(self):
        self._old_install()
        _write(os.path.join(self.photos, "main", "mine.jpg"), 1)
        household_move.request()
        with self.assertLogs(household_move.LOGGER, "ERROR"):
            household_move.run(self.config)
        detail = self._run()["detail"]
        self.assertIn("The move stopped: photos/main already has files in it.", detail)

    def test_a_renamed_folder_holds_back_only_the_main_account(self):
        self._old_install()
        household_move.request()
        household_move.run(self.config)
        self.config["app"]["credentials"]["folder"] = "Eric"
        # Not signed in yet, which is past the wait: members carry on.
        self.assertEqual(self._run()["detail"], "Waiting for the first sign-in.")

    def test_drive_only_names_the_drive_folder(self):
        self._old_install()
        del self.config["photos"]
        self.assertIn("move into drive/main", self._run()["detail"])

    def test_an_unavailable_folder_holds_them_back_with_the_reason(self):
        self.config["photos"]["require_mount_marker"] = True
        state = self._run()
        self.assertEqual(state["status"], "blocked")
        self.assertEqual(
            state["detail"],
            "Waiting for the main account's folders: photos doesn't exist yet, and its mount marker is required.",
        )
        self.assertFalse(os.path.exists(accounts.move_marker_path()))

    def test_after_the_move_they_go_ahead(self):
        self._old_install()
        household_move.request()
        household_move.run(self.config)
        # Not signed in yet, which is past the wait.
        self.assertEqual(self._run()["detail"], "Waiting for the first sign-in.")


class TestMainLoop(_Move):
    def _loop(self, config):
        # Stop at the sign-in: everything before it has run by then.
        with (
            patch.object(sync, "_load_configuration", return_value=config),
            patch.object(sync, "_authenticate_and_get_api", side_effect=KeyboardInterrupt),
            patch.object(sync.notify, "warn_unknown_webhook_events"),
            self.assertRaises(KeyboardInterrupt),
        ):
            sync.sync()

    def test_the_loop_moves_before_anything_else_and_survives_a_failure(self):
        self._old_install()
        household_move.request()
        self._loop(self.config)
        self.assertTrue(os.path.isfile(os.path.join(self.photos, "main", "loose.txt")))
        self.assertEqual(household_move.state(self.config), "done")
        with (
            patch.object(household_move, "run", side_effect=RuntimeError("boom")),
            self.assertLogs(sync.LOGGER, "ERROR") as logs,
        ):
            self._loop(self.config)
        self.assertIn("Household move failed: boom", "\n".join(logs.output))

    def test_without_accounts_the_loop_leaves_the_folders_alone(self):
        self._old_install()
        del self.config["accounts"]
        household_move.request()
        self._loop(self.config)
        self.assertTrue(os.path.isfile(os.path.join(self.photos, "loose.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.photos, "main")))
        self.assertFalse(os.path.exists(accounts.move_marker_path()))


class TestHeldMainAccount(_Move):
    """After the folder setting changes, the main account doesn't sync at the old root."""

    def _renamed(self):
        self._old_install()
        household_move.request()
        household_move.run(self.config)
        self.config["app"]["credentials"]["folder"] = "Eric"
        return accounts.primary_config(self.config)

    def test_both_passes_are_skipped_with_a_log_line(self):
        held = self._renamed()
        state = sync.SyncState()
        with (
            patch("src.sync.sync_photos.sync_photos") as photos,
            patch("src.sync.sync_drive.sync_drive") as drive,
            self.assertLogs(sync.LOGGER, "WARNING") as logs,
        ):
            self.assertIsNone(sync._perform_photos_sync(held, MagicMock(), state, 60))  # noqa: SLF001
            self.assertIsNone(sync._perform_drive_sync(held, MagicMock(), state, 60))  # noqa: SLF001
        photos.assert_not_called()
        drive.assert_not_called()
        self.assertIn(
            "Skipping photos: Rename photos/main to photos/Eric by hand, or set folder back to main.", logs.output[0],
        )
        self.assertIn("Skipping drive", logs.output[1])
        # The countdown is reset so the loop doesn't spin.
        self.assertEqual((state.photos_time_remaining, state.drive_time_remaining), (60, 60))

    def test_the_dashboard_says_what_to_do(self):
        from src import dashboard_view

        status = {"auth_state": "ready", "username": MAIN, "services": [], "household_move": {"hold": "Rename a to b"}}
        person = dashboard_view.people(status)[0]
        self.assertEqual((person["tone"], person["sentence"]), ("err", "Not backing up"))
        self.assertEqual(person["detail"], "Rename a to b.")
        self.assertEqual(person["action"]["href"], "/household/move")


class TestReservedIds(_Move):
    def test_page_words_cannot_be_ids(self):
        self.config["accounts"] = [{"id": "move"}, {"id": "add"}, {"id": "sam"}]
        with self.assertLogs(accounts.LOGGER, "WARNING") as logs:
            self.assertEqual([a.id for a in accounts.get_accounts(self.config)], ["sam"])
        self.assertIn("move is a name the pages use", logs.output[0])
        self.assertEqual(accounts.get_blocked(self.config), {})
