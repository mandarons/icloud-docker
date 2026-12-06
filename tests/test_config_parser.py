"""Tests for config_parser.py file."""

__author__ = "Mandar Patil (mandarons@pm.me)"

import os
import shutil
import unittest

import pytest

import tests
from src import (
    DEFAULT_DRIVE_DESTINATION,
    DEFAULT_PHOTOS_DESTINATION,
    DEFAULT_REQUEST_TIMEOUT_SEC,
    DEFAULT_RETRY_LOGIN_INTERVAL_SEC,
    DEFAULT_ROOT_DESTINATION,
    DEFAULT_SYNC_INTERVAL_SEC,
    ENV_CONFIG_FILE_PATH_KEY,
    config_parser,
    get_logger,
    read_config,
)
from src.shared_albums import SharedAlbumsConfig

LOGGER = get_logger()


class TestConfigParser(unittest.TestCase):
    """Tests for config parser."""

    def tearDown(self):
        """Clean up."""
        if ENV_CONFIG_FILE_PATH_KEY in os.environ:
            os.environ.pop(ENV_CONFIG_FILE_PATH_KEY)

    def test_read_config_default_config_path(self):
        """Test for Default config path."""
        self.assertIsNotNone(read_config(config_path=tests.CONFIG_PATH))

    def test_read_config_env_config_path(self):
        """Test for ENV_CONFIG_FILE_PATH."""
        os.environ[ENV_CONFIG_FILE_PATH_KEY] = tests.ENV_CONFIG_PATH
        config = read_config(config_path=os.environ.get(ENV_CONFIG_FILE_PATH_KEY, tests.CONFIG_PATH))
        self.assertEqual(
            config["app"]["logger"]["filename"],
            "config_loaded_using_env_config_path.log",
        )

    def test_read_config_overridden_config_path(self):
        """Test for Overridden config path."""
        self.assertIsNotNone(read_config(config_path=tests.CONFIG_PATH))

    def test_read_config_invalid_config_path(self):
        """Test for Invalid config path."""
        self.assertIsNone(read_config(config_path="invalid/path"))

    def test_read_config_none_config_path(self):
        """Test for None config path."""
        self.assertIsNone(read_config(config_path=None))

    def test_get_drive_sync_interval(self):
        """Test for given sync interval."""
        config = read_config(config_path=tests.CONFIG_PATH)
        self.assertEqual(
            config["drive"]["sync_interval"],
            config_parser.get_drive_sync_interval(config=config),
        )

    def test_get_drive_sync_interval_default(self):
        """Test for default sync interval."""
        config = read_config(config_path=tests.CONFIG_PATH)
        del config["drive"]["sync_interval"]
        self.assertEqual(
            DEFAULT_SYNC_INTERVAL_SEC,
            config_parser.get_drive_sync_interval(config=config),
        )

    def test_get_drive_sync_interval_none_config(self):
        """None config."""
        self.assertEqual(
            DEFAULT_SYNC_INTERVAL_SEC,
            config_parser.get_drive_sync_interval(config=None),
        )

    def test_a_zero_sync_interval_falls_back_to_the_default(self):
        """0 would make the service due on every pass and sync with no sleep."""
        for getter, section in (
            (config_parser.get_drive_sync_interval, "drive"),
            (config_parser.get_photos_sync_interval, "photos"),
        ):
            with self.subTest(section=section):
                config = read_config(config_path=tests.CONFIG_PATH)
                config[section]["sync_interval"] = 0
                with self.assertLogs(level="WARNING") as logs:
                    self.assertEqual(DEFAULT_SYNC_INTERVAL_SEC, getter(config=config))
                self.assertTrue(any("Invalid value '0'" in line for line in logs.output))
                self.assertEqual(DEFAULT_SYNC_INTERVAL_SEC, getter(config=config, log_messages=False))

    def test_get_drive_sync_interval_silent(self):
        """Test that silent mode returns same value."""
        config = read_config(config_path=tests.CONFIG_PATH)
        self.assertEqual(
            config_parser.get_drive_sync_interval(config=config, log_messages=True),
            config_parser.get_drive_sync_interval(config=config, log_messages=False),
        )

    def test_get_drive_request_timeout(self):
        """Test for given request timeout."""
        config = read_config(config_path=tests.CONFIG_PATH)
        self.assertEqual(
            config["drive"]["request_timeout"],
            config_parser.get_drive_request_timeout(config=config),
        )

    def test_get_drive_request_timeout_default(self):
        """Test for default request timeout when not set in config."""
        config = read_config(config_path=tests.CONFIG_PATH)
        del config["drive"]["request_timeout"]
        self.assertEqual(
            DEFAULT_REQUEST_TIMEOUT_SEC,
            config_parser.get_drive_request_timeout(config=config),
        )

    def test_get_drive_request_timeout_none_config(self):
        """Test for default request timeout when config is None."""
        self.assertEqual(
            DEFAULT_REQUEST_TIMEOUT_SEC,
            config_parser.get_drive_request_timeout(config=None),
        )

    def test_get_drive_destination_path_explicit_default(self):
        """Test that no warning is shown when destination is explicitly set to default value."""
        # Config with explicit destination matching default
        config = {"drive": {"destination": DEFAULT_DRIVE_DESTINATION}}

        # Should return the value without logging warning
        with self.assertLogs(level="WARNING") as log_context:
            # Add a different warning to ensure assertLogs works
            LOGGER.warning("Test warning to make assertLogs work")
            result = config_parser.get_drive_destination_path(config=config)

        # Should return the configured value
        self.assertEqual(DEFAULT_DRIVE_DESTINATION, result)

        # Should only contain our test warning, not the destination warning
        warning_messages = [
            record.getMessage() for record in log_context.records if "destination is missing" in record.getMessage()
        ]
        self.assertEqual(len(warning_messages), 0)

    def test_get_photos_destination_path_explicit_default(self):
        """Test that no warning is shown when photos destination is explicitly set to default value."""
        # Config with explicit destination matching default
        config = {"photos": {"destination": DEFAULT_PHOTOS_DESTINATION}}

        # Should return the value without logging warning
        with self.assertLogs(level="WARNING") as log_context:
            # Add a different warning to ensure assertLogs works
            LOGGER.warning("Test warning to make assertLogs work")
            result = config_parser.get_photos_destination_path(config=config)

        # Should return the configured value
        self.assertEqual(DEFAULT_PHOTOS_DESTINATION, result)

        # Should only contain our test warning, not the destination warning
        warning_messages = [
            record.getMessage() for record in log_context.records if "destination is missing" in record.getMessage()
        ]
        self.assertEqual(len(warning_messages), 0)

    def test_get_retry_login_interval(self):
        """Given interval."""
        config = read_config(config_path=tests.CONFIG_PATH)
        self.assertEqual(
            config["app"]["credentials"]["retry_login_interval"],
            config_parser.get_retry_login_interval(config=config),
        )

    def test_get_retry_login_interval_default(self):
        """Default interval."""
        config = read_config(config_path=tests.CONFIG_PATH)
        del (config["app"]["credentials"]["retry_login_interval"],)
        self.assertEqual(
            DEFAULT_RETRY_LOGIN_INTERVAL_SEC,
            config_parser.get_retry_login_interval(config=config),
        )

    def test_get_retry_login_interval_none_config(self):
        """None config."""
        self.assertEqual(
            DEFAULT_RETRY_LOGIN_INTERVAL_SEC,
            config_parser.get_retry_login_interval(config=None),
        )

    def test_get_retry_login_interval_can_stay_quiet(self):
        """``_handle_sync_error`` reuses this interval to back off a sync
        that failed after sign-in; the getter's "Retrying login every N
        seconds." would describe something that is not happening."""
        from unittest.mock import patch

        config = read_config(config_path=tests.CONFIG_PATH)
        with patch.object(config_parser, "log_config_found_info") as logged:
            interval = config_parser.get_retry_login_interval(config=config, log_messages=False)
        self.assertEqual(config["app"]["credentials"]["retry_login_interval"], interval)
        logged.assert_not_called()

    def test_get_photos_sync_interval(self):
        """Given sync interval."""
        config = read_config(config_path=tests.CONFIG_PATH)
        self.assertEqual(
            config["photos"]["sync_interval"],
            config_parser.get_photos_sync_interval(config=config),
        )

    def test_get_photos_sync_interval_default(self):
        """Default sync interval."""
        config = read_config(config_path=tests.CONFIG_PATH)
        del config["photos"]["sync_interval"]
        self.assertEqual(
            DEFAULT_SYNC_INTERVAL_SEC,
            config_parser.get_photos_sync_interval(config=config),
        )

    def test_get_photos_sync_interval_none_config(self):
        """None config."""
        self.assertEqual(
            DEFAULT_SYNC_INTERVAL_SEC,
            config_parser.get_photos_sync_interval(config=None),
        )

    def test_prepare_drive_destination_given(self):
        """Test for given destination drive."""
        config = read_config(config_path=tests.CONFIG_PATH)
        # Given destination
        actual = config_parser.prepare_drive_destination(config=config)
        self.assertEqual(
            os.path.abspath(os.path.join(config["app"]["root"], config["drive"]["destination"])),
            actual,
        )
        self.assertTrue(os.path.exists(actual))
        self.assertTrue(os.path.isdir(actual))
        os.rmdir(actual)

    def test_prepare_drive_destination_default(self):
        """Test for default destination drive."""
        config = read_config(config_path=tests.CONFIG_PATH)
        # Default destination
        del config["drive"]["destination"]
        actual = config_parser.prepare_drive_destination(config=config)
        self.assertEqual(
            os.path.abspath(
                os.path.join(
                    DEFAULT_ROOT_DESTINATION,
                    DEFAULT_DRIVE_DESTINATION,
                ),
            ),
            actual,
        )
        self.assertTrue(os.path.exists(actual))
        self.assertTrue(os.path.isdir(actual))
        os.rmdir(actual)

    def test_prepare_drive_destination_none_config(self):
        """None config."""
        actual = config_parser.prepare_drive_destination(config=None)
        self.assertEqual(
            os.path.abspath(
                os.path.join(
                    DEFAULT_ROOT_DESTINATION,
                    DEFAULT_DRIVE_DESTINATION,
                ),
            ),
            actual,
        )
        self.assertTrue(os.path.exists(actual))
        self.assertTrue(os.path.isdir(actual))
        os.rmdir(actual)

    def test_get_username_given(self):
        """Test for given username."""
        config = read_config(config_path=tests.CONFIG_PATH)
        # Given username
        self.assertEqual(
            config["app"]["credentials"]["username"],
            config_parser.get_username(config=config),
        )

    def test_get_username_none_config(self):
        """None config."""
        self.assertIsNone(config_parser.get_username(config=None))

    def test_get_username_empty(self):
        """Empty username."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["credentials"]["username"] = ""
        self.assertIsNone(config_parser.get_username(config=config))

    def test_get_remove_obsolete(self):
        """Test for remove obsolete."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["drive"]["remove_obsolete"] = True
        self.assertTrue(config_parser.get_drive_remove_obsolete(config=config))
        del config["drive"]["remove_obsolete"]
        self.assertFalse(config_parser.get_drive_remove_obsolete(config=config))

    def test_get_remove_obsolete_none_config(self):
        """Test for None config."""
        self.assertFalse(config_parser.get_drive_remove_obsolete(config=None))

    def test_get_smtp_no_tls(self):
        """Test for no smtp tls."""
        config = {"app": {"smtp": {"no_tls": True}}}
        self.assertTrue(config_parser.get_smtp_no_tls(config=config))

    def test_get_smtp_tls(self):
        """Test for getting smtp tls."""
        config = {"app": {"smtp": {"no_tls": False}}}
        self.assertFalse(config_parser.get_smtp_no_tls(config=config))

    def test_get_smtp_empty(self):
        """Test for getting smtp empty."""
        config = {"app": {"smtp": {}}}
        self.assertFalse(config_parser.get_smtp_no_tls(config=config))

    def test_get_smtp_email(self):
        """Given email."""
        config = {"app": {"smtp": {"email": "user@test.com"}}}
        self.assertEqual(config["app"]["smtp"]["email"], config_parser.get_smtp_email(config=config))

    def test_get_smtp_username(self):
        """If present, get smtp username else None."""
        config = {"app": {"smtp": {"username": "smtp-username"}}}
        self.assertEqual(
            config["app"]["smtp"]["username"],
            config_parser.get_smtp_username(config=config),
        )

        del config["app"]["smtp"]["username"]
        self.assertIsNone(config_parser.get_smtp_username(config=config))

    def test_smtp_email_none_config(self):
        """None config."""
        self.assertIsNone(config_parser.get_smtp_email(config=None))

    def test_get_smtp_to_email(self):
        """Given email."""
        config = {"app": {"smtp": {"to": "receiver@test.com"}}}
        self.assertEqual(config["app"]["smtp"]["to"], config_parser.get_smtp_to_email(config=config))

    def test_get_smtp_to_email_default(self):
        """Given email."""
        config = {"app": {"smtp": {"email": "from@test.com"}}}
        self.assertEqual(
            config["app"]["smtp"]["email"],
            config_parser.get_smtp_to_email(config=config),
        )

    def test_smtp_to_email_none_config(self):
        """Test for to email None config."""
        self.assertIsNone(config_parser.get_smtp_to_email(config=None))

    def test_get_smtp_host(self):
        """Given host."""
        config = {"app": {"smtp": {"host": "smtp.test.com"}}}
        self.assertEqual(config["app"]["smtp"]["host"], config_parser.get_smtp_host(config=config))

    def test_smtp_host_none_config(self):
        """Test for None config."""
        self.assertIsNone(config_parser.get_smtp_host(config=None))

    def test_get_smtp_port(self):
        """Test for Given port."""
        config = {"app": {"smtp": {"port": 587}}}
        self.assertEqual(config["app"]["smtp"]["port"], config_parser.get_smtp_port(config=config))

    def test_smtp_port_none_config(self):
        """Test for None config."""
        self.assertIsNone(config_parser.get_smtp_port(config=None))

    def test_get_smtp_password(self):
        """Given password."""
        config = {"app": {"smtp": {"password": "password"}}}
        self.assertEqual(
            config["app"]["smtp"]["password"],
            config_parser.get_smtp_password(config=config),
        )

    def test_smtp_password_none_config(self):
        """None config."""
        self.assertIsNone(config_parser.get_smtp_password(config=None))

    def test_prepare_photos_destination(self):
        """Valid photos destination."""
        config = read_config(config_path=tests.CONFIG_PATH)
        # Given destination
        actual = config_parser.prepare_photos_destination(config=config)
        self.assertEqual(
            os.path.abspath(os.path.join(config["app"]["root"], config["photos"]["destination"])),
            actual,
        )
        self.assertTrue(os.path.exists(actual))
        self.assertTrue(os.path.isdir(actual))
        shutil.rmtree(actual)

    def test_prepare_photos_destination_default(self):
        """Default photos destination."""
        config = read_config(config_path=tests.CONFIG_PATH)
        # Default destination
        del config["photos"]["destination"]
        actual = config_parser.prepare_photos_destination(config=config)
        self.assertEqual(
            os.path.abspath(
                os.path.join(
                    DEFAULT_ROOT_DESTINATION,
                    DEFAULT_PHOTOS_DESTINATION,
                ),
            ),
            actual,
        )
        self.assertTrue(os.path.exists(actual))
        self.assertTrue(os.path.isdir(actual))
        shutil.rmtree(actual)

    def test_prepare_photos_destination_none_config(self):
        """None config."""
        actual = config_parser.prepare_photos_destination(config=None)
        self.assertEqual(
            os.path.abspath(
                os.path.join(
                    DEFAULT_ROOT_DESTINATION,
                    DEFAULT_PHOTOS_DESTINATION,
                ),
            ),
            actual,
        )
        self.assertTrue(os.path.exists(actual))
        self.assertTrue(os.path.isdir(actual))
        shutil.rmtree(actual)

    def test_get_photos_remove_obsolete(self):
        """Remove obsolete."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["photos"]["remove_obsolete"] = True
        self.assertTrue(config_parser.get_photos_remove_obsolete(config=config))

    def test_get_photos_remove_obsolete_missing(self):
        """Remove obsolete missing."""
        config = read_config(config_path=tests.CONFIG_PATH)
        del config["photos"]["remove_obsolete"]
        self.assertFalse(config_parser.get_photos_remove_obsolete(config=config))

    def test_get_photos_remove_obsolete_none_config(self):
        """None config."""
        self.assertFalse(config_parser.get_photos_remove_obsolete(config=None))

    def test_get_photos_filters(self):
        """Get photos valid filters."""
        config = read_config(config_path=tests.CONFIG_PATH)
        expected_albums = ["Screenshots", "Selfies"]
        expected_file_sizes = ["original", "medium", "thumb"]
        config["photos"]["filters"]["albums"] = expected_albums
        config["photos"]["filters"]["file_sizes"] = expected_file_sizes
        actual = config_parser.get_photos_filters(config=config)
        self.assertIsNotNone(actual)
        self.assertListEqual(actual["albums"], expected_albums)
        self.assertListEqual(actual["file_sizes"], expected_file_sizes)

    def test_get_photos_filters_no_filters(self):
        """No filters."""
        config = read_config(config_path=tests.CONFIG_PATH)
        del config["photos"]["filters"]
        actual = config_parser.get_photos_filters(config=config)
        self.assertIsNone(actual["albums"])
        self.assertEqual(actual["file_sizes"][0], "original")

    def test_get_photos_filters_invalid_file_size(self):
        """Invalid file size."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["photos"] = {"filters": {"file_sizes": ["invalid"]}}
        actual = config_parser.get_photos_filters(config=config)
        self.assertEqual(actual["file_sizes"][0], "original")

    def test_get_photos_filters_no_file_sizes(self):
        """No file sizes."""
        config = read_config(config_path=tests.CONFIG_PATH)
        del config["photos"]["filters"]["file_sizes"]
        actual = config_parser.get_photos_filters(config=config)
        self.assertEqual(actual["file_sizes"][0], "original")

    def test_get_region_default(self):
        """Default region."""
        config = read_config(config_path=tests.CONFIG_PATH)
        del config["app"]["region"]
        actual = config_parser.get_region(config=config)
        self.assertEqual(actual, "global")

    def test_get_region_default_if_invalid(self):
        """Default region if invalid region."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["region"] = "invalid"
        actual = config_parser.get_region(config=config)
        self.assertEqual(actual, "global")

    def test_get_region_valid(self):
        """Valid region."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["region"] = "china"
        actual = config_parser.get_region(config=config)
        self.assertEqual(actual, "china")

    def test_get_all_albums_empty(self):
        """Empty all_albums."""
        config = read_config(config_path=tests.CONFIG_PATH)
        self.assertFalse(config_parser.get_photos_all_albums(config=config))

    def test_get_all_albums_true(self):
        """True all_albums."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["photos"]["all_albums"] = True
        self.assertTrue(config_parser.get_photos_all_albums(config=config))

    def test_get_all_albums_false(self):
        """False all_albums."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["photos"]["all_albums"] = False
        self.assertFalse(config_parser.get_photos_all_albums(config=config))

    def test_get_photos_folder_format_empty(self):
        """Empty folder_format."""
        config = read_config(config_path=tests.CONFIG_PATH)
        self.assertIsNone(config_parser.get_photos_folder_format(config=config))

    def test_get_photos_folder_format_valid(self):
        """folder_format is set."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["photos"]["folder_format"] = "%Y/%m"
        self.assertEqual(config_parser.get_photos_folder_format(config=config), "%Y/%m")

    def test_get_photos_folder_format_in_albums_default_true(self):
        """Album folders honour folder_format unless opted out."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["photos"].pop("folder_format_in_albums", None)
        self.assertTrue(config_parser.get_photos_folder_format_in_albums(config=config))

    def test_get_photos_folder_format_in_albums_false(self):
        """The scope switch can be turned off."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["photos"]["folder_format_in_albums"] = False
        self.assertFalse(config_parser.get_photos_folder_format_in_albums(config=config))

    def test_get_photos_folder_format_in_albums_true(self):
        """An explicit true is still true."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["photos"]["folder_format_in_albums"] = True
        self.assertTrue(config_parser.get_photos_folder_format_in_albums(config=config))

    def test_get_photos_filters_libraries_empty(self):
        """Photos > library is missing in config."""
        config = read_config(config_path=tests.CONFIG_PATH)
        del config["photos"]["filters"]["libraries"]
        self.assertEqual(config_parser.get_photos_filters(config=config)["libraries"], None)

    def test_get_photos_filters_libraries_specified(self):
        """Photos > library is specified as shared."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["photos"]["filters"]["libraries"] = [
            "PrimarySync",
            "SharedSync-9DD9B767-9F30-4D6F-B658-F17DBA16D107",
        ]
        self.assertListEqual(
            config_parser.get_photos_filters(config=config)["libraries"],
            config["photos"]["filters"]["libraries"],
        )

    def test_get_telegram_bot_token(self):
        """Test for telegram bot token."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["telegram"] = {"bot_token": "bot_token"}
        self.assertEqual(
            config["app"]["telegram"]["bot_token"],
            config_parser.get_telegram_bot_token(config=config),
        )

    def test_get_telegram_bot_token_none_config(self):
        """None config."""
        self.assertIsNone(config_parser.get_telegram_bot_token(config=None))

    def test_get_telegram_chat_id(self):
        """Test for telegram chat id."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["telegram"] = {"chat_id": "chat_id"}
        self.assertEqual(
            config["app"]["telegram"]["chat_id"],
            config_parser.get_telegram_chat_id(config=config),
        )

    def test_get_telegram_chat_id_none_config(self):
        """None config."""
        self.assertIsNone(config_parser.get_telegram_chat_id(config=None))

    # write a test for discord webhook url
    def test_get_discord_webhook_url(self):
        """Test for discord webhook url."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["discord"] = {"webhook_url": "webhook_url"}
        self.assertEqual(
            config["app"]["discord"]["webhook_url"],
            config_parser.get_discord_webhook_url(config=config),
        )

    def test_get_discord_webhook_url_none_config(self):
        """None config."""
        self.assertIsNone(config_parser.get_discord_webhook_url(config=None))

    # write a test for discord username
    def test_get_discord_username(self):
        """Test for discord username."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["discord"] = {"username": "username"}
        self.assertEqual(
            config["app"]["discord"]["username"],
            config_parser.get_discord_username(config=config),
        )

    def test_get_discord_username_none_config(self):
        """None config."""
        self.assertIsNone(config_parser.get_discord_username(config=None))

    def test_get_pushover_user_key(self):
        """Test for getting Pushover user key."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["pushover"] = {"user_key": "pushover_user_key"}
        self.assertEqual(
            config["app"]["pushover"]["user_key"],
            config_parser.get_pushover_user_key(config=config),
        )

    def test_get_pushover_user_key_none_config(self):
        """None config for Pushover user key."""
        self.assertIsNone(config_parser.get_pushover_user_key(config=None))

    def test_get_pushover_api_token(self):
        """Test for getting Pushover API token."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["pushover"] = {"api_token": "pushover_api_token"}
        self.assertEqual(
            config["app"]["pushover"]["api_token"],
            config_parser.get_pushover_api_token(config=config),
        )

    def test_get_pushover_api_token_none_config(self):
        """None config for Pushover API token."""
        self.assertIsNone(config_parser.get_pushover_api_token(config=None))

    def test_get_pushover_notification_priority(self):
        """Test for getting Pushover notification priority."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["pushover"] = {"priority": 1}
        self.assertEqual(
            config["app"]["pushover"]["priority"],
            config_parser.get_pushover_notification_priority(config=config),
        )

    def test_get_pushover_notification_priority_none_config(self):
        """None config for Pushover notification priority."""
        self.assertIsNone(config_parser.get_pushover_notification_priority(config=None))

    def test_get_app_max_threads_default(self):
        """Test for getting app max threads with default value."""
        config = read_config(config_path=tests.CONFIG_PATH)
        max_threads = config_parser.get_app_max_threads(config=config)
        self.assertIsInstance(max_threads, int)
        self.assertGreater(max_threads, 0)
        self.assertLessEqual(max_threads, 8)

    def test_get_app_max_threads_auto(self):
        """Test for getting app max threads with 'auto' value."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["max_threads"] = "auto"
        max_threads = config_parser.get_app_max_threads(config=config)
        self.assertIsInstance(max_threads, int)
        self.assertGreater(max_threads, 0)
        self.assertLessEqual(max_threads, 8)

    def test_get_app_max_threads_custom(self):
        """Test for getting app max threads with custom value."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["max_threads"] = 4
        max_threads = config_parser.get_app_max_threads(config=config)
        self.assertEqual(max_threads, 4)

    def test_get_app_max_threads_invalid(self):
        """Test for getting app max threads with invalid value."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["max_threads"] = -1  # Invalid value
        max_threads = config_parser.get_app_max_threads(config=config)
        self.assertGreater(max_threads, 0)  # Should use default

    def test_get_app_max_threads_capped(self):
        """Test for getting app max threads with value capped at 16."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["max_threads"] = 20  # Should be capped at 16
        max_threads = config_parser.get_app_max_threads(config=config)
        self.assertEqual(max_threads, 16)

    def test_get_sync_summary_enabled_default(self):
        """Test for getting sync summary enabled with default value."""
        config = read_config(config_path=tests.CONFIG_PATH)
        self.assertFalse(config_parser.get_sync_summary_enabled(config=config))

    def test_get_sync_summary_enabled_true(self):
        """Test for getting sync summary enabled when set to True."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["notifications"] = {"sync_summary": {"enabled": True}}
        self.assertTrue(config_parser.get_sync_summary_enabled(config=config))

    def test_get_sync_summary_enabled_false(self):
        """Test for getting sync summary enabled when set to False."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["notifications"] = {"sync_summary": {"enabled": False}}
        self.assertFalse(config_parser.get_sync_summary_enabled(config=config))

    def test_get_sync_summary_on_success_default(self):
        """Test for getting sync summary on_success with default value."""
        config = read_config(config_path=tests.CONFIG_PATH)
        self.assertTrue(config_parser.get_sync_summary_on_success(config=config))

    def test_get_sync_summary_on_success_true(self):
        """Test for getting sync summary on_success when set to True."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["notifications"] = {"sync_summary": {"on_success": True}}
        self.assertTrue(config_parser.get_sync_summary_on_success(config=config))

    def test_get_sync_summary_on_success_false(self):
        """Test for getting sync summary on_success when set to False."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["notifications"] = {"sync_summary": {"on_success": False}}
        self.assertFalse(config_parser.get_sync_summary_on_success(config=config))

    def test_get_sync_summary_on_error_default(self):
        """Test for getting sync summary on_error with default value."""
        config = read_config(config_path=tests.CONFIG_PATH)
        self.assertTrue(config_parser.get_sync_summary_on_error(config=config))

    def test_get_sync_summary_on_error_true(self):
        """Test for getting sync summary on_error when set to True."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["notifications"] = {"sync_summary": {"on_error": True}}
        self.assertTrue(config_parser.get_sync_summary_on_error(config=config))

    def test_get_sync_summary_on_error_false(self):
        """Test for getting sync summary on_error when set to False."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["notifications"] = {"sync_summary": {"on_error": False}}
        self.assertFalse(config_parser.get_sync_summary_on_error(config=config))

    def test_get_sync_summary_min_downloads_default(self):
        """Test for getting sync summary min_downloads with default value."""
        config = read_config(config_path=tests.CONFIG_PATH)
        self.assertEqual(config_parser.get_sync_summary_min_downloads(config=config), 1)

    def test_get_sync_summary_min_downloads_custom(self):
        """Test for getting sync summary min_downloads with custom value."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["notifications"] = {"sync_summary": {"min_downloads": 5}}
        self.assertEqual(config_parser.get_sync_summary_min_downloads(config=config), 5)

    def test_get_sync_summary_min_downloads_zero(self):
        """Test for getting sync summary min_downloads when set to 0."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["notifications"] = {"sync_summary": {"min_downloads": 0}}
        self.assertEqual(config_parser.get_sync_summary_min_downloads(config=config), 0)

    def test_get_sync_summary_min_downloads_none(self):
        """Test for getting sync summary min_downloads when set to None."""
        config = read_config(config_path=tests.CONFIG_PATH)
        config["app"]["notifications"] = {"sync_summary": {"min_downloads": None}}
        self.assertEqual(config_parser.get_sync_summary_min_downloads(config=config), 1)

    def test_get_sync_summary_min_downloads_missing_path(self):
        """Test for getting sync summary min_downloads when path doesn't exist."""
        config = read_config(config_path=tests.CONFIG_PATH)
        # Remove notifications section entirely to test missing path
        if "notifications" in config.get("app", {}):
            del config["app"]["notifications"]
        self.assertEqual(config_parser.get_sync_summary_min_downloads(config=config), 1)

    def test_warning_cache_drive_remove_obsolete(self):
        """Test that warning cache prevents repeated warnings for drive remove_obsolete."""
        with self.assertLogs(level="WARNING") as log_context:
            config = read_config(config_path=tests.CONFIG_PATH)
            if "remove_obsolete" in config.get("drive", {}):
                del config["drive"]["remove_obsolete"]

            # Clear warning cache for clean test
            config_parser.clear_config_warning_cache()

            # First call should log warning
            result1 = config_parser.get_drive_remove_obsolete(config=config)
            # Second call should not log warning (cached)
            result2 = config_parser.get_drive_remove_obsolete(config=config)

            self.assertFalse(result1)
            self.assertFalse(result2)

            # Should only have one warning message despite two function calls
            self.assertEqual(len(log_context.records), 1)
            self.assertIn("remove_obsolete is not found", log_context.records[0].message)

    def test_warning_cache_photos_remove_obsolete(self):
        """Test that warning cache prevents repeated warnings for photos remove_obsolete."""
        with self.assertLogs(level="WARNING") as log_context:
            config = read_config(config_path=tests.CONFIG_PATH)
            if "remove_obsolete" in config.get("photos", {}):
                del config["photos"]["remove_obsolete"]

            # Clear warning cache for clean test
            config_parser.clear_config_warning_cache()

            # First call should log warning
            result1 = config_parser.get_photos_remove_obsolete(config=config)
            # Second call should not log warning (cached)
            result2 = config_parser.get_photos_remove_obsolete(config=config)

            self.assertFalse(result1)
            self.assertFalse(result2)

            # Should only have one warning message despite two function calls
            self.assertEqual(len(log_context.records), 1)
            self.assertIn("remove_obsolete is not found", log_context.records[0].message)

    def test_get_usage_tracking_enabled_default(self):
        """Test get_usage_tracking_enabled with default config (no usage_tracking section)."""
        config = read_config(tests.CONFIG_PATH)
        if config:
            result = config_parser.get_usage_tracking_enabled(config)
            self.assertTrue(result)  # Default should be enabled

    def test_get_usage_tracking_enabled_boolean_true(self):
        """Test get_usage_tracking_enabled with boolean True."""
        config = {"app": {"usage_tracking": {"enabled": True}}}
        result = config_parser.get_usage_tracking_enabled(config)
        self.assertTrue(result)

    def test_get_usage_tracking_enabled_boolean_false(self):
        """Test get_usage_tracking_enabled with boolean False."""
        config = {"app": {"usage_tracking": {"enabled": False}}}
        result = config_parser.get_usage_tracking_enabled(config)
        self.assertFalse(result)

    def test_get_usage_tracking_enabled_string_values(self):
        """Test get_usage_tracking_enabled with various string values."""
        # Test false-like strings
        false_strings = ["false", "no", "0", "disabled", "off", "False", "NO", "DISABLED"]
        for false_str in false_strings:
            config = {"app": {"usage_tracking": {"enabled": false_str}}}
            result = config_parser.get_usage_tracking_enabled(config)
            self.assertFalse(result, f"String '{false_str}' should be interpreted as False")

        # Test true-like strings
        true_strings = ["true", "yes", "1", "enabled", "on", "True", "YES", "anything_else"]
        for true_str in true_strings:
            config = {"app": {"usage_tracking": {"enabled": true_str}}}
            result = config_parser.get_usage_tracking_enabled(config)
            self.assertTrue(result, f"String '{true_str}' should be interpreted as True")

    def test_get_usage_tracking_enabled_other_types(self):
        """Test get_usage_tracking_enabled with other data types."""
        # Test integer
        config = {"app": {"usage_tracking": {"enabled": 0}}}
        result = config_parser.get_usage_tracking_enabled(config)
        self.assertTrue(result)  # Any non-string/non-bool type defaults to True

        # Test list
        config = {"app": {"usage_tracking": {"enabled": []}}}
        result = config_parser.get_usage_tracking_enabled(config)
        self.assertTrue(result)

        # Test None
        config = {"app": {"usage_tracking": {"enabled": None}}}
        result = config_parser.get_usage_tracking_enabled(config)
        self.assertTrue(result)


