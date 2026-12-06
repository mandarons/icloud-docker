"""Tests for the move's pages: the review page, its button, and the rows that wait for it."""

import os
from unittest.mock import patch

import tests  # noqa: F401 - sets ENV_CONFIG_FILE_PATH via tests/__init__
from src import accounts, household_move, member_sync, web, web_signals
from tests.test_household_move import _config, _Move
from tests.test_photo_adopt import MAIN, MEMBER, _write
from tests.test_web import _csrf_post


class _Pages(_Move):
    def setUp(self):
        super().setUp()
        patcher = patch.object(web, "_load_current_config", side_effect=lambda: self.config)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = web.create_app(testing=True).test_client()

    def _get(self, path):
        return self.client.get(path).get_data(as_text=True)


class TestReviewPage(_Pages):
    def test_says_what_moves_in_plain_counts(self):
        self._old_install()
        page = self._get("/household/move")
        self.assertIn("Move the main account's files", page)
        self.assertIn("photos/main", page)
        self.assertIn("2 folders and 1 file at the top", page)
        self.assertIn("1 folder at the top", page)
        self.assertIn("will find the files at the new path", page)
        self.assertIn("renamed into place on the same disk", page)
        self.assertIn("Nothing is downloaded again and nothing is deleted", page)
        self.assertIn("Move now", page)
        self.assertNotIn("Try again", page)

    def test_a_large_install_is_counted_with_separators(self):
        self._old_install()
        for n in range(1200):
            _write(os.path.join(self.photos, f"f{n}.txt"), 0)
        self.assertIn("1,201 files at the top", self._get("/household/move"))

    def test_nothing_to_review_goes_back_to_accounts(self):
        # A fresh install has nothing to move, and so does a config without members.
        for service in ("photos", "drive"):
            _write(os.path.join(self.root, service, ".mounted"), 0)
        for config in (self.config, _config(self.root, accounts=[])):
            self.config = config
            response = self.client.get("/household/move")
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.headers["Location"].endswith("/auth"))

    def test_move_now_asks_the_main_loop_and_wakes_it(self):
        self._old_install()
        self.assertEqual(self.client.post("/household/move").status_code, 403)
        response = _csrf_post(self.client, "/household/move")
        self.assertTrue(response.headers["Location"].endswith("/household/move"))
        self.assertTrue(os.path.exists(household_move.request_path()))
        self.assertEqual(sorted(web_signals.pending_force_syncs()), ["drive", "photos"])
        page = self._get("/household/move")
        self.assertIn("Moving at the start of the next backup", page)
        self.assertNotIn("Move now", page)
        household_move.run(self.config)
        self.assertTrue(os.path.isfile(os.path.join(self.photos, "main", "loose.txt")))

    def test_move_now_does_nothing_once_it_is_done_or_not_needed(self):
        response = _csrf_post(self.client, "/household/move")
        self.assertEqual(response.status_code, 302)
        self.assertFalse(os.path.exists(household_move.request_path()))
        self.config = None
        self.assertEqual(_csrf_post(self.client, "/household/move").status_code, 302)

    def test_a_stopped_move_says_why_and_offers_another_try(self):
        self._old_install()
        _write(os.path.join(self.photos, "main", "mine.jpg"), 1)
        household_move.request()
        with self.assertLogs(household_move.LOGGER, "ERROR"):
            household_move.run(self.config)
        page = self._get("/household/move")
        self.assertIn("The move stopped", page)
        self.assertIn(
            "photos/main already has files in it. Set folder to a name that isn&#39;t used, or empty it.",
            page,
        )
        self.assertIn("Try again", page)
        # Trying again after the folder is clear.
        os.remove(os.path.join(self.photos, "main", "mine.jpg"))
        _csrf_post(self.client, "/household/move")
        self.assertIn("Moving at the start", self._get("/household/move"))

    def test_a_renamed_folder_setting_is_explained_without_a_button(self):
        self._old_install()
        household_move.request()
        household_move.run(self.config)
        self.config["app"]["credentials"]["folder"] = "Other"
        page = self._get("/household/move")
        self.assertIn("The folder setting changed", page)
        self.assertIn("Rename photos/main to photos/Other by hand, or set folder back to main.", page)
        self.assertNotIn("Move now", page)

    def test_unavailable_folders_say_so_and_offer_no_button(self):
        self.config["photos"]["require_mount_marker"] = True
        page = self._get("/household/move")
        self.assertIn("The folders can't be checked", page)
        self.assertIn("photos doesn&#39;t exist yet, and its mount marker is required.", page)
        self.assertNotIn("Move now", page)
        self.assertIn("photos doesn&#39;t exist yet, and its mount marker is required.", self._get("/auth"))

    def test_drive_only_names_the_drive_folder(self):
        self._old_install()
        del self.config["photos"]
        self.assertIn("drive/main", self._get("/household/move"))


