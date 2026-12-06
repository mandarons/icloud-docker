"""Tests for the one-time move of the main account's files into its own folder."""

import json
import os
from unittest.mock import patch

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
        self.assertEqual(household_move.state(self.config), "done")
        self.assertEqual(self._marker()["folder"], "main")
        self.assertTrue(self._marker()["moved"])
        self.assertEqual(household_move.state(self.config), "done")

    def _never_marked(self, expected):
        self.assertEqual(household_move.state(self.config), "unavailable")
        self.assertIn(expected, household_move.unavailable(self.config))
        self.assertFalse(os.path.exists(accounts.move_marker_path()))

    def test_a_missing_folder_is_never_taken_for_an_empty_one(self):
        self._never_marked("photos doesn't exist or can't be read")

    def test_an_unreadable_folder_is_never_taken_for_an_empty_one(self):
        _write(os.path.join(self.photos, ".mounted"), 0)
        _write(os.path.join(self.drive, ".mounted"), 0)
        real = os.scandir

        def deny(path):
            if os.fspath(path) == self.drive:
                raise PermissionError(13, "Permission denied")
            return real(path)

        with patch.object(os, "scandir", side_effect=deny):
            self._never_marked("drive doesn't exist or can't be read")
        self.assertEqual(household_move.state(self.config), "done")

    def test_a_folder_without_its_mount_marker_is_never_taken_for_an_empty_one(self):
        os.makedirs(self.photos)
        os.makedirs(self.drive)
        self._never_marked("photos has no .mounted file")
        _write(os.path.join(self.photos, ".mounted"), 0)
        self._never_marked("drive has no .mounted file")
        _write(os.path.join(self.drive, ".mounted"), 0)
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
        # The main account keeps syncing where it was until the setting is put right.
        self.assertIs(accounts.primary_config(self.config), self.config)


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

    def test_a_renamed_folder_says_what_to_do(self):
        self._old_install()
        household_move.request()
        household_move.run(self.config)
        self.config["app"]["credentials"]["folder"] = "Eric"
        detail = self._run()["detail"]
        self.assertIn("Put it back, or rename the folder in photos by hand", detail)

    def test_drive_only_names_the_drive_folder(self):
        self._old_install()
        del self.config["photos"]
        self.assertIn("move into drive/main", self._run()["detail"])

    def test_an_unavailable_folder_holds_them_back_with_the_reason(self):
        state = self._run()
        self.assertEqual(state["status"], "blocked")
        self.assertEqual(
            state["detail"],
            "Waiting for the main account's folders: photos doesn't exist or can't be read.",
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