class TestObsoleteDeleteLimitConfig(unittest.TestCase):
    """Cleanup is the only destructive step in a sync; the limit is what
    stops a tracking bug from being acted on at full speed."""

    def test_default_when_unset(self):
        from src import DEFAULT_OBSOLETE_DELETE_LIMIT_PERCENT

        self.assertEqual(
            config_parser.get_photos_obsolete_delete_limit_percent(config={}),
            DEFAULT_OBSOLETE_DELETE_LIMIT_PERCENT,
        )

    def test_configured_value_is_used(self):
        cfg = {"photos": {"obsolete_delete_limit_percent": 60}}
        self.assertEqual(
            config_parser.get_photos_obsolete_delete_limit_percent(config=cfg),
            60,
        )


class TestPhotosRequestTimeout(unittest.TestCase):
    """Photo downloads had no timeout at all, so a stalled connection to
    Apple's CDN blocked its worker thread for the life of the process. The
    container stays alive and 'healthy' while the sync never finishes."""

    def test_default_matches_the_drive_option(self):
        from src import DEFAULT_REQUEST_TIMEOUT_SEC

        self.assertEqual(
            config_parser.get_photos_request_timeout(config={}),
            DEFAULT_REQUEST_TIMEOUT_SEC,
        )

    def test_configured_value_is_used(self):
        cfg = {"photos": {"request_timeout": 120}}
        self.assertEqual(config_parser.get_photos_request_timeout(config=cfg), 120)