class TestRowsThatWait(_Pages):
    def setUp(self):
        super().setUp()
        _write(os.path.join(accounts.cookie_directory("alex"), "s"), 1)
        self._old_install()

    def test_the_accounts_page_offers_the_move(self):
        page = self._get("/auth")
        self.assertIn('href="/household/move"', page)
        self.assertIn("Needed before anyone else can back up.", page)
        self.assertIn("Review the move", page)
        household_move.request()
        page = self._get("/auth")
        self.assertIn("Moves at the start of the next backup.", page)
        self.assertNotIn("Review the move", page)

    def test_the_accounts_page_says_when_it_stopped_or_changed(self):
        _write(os.path.join(self.photos, "main", "mine.jpg"), 1)
        household_move.request()
        with self.assertLogs(household_move.LOGGER, "ERROR"):
            household_move.run(self.config)
        page = self._get("/auth")
        self.assertIn("Stopped: photos/main already has files in it.", page)
        os.remove(os.path.join(self.photos, "main", "mine.jpg"))
        household_move.request()
        household_move.run(self.config)
        self.config["app"]["credentials"]["folder"] = "Other"
        page = self._get("/auth")
        self.assertIn("Rename photos/main to photos/Other by hand, or set folder back to main.", page)
        self.assertIn("Details", page)

    def test_a_member_row_on_the_dashboard_points_at_the_move(self):
        member_sync.run_member(self.config, accounts.Account("alex", MEMBER))
        page = self._get("/")
        self.assertIn("Waiting for the main account&#39;s files to move into photos/main.", page)
        self.assertIn('href="/household/move"', page)
        self.assertIn("Review the move", page)

    def test_a_members_page_offers_the_move(self):
        page = self._get("/household/alex")
        self.assertIn("The main account's files move into their own folder first.", page)
        self.assertIn('href="/household/move"', page)
        household_move.request()
        self.assertNotIn("Review the move", self._get("/household/alex"))

    def test_an_entry_held_back_says_what_to_change(self):
        self.config["accounts"].append({"id": "main"})
        with self.assertLogs(accounts.LOGGER, "WARNING"):
            page = self._get("/auth")
            dashboard = self._get("/")
        self.assertIn(
            "Its id is also the main account&#39;s. Change id on this entry, or set app.credentials.name.",
            page,
        )
        self.assertIn("Not syncing", page)
        self.assertIn("Change id on this entry", dashboard)
        self.assertNotIn('href="/household/main"', page)


class TestPrimaryPaths(_Pages):
    def test_the_main_accounts_card_shows_its_folder_and_the_marker_at_the_top(self):
        self._old_install()
        household_move.request()
        household_move.run(self.config)
        effective = accounts.primary_config(self.config)
        service = web._build_service(config=effective, service="photos", marker_filename=".mounted")  # noqa: SLF001
        self.assertEqual(service["destination"], os.path.join(self.root, "photos", "main"))
        self.assertEqual(service["marker_path"], os.path.join(self.root, "photos", ".mounted"))
        self.assertTrue(service["marker_present"])
        drive = web._build_service(config=effective, service="drive", marker_filename=".mounted")  # noqa: SLF001
        self.assertEqual(drive["destination"], os.path.join(self.root, "drive", "main"))

    def test_without_members_the_card_is_what_it_was(self):
        self._old_install()
        del self.config["accounts"]
        service = web._build_service(config=self.config, service="photos", marker_filename=".mounted")  # noqa: SLF001
        self.assertEqual(service["destination"], os.path.join(self.root, "photos"))
        self.assertEqual(service["marker_path"], os.path.join(self.root, "photos", ".mounted"))
        self.assertIsNone(web._move_view(self.config))  # noqa: SLF001

    def test_the_status_payload_carries_the_move_and_the_new_paths(self):
        self._old_install()
        status = web._build_status(self.config)  # noqa: SLF001
        self.assertEqual(status["household_move"]["state"], "needed")
        self.assertEqual(status["household_move"]["folder"], "main")
        self.assertEqual(status["services"][0]["destination"], os.path.join(self.root, "photos"))
        household_move.request()
        household_move.run(self.config)
        status = web._build_status(self.config)  # noqa: SLF001
        self.assertIsNone(status["household_move"])
        self.assertEqual(status["services"][0]["destination"], os.path.join(self.root, "photos", "main"))

    def test_the_shared_library_row_names_the_main_accounts_folder(self):
        self._old_install()
        household_move.request()
        household_move.run(self.config)
        self.config["photos"]["library_destinations"] = {"PrimarySync": "{folder}", "SharedLibrary": "{folder}/Shared"}
        page = self._get("/household/alex")
        self.assertIn("photos/main/Shared", page)


class TestAddingThePerson(_Move):
    def setUp(self):
        super().setUp()
        self.path = os.path.join(self.dir, "config.yaml")
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(
                f'app:\n  root: {self.root}\n  credentials:\n    username: "{MAIN}"\nphotos:\n  destination: photos\n',
            )
        patcher = patch.object(web, "_current_config_path", return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = web.create_app(testing=True).test_client()

    def test_the_first_person_added_leads_to_the_review_when_files_have_to_move(self):
        _write(os.path.join(self.photos, "All Photos", "a.jpg"), 1)
        response = _csrf_post(self.client, "/household/add", {"id": "alex"})
        self.assertTrue(response.headers["Location"].endswith("/household/move"))

    def test_a_fresh_install_goes_straight_to_the_person(self):
        response = _csrf_post(self.client, "/household/add", {"id": "alex"})
        self.assertTrue(response.headers["Location"].endswith("/household/alex"))