class TestWebhookUrls(unittest.TestCase):
    """Three independent, optional URLs. Every one is consulted on every sync
    cycle, so the absent case has to be both cheap and quiet."""

    def test_unset_is_none(self):
        self.assertIsNone(config_parser.get_webhook_url(config={}, event="start"))

    def test_configured_value_is_used(self):
        cfg = {"app": {"webhooks": {"success": "https://hc-ping.com/uuid"}}}
        self.assertEqual(
            config_parser.get_webhook_url(config=cfg, event="success"),
            "https://hc-ping.com/uuid",
        )

    def test_events_are_independent(self):
        cfg = {"app": {"webhooks": {"failure": "https://hc-ping.com/uuid/fail"}}}
        self.assertIsNone(config_parser.get_webhook_url(config=cfg, event="success"))
        self.assertEqual(
            config_parser.get_webhook_url(config=cfg, event="failure"),
            "https://hc-ping.com/uuid/fail",
        )

    def test_surrounding_whitespace_is_trimmed(self):
        cfg = {"app": {"webhooks": {"start": "  https://hc-ping.com/uuid/start  "}}}
        self.assertEqual(
            config_parser.get_webhook_url(config=cfg, event="start"),
            "https://hc-ping.com/uuid/start",
        )

    def test_a_blank_value_is_not_a_url(self):
        cfg = {"app": {"webhooks": {"start": "   "}}}
        self.assertIsNone(config_parser.get_webhook_url(config=cfg, event="start"))


class TestWebhookEventConfig(unittest.TestCase):
    """The POST endpoint and its two optional modifiers. A typo in either
    modifier must not silently mute the endpoint."""

    def test_post_url_unset_is_none(self):
        self.assertIsNone(config_parser.get_webhook_post_url(config={}))

    def test_post_url_is_read_from_app_webhooks_url(self):
        cfg = {"app": {"webhooks": {"url": "https://receiver.test/hook"}}}
        self.assertEqual(config_parser.get_webhook_post_url(config=cfg), "https://receiver.test/hook")

    def test_an_absent_events_filter_is_none_not_empty(self):
        """None means "every event"; an empty list means "no event". The
        difference is the whole behaviour of an unconfigured install."""
        self.assertIsNone(config_parser.get_webhook_events(config={}))

    def test_a_configured_events_filter_is_returned_trimmed(self):
        cfg = {"app": {"webhooks": {"events": [" sync_failed ", "trust_expiring"]}}}
        self.assertEqual(
            config_parser.get_webhook_events(config=cfg),
            ["sync_failed", "trust_expiring"],
        )

    def test_an_empty_events_filter_stays_empty(self):
        cfg = {"app": {"webhooks": {"events": []}}}
        self.assertEqual(config_parser.get_webhook_events(config=cfg), [])

    def test_a_non_list_events_filter_is_treated_as_absent(self):
        cfg = {"app": {"webhooks": {"events": "sync_failed"}}}
        self.assertIsNone(config_parser.get_webhook_events(config=cfg))

    def test_headers_default_to_empty(self):
        self.assertEqual(config_parser.get_webhook_headers(config={}), {})

    def test_headers_are_stringified(self):
        cfg = {"app": {"webhooks": {"headers": {"X-Token": 12345}}}}
        self.assertEqual(config_parser.get_webhook_headers(config=cfg), {"X-Token": "12345"})

    def test_a_non_mapping_headers_value_is_ignored(self):
        cfg = {"app": {"webhooks": {"headers": ["X-Token: abc"]}}}
        self.assertEqual(config_parser.get_webhook_headers(config=cfg), {})


class TestWebhookHeaderEdgeCases(unittest.TestCase):
    """`Authorization:` with nothing after it is a plausible typo, and
    sending the literal string "None" as a bearer token is worse than
    sending no header at all."""

    def test_a_valueless_header_is_dropped(self):
        cfg = {"app": {"webhooks": {"headers": {"Authorization": None, "X-Token": "abc"}}}}
        self.assertEqual(config_parser.get_webhook_headers(config=cfg), {"X-Token": "abc"})


def _shared_albums_config(value):
    return {"photos": {"shared_albums": value}}


class TestGetPhotosSharedAlbums:
    """The ``photos.shared_albums`` setting."""

    def test_true_gives_empty_exclude(self):
        assert config_parser.get_photos_shared_albums(_shared_albums_config(True)) == SharedAlbumsConfig(exclude=frozenset())

    def test_false_gives_none(self):
        assert config_parser.get_photos_shared_albums(_shared_albums_config(False)) is None

    def test_missing_key_gives_none(self):
        assert config_parser.get_photos_shared_albums({"photos": {}}) is None
        assert config_parser.get_photos_shared_albums({}) is None

    def test_exclude_list(self):
        result = config_parser.get_photos_shared_albums(_shared_albums_config({"exclude": ["Beach Week", "Alex's Party"]}))
        assert result.exclude == frozenset({"Beach Week", "Alex's Party"})

    def test_exclude_names_are_nfc_normalized(self):
        result = config_parser.get_photos_shared_albums(_shared_albums_config({"exclude": ["Café"]}))
        assert result.exclude == frozenset({"Café"})

    def test_mapping_without_exclude_is_on(self):
        assert config_parser.get_photos_shared_albums(_shared_albums_config({})) == SharedAlbumsConfig()

    @pytest.mark.parametrize("bad", ["yes", 3, ["Beach Week"], {"exclude": "Beach Week"}, {"exclude": [1]}])
    def test_bad_type_warns_and_gives_none(self, bad, caplog):
        assert config_parser.get_photos_shared_albums(_shared_albums_config(bad)) is None
        assert "Invalid value" in caplog.text
