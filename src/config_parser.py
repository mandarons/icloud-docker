"""Config file parser.

This module provides high-level configuration retrieval functions.
Low-level utilities are in config_utils.py, logging in config_logging.py,
and filesystem operations in filesystem_utils.py per SRP.
"""

__author__ = "Mandar Patil (mandarons@pm.me)"

import multiprocessing
import unicodedata
import zoneinfo
from typing import Any

from icloudpy.services.photos import PhotoAsset

from src import (
    DEFAULT_DRIVE_DESTINATION,
    DEFAULT_ENUMERATION_CHUNK_SIZE,
    DEFAULT_OBSOLETE_DELETE_LIMIT_PERCENT,
    DEFAULT_PHOTOS_DESTINATION,
    DEFAULT_REQUEST_TIMEOUT_SEC,
    DEFAULT_RETRY_LOGIN_INTERVAL_SEC,
    DEFAULT_ROOT_DESTINATION,
    DEFAULT_SYNC_INTERVAL_SEC,
    configure_icloudpy_logging,
    get_logger,
)
from src.config_logging import (
    log_config_debug,
    log_config_error,
    log_config_found_info,
    log_config_not_found_warning,
    log_invalid_config_value,
)
from src.config_utils import (
    config_path_to_string,
    get_config_value,
    get_config_value_or_default,
    get_config_value_or_none,
    traverse_config_path,
)
from src.filesystem_utils import ensure_directory_exists, join_and_ensure_path
from src.shared_albums import SharedAlbumsConfig

# Configure icloudpy logging immediately after import
configure_icloudpy_logging()

LOGGER = get_logger()

# Cache for config values to prevent repeated warnings
_config_warning_cache = set()


def _log_config_warning_once(config_path: list, message: str) -> None:
    """Log a configuration warning only once for the given config path.

    Args:
        config_path: Configuration path as list
        message: Warning message to log
    """
    config_path_key = config_path_to_string(config_path)
    if config_path_key not in _config_warning_cache:
        _config_warning_cache.add(config_path_key)
        log_config_not_found_warning(config_path, message)


def clear_config_warning_cache() -> None:
    """Clear the configuration warning cache.

    This function is primarily intended for testing purposes to ensure
    clean test isolation.
    """
    _config_warning_cache.clear()


# =============================================================================
# String Processing Functions
# =============================================================================


def validate_and_strip_username(username: str, config_path: list[str]) -> str | None:
    """Validate and strip username string.

    Args:
        username: Raw username string from config
        config_path: Config path for error logging

    Returns:
        Stripped username if valid, None if empty
    """
    username = username.strip()
    if len(username) == 0:
        log_config_error(config_path, "username is empty")
        return None
    return username


# =============================================================================
# Credential Configuration Functions
# =============================================================================


def get_username(config: dict) -> str | None:
    """Get username from config.

    Args:
        config: Configuration dictionary

    Returns:
        Username string if found and valid, None otherwise
    """
    config_path = ["app", "credentials", "username"]
    if not traverse_config_path(config=config, config_path=config_path):
        log_config_error(config_path, "username is missing. Please set the username.")
        return None

    username = get_config_value(config=config, config_path=config_path)
    return validate_and_strip_username(username, config_path)


def get_retry_login_interval(config: dict, log_messages: bool = True) -> int:
    """Return retry login interval from config.

    Args:
        config: Configuration dictionary
        log_messages: Whether to log informational messages (default: True).
            Callers that reuse this interval for something other than a
            login retry pass False, so the log does not claim a login is
            being retried when it is not.

    Returns:
        Retry login interval in seconds
    """
    config_path = ["app", "credentials", "retry_login_interval"]

    if not traverse_config_path(config=config, config_path=config_path):
        retry_login_interval = DEFAULT_RETRY_LOGIN_INTERVAL_SEC
        if log_messages:
            log_config_not_found_warning(
                config_path,
                f"not found. Using default {retry_login_interval} seconds ...",
            )
    else:
        retry_login_interval = get_config_value(config=config, config_path=config_path)
        if log_messages:
            log_config_found_info(f"Retrying login every {retry_login_interval} seconds.")

    return retry_login_interval


def get_region(config: dict) -> str:
    """Return region from config.

    Args:
        config: Configuration dictionary

    Returns:
        Region string ('global' or 'china')
    """
    config_path = ["app", "region"]
    region = get_config_value_or_default(
        config=config, config_path=config_path, default="global",
    )

    if region == "global" and not traverse_config_path(
        config=config, config_path=config_path,
    ):
        log_config_not_found_warning(
            config_path, "not found. Using default value - global ...",
        )
    elif region not in ["global", "china"]:
        log_config_error(
            config_path,
            "is invalid. Valid values are - global or china. Using default value - global ...",
        )
        region = "global"

    return region


# =============================================================================
# Sync Interval Configuration Functions
# =============================================================================


def get_sync_interval(
    config: dict, config_path: list[str], service_name: str, log_messages: bool = True,
) -> int:
    """Get sync interval for a service (drive or photos).

    Extracted common logic for retrieving sync intervals.

    Args:
        config: Configuration dictionary
        config_path: Path to sync_interval config
        service_name: Name of service for logging ("drive" or "photos")
        log_messages: Whether to log informational messages (default: True)

    Returns:
        Sync interval in seconds
    """
    sync_interval = get_config_value_or_default(
        config=config,
        config_path=config_path,
        default=DEFAULT_SYNC_INTERVAL_SEC,
    )

    # 0 is neither an interval nor one-shot (negative): a service that is
    # always due would sync back to back with no sleep, which is the
    # fastest way to get throttled by Apple. Treat it as unset.
    if sync_interval == 0:
        if log_messages:
            log_invalid_config_value(
                config_path,
                sync_interval,
                f"a positive number of seconds, or negative for one-shot. Using default {DEFAULT_SYNC_INTERVAL_SEC}",
            )
        sync_interval = DEFAULT_SYNC_INTERVAL_SEC

    if log_messages:
        if sync_interval == DEFAULT_SYNC_INTERVAL_SEC:
            log_config_not_found_warning(
                config_path,
                f"is not found. Using default sync_interval: {sync_interval} seconds ...",
            )
        else:
            log_config_found_info(
                f"Syncing {service_name} every {sync_interval} seconds.",
            )

    return sync_interval


def get_drive_sync_interval(config: dict, log_messages: bool = True) -> int:
    """Return drive sync interval from config.

    Args:
        config: Configuration dictionary
        log_messages: Whether to log informational messages (default: True)

    Returns:
        Drive sync interval in seconds
    """
    config_path = ["drive", "sync_interval"]
    return get_sync_interval(
        config=config,
        config_path=config_path,
        service_name="drive",
        log_messages=log_messages,
    )


def get_drive_request_timeout(config: dict) -> int:
    """Return drive request timeout from config.

    Args:
        config: Configuration dictionary

    Returns:
        Request timeout in seconds (default: DEFAULT_REQUEST_TIMEOUT_SEC)
    """
    config_path = ["drive", "request_timeout"]
    return get_config_value_or_default(
        config=config,
        config_path=config_path,
        default=DEFAULT_REQUEST_TIMEOUT_SEC,
    )


def get_photos_sync_interval(config: dict, log_messages: bool = True) -> int:
    """Return photos sync interval from config.

    Args:
        config: Configuration dictionary
        log_messages: Whether to log informational messages (default: True)

    Returns:
        Photos sync interval in seconds
    """
    config_path = ["photos", "sync_interval"]
    return get_sync_interval(
        config=config,
        config_path=config_path,
        service_name="photos",
        log_messages=log_messages,
    )


# =============================================================================
# Thread Configuration Functions
# =============================================================================


def calculate_default_max_threads() -> int:
    """Calculate default maximum threads based on CPU cores.

    Returns:
        Default max threads (min of CPU count and 8)
    """
    return min(multiprocessing.cpu_count(), 8)


def parse_max_threads_value(max_threads_config: Any, default_max_threads: int) -> int:
    """Parse and validate max_threads configuration value.

    Args:
        max_threads_config: Raw config value (string "auto" or integer)
        default_max_threads: Default value to use

    Returns:
        Validated max threads value (capped at 16)
    """
    # Handle "auto" value
    if isinstance(max_threads_config, str) and max_threads_config.lower() == "auto":
        max_threads = default_max_threads
        log_config_found_info(
            f"Using automatic thread count: {max_threads} threads (based on CPU cores).",
        )
    elif isinstance(max_threads_config, int) and max_threads_config >= 1:
        max_threads = min(
            max_threads_config, 16,
        )  # Cap at 16 to avoid overwhelming servers
        log_config_found_info(f"Using configured max_threads: {max_threads}.")
    else:
        log_invalid_config_value(
            ["app", "max_threads"],
            max_threads_config,
            "'auto' or integer >= 1",
        )
        max_threads = default_max_threads

    return max_threads


def get_web_ui_enabled(config: dict) -> bool:
    """Return whether the embedded web UI should start on container boot.

    Default: **False** — opt-in. Existing mandarons installs see no
    behaviour change; only users who explicitly set
    ``app.web_ui.enabled: true`` open the port.
    """
    return bool(
        get_config_value_or_default(
            config=config,
            config_path=["app", "web_ui", "enabled"],
            default=False,
        ),
    )


def get_web_ui_host(config: dict) -> str:
    """Web UI bind address.

    Default ``127.0.0.1`` — the web UI accepts the user's Apple ID
    password on POST /auth/password with no built-in authentication and
    no CSRF token (the feature assumes a reverse-proxy trust boundary
    in front of it). Defaulting to loopback means the credential-
    accepting form is never exposed to LAN/public on a vanilla install.
    Users who run behind a reverse proxy or want explicit LAN exposure
    set ``app.web_ui.host: 0.0.0.0`` consciously.
    """
    return str(
        get_config_value_or_default(
            config=config,
            config_path=["app", "web_ui", "host"],
            default="127.0.0.1",
        ),
    )


def get_web_ui_port(config: dict) -> int:
    """Web UI TCP port. Default ``8080``. Coexists with mandarons' legacy
    ``EXPOSE 80`` (unused) — no port collision."""
    return int(
        get_config_value_or_default(
            config=config,
            config_path=["app", "web_ui", "port"],
            default=8080,
        ),
    )


def get_web_ui_public_url(config: dict) -> str | None:
    """Public-facing URL for the web UI, used in notifications.

    The daemon only knows its local bind host:port; the user-facing URL
    (e.g. ``https://icloud.example.com`` behind a reverse proxy) must be
    declared explicitly. When unset, notifications fall back to
    ``http://{host}:{port}`` and log a one-shot warning at startup.
    """
    value = get_config_value_or_default(
        config=config,
        config_path=["app", "web_ui", "public_url"],
        default=None,
    )
    if value is None:
        return None
    return str(value).rstrip("/")


def get_trust_expiry_warn_days(config: dict) -> int:
    """Warn this many days before Apple's trust cookie expires.

    Default 7. The check + notification fires once per cookie-lifetime
    when ``trust_days_remaining`` first drops below this threshold so
    the user can tap refresh-trust *before* the sync loop hits a
    failed-auth state.
    """
    return int(
        get_config_value_or_default(
            config=config,
            config_path=["app", "trust_expiry_warn_days"],
            default=7,
        ),
    )


def get_trust_refresh_days(config: dict) -> int:
    """Proactively re-trust when the cookie has this many days left.

    Default 14. Apple's trust window is finite, but ``trust_session``
    mints a fresh token whenever it is called on a live session, so
    re-trusting on a schedule keeps the *persisted* token young. That is
    what lets a container restart resume without a second factor -- the
    common failure mode otherwise is a long-running process holding a
    valid in-memory session while the token on disk quietly expires,
    stranding the next cold start on a 2FA prompt.

    Must exceed ``trust_expiry_warn_days`` for the refresh to get a
    chance before the warning fires. Set to 0 to disable.
    """
    refresh_days = int(
        get_config_value_or_default(
            config=config,
            config_path=["app", "trust_refresh_days"],
            default=14,
        ),
    )
    _warn_if_refresh_cannot_precede_warning(config, refresh_days)
    return refresh_days


def _warn_if_refresh_cannot_precede_warning(config: dict, refresh_days: int) -> None:
    """Say so once when the refresh threshold is at or below the warn threshold.

    The refresh exists so the expiry warning never has to fire. With
    ``trust_refresh_days <= trust_expiry_warn_days`` the warning always fires
    first, and the user is told to re-authenticate a session the container
    was about to renew on its own. Not an error -- both still work -- so it
    is a one-time warning rather than a rejected config.
    """
    if refresh_days <= 0:
        return
    warn_days = get_trust_expiry_warn_days(config=config)
    key = "app > trust_refresh_days <= trust_expiry_warn_days"
    if refresh_days <= warn_days and key not in _config_warning_cache:
        _config_warning_cache.add(key)
        LOGGER.warning(
            f"app.trust_refresh_days ({refresh_days}) is not above "
            f"app.trust_expiry_warn_days ({warn_days}), so the expiry warning "
            f"will fire before the proactive refresh gets a chance. Raise "
            f"trust_refresh_days, or lower trust_expiry_warn_days.",
        )


def get_app_max_threads(config: dict) -> int:
    """Return app-level max threads from config with support for 'auto' value.

    Args:
        config: Configuration dictionary

    Returns:
        Maximum number of threads for parallel operations
    """
    default_max_threads = calculate_default_max_threads()
    config_path = ["app", "max_threads"]

    if not traverse_config_path(config=config, config_path=config_path):
        log_config_debug(
            f"max_threads is not found in {config_path_to_string(config_path=config_path)}. "
            f"Using default max_threads: {default_max_threads} (auto) ...",
        )
        return default_max_threads

    max_threads_config = get_config_value(config=config, config_path=config_path)
    return parse_max_threads_value(max_threads_config, default_max_threads)


def get_mount_marker_filename(config: dict) -> str:
    """Return the filename used as the mount-failsafe marker (default `.mounted`).

    The marker is the empty/sentinel file the user touches in a destination
    directory to assert "this path is correctly bind-mounted". The mount
    checker (``sync._check_mount_marker``) refuses to sync into a destination
    that lacks this file when ``require_mount_marker`` is enabled.

    Args:
        config: Configuration dictionary

    Returns:
        Filename string (relative to each destination directory).
    """
    config_path = ["app", "mount_marker_filename"]
    return str(get_config_value_or_default(config=config, config_path=config_path, default=".mounted"))


def get_usage_tracking_enabled(config: dict) -> bool:
    """Get usage tracking enabled setting from configuration.

    Args:
        config: Configuration dictionary

    Returns:
        True if usage tracking is enabled (default), False if disabled
    """
    config_path = ["app", "usage_tracking", "enabled"]
    if not traverse_config_path(config=config, config_path=config_path):
        return True  # Default to enabled if not configured

    value = get_config_value(config=config, config_path=config_path)
    if isinstance(value, bool):
        return value

    # Handle string values for backwards compatibility
    if isinstance(value, str):
        return value.lower() not in ("false", "no", "0", "disabled", "off")

    # Default to enabled for any other type
    return True


# =============================================================================
# Root Destination Functions
# =============================================================================


def get_root_destination_path(config: dict) -> str:
    """Get root destination path from config without creating directory.

    Args:
        config: Configuration dictionary

    Returns:
        Root destination path string
    """
    config_path = ["app", "root"]
    root_destination = get_config_value_or_default(
        config=config,
        config_path=config_path,
        default=DEFAULT_ROOT_DESTINATION,
    )

    if not traverse_config_path(config=config, config_path=config_path):
        log_config_not_found_warning(
            config_path,
            f"root destination is missing. Using default root destination: {root_destination}",
        )

    return root_destination


def prepare_root_destination(config: dict) -> str:
    """Prepare root destination by creating directory if needed.

    Args:
        config: Configuration dictionary

    Returns:
        Absolute path to root destination directory
    """
    log_config_debug("Checking root destination ...")
    root_destination = get_root_destination_path(config)
    return ensure_directory_exists(root_destination)


# =============================================================================
# Drive Configuration Functions
# =============================================================================


def get_drive_destination_path(config: dict) -> str:
    """Get drive destination path from config without creating directory.

    Args:
        config: Configuration dictionary

    Returns:
        Drive destination path string
    """
    config_path = ["drive", "destination"]
    drive_destination = get_config_value_or_default(
        config=config,
        config_path=config_path,
        default=DEFAULT_DRIVE_DESTINATION,
    )

    if not traverse_config_path(config=config, config_path=config_path):
        log_config_not_found_warning(
            config_path,
            f"destination is missing. Using default drive destination: {drive_destination}.",
        )

    return drive_destination


def prepare_drive_destination(config: dict) -> str:
    """Prepare drive destination path by creating directory if needed.

    Args:
        config: Configuration dictionary

    Returns:
        Absolute path to drive destination directory
    """
    log_config_debug("Checking drive destination ...")
    root_path = prepare_root_destination(config=config)
    drive_destination = get_drive_destination_path(config)
    return join_and_ensure_path(root_path, drive_destination)


def get_drive_remove_obsolete(config: dict) -> bool:
    """Return drive remove obsolete flag from config.

    Args:
        config: Configuration dictionary

    Returns:
        True if obsolete files should be removed, False otherwise
    """
    config_path = ["drive", "remove_obsolete"]
    drive_remove_obsolete = get_config_value_or_default(
        config=config, config_path=config_path, default=False,
    )

    if not drive_remove_obsolete:
        _log_config_warning_once(
            config_path,
            "remove_obsolete is not found. Not removing the obsolete files and folders.",
        )
    else:
        log_config_debug(
            f"{'R' if drive_remove_obsolete else 'Not R'}emoving obsolete files and folders ...",
        )

    return drive_remove_obsolete


def get_drive_flatten_packages(config: dict | None) -> bool:
    """Return whether iCloud Drive package downloads should be kept on
    disk as single binary files (zip / gzip bytes) instead of being
    unpacked into bundle directories.

    Default ``False`` — preserves the historical mandarons behaviour
    of unpacking ``.band``-style bundles so the local representation
    mirrors macOS's directory-bundle semantics.

    Setting this to ``True`` is appropriate for backup-style deployments
    (NAS, cold storage) where the operator prefers:

    - **Single-file storage** — one mtime / size per package for
      simpler dedup, restoration, and round-trip back to iCloud.
    - **No internal name collisions** — two iWork files in the same
      folder normally share bare-pathed internal entries like
      ``Data/Document.iwa``; unpacking both into the same parent dir
      raises ``FileExistsError``. Skipping unpack avoids this entirely.
    - **Lower inode footprint** — large bundles often expand to
      hundreds of small files on disk.

    Args:
        config: Configuration dictionary (None ok).

    Returns:
        bool — True if packages should be kept as single files.
    """
    if not config:
        return False
    config_path = ["drive", "flatten_packages"]
    return bool(
        get_config_value_or_default(
            config=config, config_path=config_path, default=False,
        ),
    )


def get_drive_require_mount_marker(config: dict) -> bool:
    """Return whether Drive sync requires the mount-failsafe marker file.

    When True, ``sync._check_mount_marker`` refuses to start a Drive sync
    until the marker file (see ``get_mount_marker_filename``) exists in
    the Drive destination directory. Protects against silent bind-mount
    failures dumping iCloud Drive content into the wrong place.

    Default: False (preserves historical behaviour — no breaking change).

    Args:
        config: Configuration dictionary

    Returns:
        True if the marker is required before each Drive sync.
    """
    config_path = ["drive", "require_mount_marker"]
    return bool(get_config_value_or_default(config=config, config_path=config_path, default=False))


# =============================================================================
# Photos Configuration Functions
# =============================================================================


def get_photos_enumeration_chunk_size(config: dict | None) -> int:
    """Tasks to buffer before draining via execute_parallel_downloads.

    Smaller = lower peak memory, more per-chunk HTTP setup overhead.
    Larger = higher peak memory, fewer chunks. Default 1000 keeps
    resident set at ~10 MB on typical libraries while still amortising
    connection setup. Tested empirically on a 111K-photo library:
    1000 sustained < 1 GB resident through the full enumeration.

    Args:
        config: Configuration dictionary (None falls back to default).

    Returns:
        Positive integer chunk size, defaulting to 1000.
    """
    raw = get_config_value_or_default(
        config=config or {},
        config_path=["photos", "enumeration_chunk_size"],
        default=DEFAULT_ENUMERATION_CHUNK_SIZE,
    )
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_ENUMERATION_CHUNK_SIZE
    return value if value > 0 else DEFAULT_ENUMERATION_CHUNK_SIZE


def get_photos_destination_path(config: dict) -> str:
    """Get photos destination path from config without creating directory.

    Args:
        config: Configuration dictionary

    Returns:
        Photos destination path string
    """
    config_path = ["photos", "destination"]
    photos_destination = get_config_value_or_default(
        config=config,
        config_path=config_path,
        default=DEFAULT_PHOTOS_DESTINATION,
    )

    if not traverse_config_path(config=config, config_path=config_path):
        log_config_not_found_warning(
            config_path,
            f"destination is missing. Using default photos destination: {config_path_to_string(config_path)}",
        )

    return photos_destination


def prepare_photos_destination(config: dict) -> str:
    """Prepare photos destination path by creating directory if needed.

    Args:
        config: Configuration dictionary

    Returns:
        Absolute path to photos destination directory
    """
    log_config_debug("Checking photos destination ...")
    root_path = prepare_root_destination(config=config)
    photos_destination = get_photos_destination_path(config)
    return join_and_ensure_path(root_path, photos_destination)


def get_photos_all_albums(config: dict) -> bool:
    """Return flag to download all albums from config.

    Args:
        config: Configuration dictionary

    Returns:
        True if all albums should be synced, False otherwise
    """
    config_path = ["photos", "all_albums"]
    download_all = get_config_value_or_default(
        config=config, config_path=config_path, default=False,
    )

    if download_all:
        log_config_found_info("Syncing all albums.")

    return download_all


def get_photos_use_hardlinks(config: dict, log_messages: bool = True) -> bool:
    """Return flag to use hard links for duplicate photos from config.

    Args:
        config: Configuration dictionary
        log_messages: Whether to log informational messages (default: True)

    Returns:
        True if hard links should be used, False otherwise
    """
    config_path = ["photos", "use_hardlinks"]
    use_hardlinks = get_config_value_or_default(
        config=config, config_path=config_path, default=False,
    )

    if use_hardlinks and log_messages:
        log_config_found_info("Using hard links for duplicate photos.")

    return use_hardlinks


def get_photos_remove_obsolete(config: dict) -> bool:
    """Return photos remove obsolete flag from config.

    Args:
        config: Configuration dictionary

    Returns:
        True if obsolete files should be removed, False otherwise
    """
    config_path = ["photos", "remove_obsolete"]
    photos_remove_obsolete = get_config_value_or_default(
        config=config, config_path=config_path, default=False,
    )

    if not photos_remove_obsolete:
        _log_config_warning_once(
            config_path,
            "remove_obsolete is not found. Not removing the obsolete files and folders.",
        )
    else:
        log_config_debug(
            f"{'R' if photos_remove_obsolete else 'Not R'}emoving obsolete files and folders ...",
        )

    return photos_remove_obsolete


def get_photos_require_mount_marker(config: dict) -> bool:
    """Return whether Photos sync requires the mount-failsafe marker file.

    When True, ``sync._check_mount_marker`` refuses to start a Photos sync
    until the marker file (see ``get_mount_marker_filename``) exists in
    the Photos destination directory. Protects against silent bind-mount
    failures dumping the entire iCloud photo library into the wrong place.

    Default: False (preserves historical behaviour — no breaking change).

    Args:
        config: Configuration dictionary

    Returns:
        True if the marker is required before each Photos sync.
    """
    config_path = ["photos", "require_mount_marker"]
    return bool(get_config_value_or_default(config=config, config_path=config_path, default=False))


def get_photos_folder_format(config: dict) -> str | None:
    """Return filename format or None.

    Args:
        config: Configuration dictionary

    Returns:
        Folder format string if configured, None otherwise
    """
    config_path = ["photos", "folder_format"]
    fmt = get_config_value_or_none(config=config, config_path=config_path)

    if fmt:
        log_config_found_info(f"Using format {fmt}.")

    return fmt


def get_photos_folder_format_in_albums(config: dict) -> bool:
    """Whether ``photos.folder_format`` applies inside album directories.

    Default: **True** -- the historical behaviour, where a configured
    ``folder_format`` creates its date subdirectories in the ``all``
    folder, the ``All Photos`` folder, and every album folder alike.

    Set ``false`` to write each album's photos directly into the album
    directory while ``All Photos`` and ``all`` keep the configured
    structure. This is the common request when ``all_albums: true`` is
    used to browse per-album folders: the album is already a grouping,
    so a second date split inside it mostly produces near-empty
    directories.

    The key is a scope switch, not a second format: ``folder_format``
    remains the only value that decides the directory names, so the two
    cannot disagree. Album subalbums inherit the album's setting, and
    ``All Photos`` is exempt by name because it is the whole-library
    view rather than a user-created album.

    Args:
        config: Configuration dictionary

    Returns:
        True if album folders honour ``folder_format`` (default), False
        to write album photos flat.
    """
    config_path = ["photos", "folder_format_in_albums"]
    return bool(
        get_config_value_or_default(
            config=config,
            config_path=config_path,
            default=True,
        ),
    )


def get_photos_all_folder(config: dict) -> str:
    """Folder that holds a library's whole photo tree, under its destination.

    ``all`` by default (``<library>/all/<folder_format>/...``). An empty
    string puts the dated folders straight under the library's
    destination, which is how a tree adopted from another tool is laid
    out (``photos.adopt``).
    """
    value = get_config_value_or_none(config=config, config_path=["photos", "all_folder"])
    if value is None:
        return "all"
    value = str(value).strip().strip("/")
    if value in (".", ".."):
        log_config_error(["photos", "all_folder"], "must be a folder name or empty; using 'all'.")
        return "all"
    return value


def get_photos_folder_timezone(config: dict) -> str | None:
    """The time zone dated folders are named in, or None for UTC.

    ``photos.folder_timezone``: ``local`` is the container's own zone
    (``TZ``), which is what icloudpd names its day folders in; an IANA
    name (``America/Los_Angeles``) pins one. Unset keeps the dates as
    Apple sends them, in UTC, so an existing tree never moves.
    """
    config_path = ["photos", "folder_timezone"]
    value = get_config_value_or_none(config=config, config_path=config_path)
    if value is None or value is False or str(value).strip() == "":
        return None
    value = str(value).strip()
    if value.lower() == "local":
        return "local"
    try:
        zoneinfo.ZoneInfo(value)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        log_config_error(config_path, f"{value!r} is not a time zone; using UTC.")
        return None
    return value


_ADOPT_SOURCES = ("icloudpd",)


def get_photos_adopt(config: dict) -> str | None:
    """Another tool whose file names to recognise in place, or None.

    ``icloudpd``: a photo missing at its expected path is looked for under
    the names icloudpd gives (``name-<bytes>.ext``, ``name_HEVC.MOV``, any
    case) in the expected day folder and the day either side. A match of
    the right size counts as already backed up. Nothing is renamed.
    """
    value = get_config_value_or_none(config=config, config_path=["photos", "adopt"])
    if value is None or value is False:
        return None
    value = str(value).strip().lower()
    if value not in _ADOPT_SOURCES:
        log_config_error(["photos", "adopt"], f"{value!r} is not one of {', '.join(_ADOPT_SOURCES)}; ignoring it.")
        return None
    return value


def get_photos_request_timeout(config: dict) -> int:
    """Return the HTTP read timeout for photo downloads, in seconds.

    Drive downloads have had ``drive.request_timeout`` for a while; photo
    downloads had no timeout at all, so a stalled connection to Apple's CDN
    blocked its worker thread forever. The process stays alive and the
    container stays "healthy" while the sync never finishes.

    This is a between-bytes timeout, not a total-transfer budget, so large
    videos are unaffected -- it only fires when the connection goes quiet.
    """
    config_path = ["photos", "request_timeout"]

    if not traverse_config_path(config=config, config_path=config_path):
        return DEFAULT_REQUEST_TIMEOUT_SEC

    return get_config_value(config=config, config_path=config_path)


def get_photos_obsolete_delete_limit_percent(config: dict) -> int:
    """Share of a destination obsolete-cleanup may delete in one run.

    Cleanup is the only destructive step in a sync and it infers deletions
    from the absence of a path in the run's tracked-file set, so any bug that
    leaves paths untracked is acted on at full speed. Above this share the
    run reports instead of deleting.

    Args:
        config: Configuration dictionary

    Returns:
        Percentage of a destination a single cleanup run may delete.
        ``DEFAULT_OBSOLETE_DELETE_LIMIT_PERCENT`` when unset; 0 disables
        the limit entirely.
    """
    config_path = ["photos", "obsolete_delete_limit_percent"]

    if not traverse_config_path(config=config, config_path=config_path):
        return DEFAULT_OBSOLETE_DELETE_LIMIT_PERCENT

    return get_config_value(config=config, config_path=config_path)


# =============================================================================
# Photos Filter Configuration Functions
# =============================================================================


# Friendly spellings for the canonical version keys, borrowed from icloudpd's
# ``--size`` vocabulary: ``adjusted`` is Apple's rendered edit (``full``) and
# ``alternative`` is the RAW/JPEG pair alternate (``original_alt``), which is
# not an edit.
FILE_SIZE_ALIASES = {
    "adjusted": "full",
    "alternative": "original_alt",
}


def validate_file_sizes(file_sizes: list[str]) -> list[str]:
    """Validate and filter file sizes against valid options.

    Accepts any key in ``PhotoAsset.PHOTO_VERSION_LOOKUP``, including the
    ``live_video_*`` keys: add ``live_video_original`` to ``file_sizes`` to
    download the paired ``.mov`` of a Live Photo (and ``live_video_medium`` /
    ``live_video_thumb`` for smaller variants). Photos that aren't Live Photos
    simply don't have those versions and are skipped.

    Two friendly aliases are normalized to their canonical keys, mirroring
    icloudpd's vocabulary: ``adjusted`` -> ``full`` (Apple's rendered edit)
    and ``alternative`` -> ``original_alt`` (the RAW/alternate rendition,
    *not* an edit). Duplicates that appear after normalization are collapsed,
    so ``[original, adjusted, full]`` downloads the edit once.

    Args:
        file_sizes: List of file size strings to validate

    Returns:
        List of valid file sizes (defaults to ["original"] if all invalid)
    """
    valid_file_sizes = list(PhotoAsset.PHOTO_VERSION_LOOKUP.keys())
    validated_sizes = []

    for file_size in file_sizes:
        canonical = FILE_SIZE_ALIASES.get(file_size, file_size)
        if canonical not in valid_file_sizes:
            log_invalid_config_value(
                ["photos", "filters", "file_sizes"],
                file_size,
                ",".join(valid_file_sizes),
            )
        elif canonical not in validated_sizes:
            validated_sizes.append(canonical)

    return validated_sizes if validated_sizes else ["original"]


def get_photos_filename_format(config: dict) -> str:
    """Filename naming convention for downloaded photos.

    - ``"metadata"`` (default, backward-compatible): ``name__filesize__base64id.ext``
      — mandarons' historical format. Encodes the CloudKit asset ID into the
      filename so the same source photo can be unambiguously round-tripped to
      its iCloud record from the local file alone.
    - ``"simple"``: ``name.ext`` — the boredazfcuk/docker-icloudpd convention
      (and Apple's own download-from-icloud.com convention). Drops the
      metadata suffix entirely. Trade-off: rename collisions are possible
      (two distinct iCloud photos sharing the same human filename land on
      the same path on disk; ``collect_download_task`` detects this and
      falls back to the metadata-suffix name for the colliding photo so
      both files coexist).
      Useful for users migrating from boredazfcuk who want to point
      mandarons at their existing photo tree without triggering a full
      re-download — ``check_photo_exists`` compares by file size, not by
      filename suffix, so matching simple-format files are correctly
      treated as already-present.

    Returns:
        Either ``"metadata"`` (default) or ``"simple"``.
    """
    config_path = ["photos", "filename_format"]
    value = get_config_value_or_none(config=config, config_path=config_path)
    if value is None:
        return "metadata"
    value = str(value).lower().strip()
    if value not in ("metadata", "simple"):
        log_config_not_found_warning(
            config_path, f"unknown value {value!r}; falling back to 'metadata'",
        )
        return "metadata"
    return value


def get_photos_file_format(config: dict) -> str | None:
    """Single filename template applied to all versions (``photos.file_format``).

    Mirrors ``folder_format`` but for the filename. Uses ``${photo.*}`` tokens
    (see ``photo_path_utils.render_filename_template``). When set it overrides
    ``filename_format``. Returns ``None`` (use ``filename_format``) when unset.
    """
    config_path = ["photos", "file_format"]
    value = get_config_value_or_none(config=config, config_path=config_path)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        log_config_not_found_warning(config_path, "must be a non-empty template string; ignoring")
        return None
    return value


def get_photos_variant_separator(config: dict) -> str:
    """Separator inserted before the variant in ``${photo.variant_suffix}``.

    Defaults to ``"_"``. Only appears when a version is non-primary (not
    original/full), so primaries stay un-suffixed.
    """
    config_path = ["photos", "variant_separator"]
    value = get_config_value_or_none(config=config, config_path=config_path)
    return str(value) if value is not None else "_"


def get_photos_preserve_originals_as_bak(config: dict) -> bool:
    """Whether to hide untouched-original copies of edited photos via ``.original.bak``.

    When True AND ``photos.filters.file_sizes`` contains BOTH ``original``
    AND ``full`` (the edit), an edited photo lands as TWO files on disk:

      - ``IMG_1234.jpeg``              — the edited "current view" (visible)
      - ``IMG_1234.HEIC.original.bak`` — the untouched original (invisible
        to Plex / Photos.app / Synology Photos / any photo browser, since
        no app recognises ``.bak`` as an image extension), but filesystem-
        recoverable

    Unedited photos (no ``full`` version) are unaffected. ``original_alt`` is
    the RAW/JPEG pair alternate, not an edit, and no longer activates this.

    Default False (backward-compatible — no behaviour change for existing
    mandarons users).
    """
    config_path = ["photos", "preserve_originals_as_bak"]
    value = get_config_value_or_none(config=config, config_path=config_path)
    return bool(value) if value is not None else False


def get_recycle_bin_enabled(config: dict) -> bool:
    """Whether obsolete-file cleanup moves things to the recycle bin.

    ``app.recycle_bin.enabled``. Off by default: cleanup deletes, as before.
    The bin never widens what cleanup removes; ``remove_obsolete`` still
    decides that.
    """
    value = get_config_value_or_none(config=config, config_path=["app", "recycle_bin", "enabled"])
    return bool(value) if value is not None else False


def get_recycle_bin_retention_days(config: dict) -> int | None:
    """Days the recycle bin keeps what cleanup moved there; None keeps forever.

    ``app.recycle_bin.retention_days``. Anything but a positive whole number
    is reported and treated as unset -- keeping forever is the safe reading
    of a value that cannot be trusted.
    """
    config_path = ["app", "recycle_bin", "retention_days"]
    value = get_config_value_or_none(config=config, config_path=config_path)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        log_invalid_config_value(config_path, value, "a positive number of days; keeping deleted files forever")
        return None
    return value


def get_photos_library_destinations(config: dict) -> dict[str, str]:
    """Get per-library destination subdirectory mapping from photos config.

    Optional config block (under top-level ``photos``):

    .. code-block:: yaml

        photos:
          destination: photos
          library_destinations:
            PrimarySync: personal
            SharedLibrary: shared

    When set, photos from each library are written to
    ``<photos.destination>/<library_destinations[library]>/...`` instead of
    sharing one destination tree. When unset (the default), all libraries
    share the single ``photos.destination`` path — preserving the historical
    behaviour of mandarons/icloud-docker.

    Returns:
        Dict mapping library name → subdirectory relative to ``photos.destination``.
        Returns ``{}`` if not configured (backward-compatible default).
    """
    config_path = ["photos", "library_destinations"]
    mapping = get_config_value_or_none(config=config, config_path=config_path)
    if not mapping or not isinstance(mapping, dict):
        return {}
    return {str(k): str(v) for k, v in mapping.items()}


def get_photos_shared_albums(config: dict) -> SharedAlbumsConfig | None:
    """Get the ``photos.shared_albums`` setting.

    .. code-block:: yaml

        photos:
          shared_albums: true               # every album
          shared_albums: {exclude: ["Work offsite"]}

    Returns:
        ``SharedAlbumsConfig`` when the feature is on, ``None`` when it is
        ``false``, missing, or not a valid value (which also logs a warning).
    """
    config_path = ["photos", "shared_albums"]
    value = get_config_value_or_none(config=config, config_path=config_path)
    if value is None or value is False:
        return None
    if value is True:
        return SharedAlbumsConfig()
    exclude = value.get("exclude", []) if isinstance(value, dict) else None
    if isinstance(exclude, list) and all(isinstance(name, str) for name in exclude):
        return SharedAlbumsConfig(exclude=frozenset(unicodedata.normalize("NFC", name) for name in exclude))
    log_invalid_config_value(
        config_path=config_path,
        invalid_value=value,
        valid_values="true, false, or {exclude: [album names]}",
    )
    return None


def get_photos_libraries_filter(config: dict, base_config_path: list[str]) -> list[str] | None:
    """Get libraries filter from photos config.

    Args:
        config: Configuration dictionary
        base_config_path: Base path to filters section

    Returns:
        List of library names if configured, None otherwise
    """
    config_path = base_config_path + ["libraries"]
    libraries = get_config_value_or_none(config=config, config_path=config_path)

    if not libraries or len(libraries) == 0:
        log_config_not_found_warning(
            config_path, "not found. Downloading all libraries ...",
        )
        return None

    return libraries


def get_photos_albums_filter(
    config: dict, base_config_path: list[str],
) -> list[str] | None:
    """Get albums filter from photos config.

    Args:
        config: Configuration dictionary
        base_config_path: Base path to filters section

    Returns:
        List of album names if configured, None otherwise
    """
    config_path = base_config_path + ["albums"]
    albums = get_config_value_or_none(config=config, config_path=config_path)

    if not albums or len(albums) == 0:
        log_config_not_found_warning(
            config_path, "not found. Downloading all albums ...",
        )
        return None

    return albums


def get_photos_file_sizes_filter(
    config: dict, base_config_path: list[str],
) -> list[str]:
    """Get file sizes filter from photos config.

    Args:
        config: Configuration dictionary
        base_config_path: Base path to filters section

    Returns:
        List of file size options (defaults to ["original"])
    """
    config_path = base_config_path + ["file_sizes"]

    if not traverse_config_path(config=config, config_path=config_path):
        log_config_not_found_warning(
            config_path, "not found. Downloading original size photos ...",
        )
        return ["original"]

    file_sizes = get_config_value(config=config, config_path=config_path)
    return validate_file_sizes(file_sizes)


def get_photos_fallback_to_original(config: dict) -> bool:
    """Whether an absent requested size falls back to ``original``.

    ``photos.filters.fallback_to_original`` (default false, backward
    compatible). When true, a photo that has no copy of a requested version
    is downloaded as its ``original`` instead of being skipped, which is how
    icloudpd behaves. That makes ``file_sizes: [adjusted]`` mean "the edit,
    or the untouched original if the photo was never edited".

    ``live_video_*`` requests never fall back: those versions are QuickTime
    movies, and substituting the still image would write JPEG bytes under a
    ``.mov`` name.

    Args:
        config: Configuration dictionary

    Returns:
        True when the fallback is enabled, False otherwise.
    """
    config_path = ["photos", "filters", "fallback_to_original"]
    value = get_config_value_or_none(config=config, config_path=config_path)
    return bool(value) if value is not None else False


def get_photos_extensions_filter(
    config: dict, base_config_path: list[str],
) -> list[str] | None:
    """Get extensions filter from photos config.

    Args:
        config: Configuration dictionary
        base_config_path: Base path to filters section

    Returns:
        List of file extensions if configured, None otherwise
    """
    config_path = base_config_path + ["extensions"]
    extensions = get_config_value_or_none(config=config, config_path=config_path)

    if not extensions or len(extensions) == 0:
        log_config_not_found_warning(
            config_path, "not found. Downloading all extensions ...",
        )
        return None

    return extensions


def get_photos_filters(config: dict) -> dict[str, Any]:
    """Return photos filters from config.

    Args:
        config: Configuration dictionary

    Returns:
        Dictionary containing filter configuration for photos
    """
    photos_filters = {
        "libraries": None,
        "albums": None,
        "file_sizes": ["original"],
        "extensions": None,
        "fallback_to_original": False,
    }

    base_config_path = ["photos", "filters"]

    # Check for filters section existence
    if not traverse_config_path(config=config, config_path=base_config_path):
        log_config_not_found_warning(
            base_config_path,
            "not found. Downloading all libraries and albums with original size ...",
        )
        return photos_filters

    # Parse individual filter components
    photos_filters["libraries"] = get_photos_libraries_filter(config, base_config_path)
    photos_filters["albums"] = get_photos_albums_filter(config, base_config_path)
    photos_filters["file_sizes"] = get_photos_file_sizes_filter(
        config, base_config_path,
    )
    photos_filters["extensions"] = get_photos_extensions_filter(
        config, base_config_path,
    )
    photos_filters["fallback_to_original"] = get_photos_fallback_to_original(
        config=config,
    )

    return photos_filters


# =============================================================================
# SMTP Configuration Functions
# =============================================================================


def get_smtp_config_value(
    config: dict, key: str, warn_if_missing: bool = True,
) -> str | None:
    """Get SMTP configuration value with optional warning.

    Common helper for SMTP config retrieval to reduce duplication.

    Args:
        config: Configuration dictionary
        key: SMTP config key name
        warn_if_missing: Whether to log warning if not found

    Returns:
        Config value if found, None otherwise
    """
    config_path = ["app", "smtp", key]
    value = get_config_value_or_none(config=config, config_path=config_path)

    if value is None and warn_if_missing:
        log_config_not_found_warning(config_path, f"{key} is not found.")

    return value


def get_smtp_email(config: dict) -> str | None:
    """Return smtp from email from config.

    Args:
        config: Configuration dictionary

    Returns:
        SMTP email address if configured, None otherwise
    """
    return get_smtp_config_value(config, "email", warn_if_missing=False)


def get_smtp_username(config: dict) -> str | None:
    """Return smtp username from the config, if set.

    Args:
        config: Configuration dictionary

    Returns:
        SMTP username if configured, None otherwise
    """
    return get_smtp_config_value(config, "username", warn_if_missing=False)


def get_smtp_to_email(config: dict) -> str | None:
    """Return smtp to email from config, defaults to from email.

    Args:
        config: Configuration dictionary

    Returns:
        SMTP 'to' email address, falling back to 'from' email if not specified
    """
    to_email = get_smtp_config_value(config, "to", warn_if_missing=False)
    return to_email if to_email else get_smtp_email(config=config)


def get_smtp_password(config: dict) -> str | None:
    """Return smtp password from config.

    Args:
        config: Configuration dictionary

    Returns:
        SMTP password if configured, None otherwise
    """
    return get_smtp_config_value(config, "password", warn_if_missing=True)


def get_smtp_host(config: dict) -> str | None:
    """Return smtp host from config.

    Args:
        config: Configuration dictionary

    Returns:
        SMTP host if configured, None otherwise
    """
    return get_smtp_config_value(config, "host", warn_if_missing=True)


def get_smtp_port(config: dict) -> int | None:
    """Return smtp port from config.

    Args:
        config: Configuration dictionary

    Returns:
        SMTP port if configured, None otherwise
    """
    return get_smtp_config_value(config, "port", warn_if_missing=True)  # type: ignore[return-value]


def get_smtp_no_tls(config: dict) -> bool:
    """Return smtp no_tls flag from config.

    Args:
        config: Configuration dictionary

    Returns:
        True if TLS should be disabled, False otherwise
    """
    no_tls = get_smtp_config_value(config, "no_tls", warn_if_missing=True)
    return no_tls if no_tls is not None else False  # type: ignore[return-value]


# =============================================================================
# Notification Service Configuration Functions
# =============================================================================


def get_notification_config_value(config: dict, service: str, key: str) -> str | None:
    """Get notification service configuration value.

    Common helper for notification service config retrieval.

    Args:
        config: Configuration dictionary
        service: Service name (telegram, discord, pushover)
        key: Config key name

    Returns:
        Config value if found, None otherwise
    """
    config_path = ["app", service, key]
    value = get_config_value_or_none(config=config, config_path=config_path)

    if value is None:
        log_config_not_found_warning(config_path, f"{key} is not found.")

    return value


def get_telegram_bot_token(config: dict) -> str | None:
    """Return telegram bot token from config.

    Args:
        config: Configuration dictionary

    Returns:
        Telegram bot token if configured, None otherwise
    """
    return get_notification_config_value(config, "telegram", "bot_token")


def get_telegram_chat_id(config: dict) -> str | None:
    """Return telegram chat id from config.

    Args:
        config: Configuration dictionary

    Returns:
        Telegram chat ID if configured, None otherwise
    """
    return get_notification_config_value(config, "telegram", "chat_id")


def get_telegram_listen_enabled(config: dict) -> bool:
    """Whether to poll Telegram for inbound replies during a 2FA wait.

    Opt-in (default False). When True, the 2FA wait gap is replaced with a
    Telegram ``getUpdates`` poll: the user replies the auth keyword to have a
    code pushed to their Apple devices, then replies the 6-digit code -- so
    re-authentication can be completed from a phone, headless.

    Reuses ``app.telegram.bot_token`` / ``chat_id`` from the existing outbound
    config; ``chat_id`` filtering means only messages from the user's own chat
    are honoured (no separate auth surface).
    """
    return bool(
        get_config_value_or_none(
            config=config,
            config_path=["app", "telegram", "listen"],
        ),
    )


def get_telegram_auth_keyword(config: dict) -> str:
    """The reply keyword that triggers a 2FA push (default ``auth``).

    Customisable via ``app.telegram.auth_keyword`` so users running multiple
    containers in one chat can target a specific one (e.g. ``auth-photos``).
    Matched case-insensitively; returns the lowercased word.
    """
    # Optional key with a sane default -- quiet lookup so the absent case does
    # not log a "not found" warning on every 2FA wait.
    value = get_config_value_or_none(
        config=config,
        config_path=["app", "telegram", "auth_keyword"],
    )
    return str(value).strip().lower() if value else "auth"


def get_discord_webhook_url(config: dict) -> str | None:
    """Return discord webhook_url from config.

    Args:
        config: Configuration dictionary

    Returns:
        Discord webhook URL if configured, None otherwise
    """
    return get_notification_config_value(config, "discord", "webhook_url")


def get_discord_username(config: dict) -> str | None:
    """Return discord username from config.

    Args:
        config: Configuration dictionary

    Returns:
        Discord username if configured, None otherwise
    """
    return get_notification_config_value(config, "discord", "username")


def get_pushover_user_key(config: dict) -> str | None:
    """Return Pushover user key from config.

    Args:
        config: Configuration dictionary

    Returns:
        Pushover user key if configured, None otherwise
    """
    return get_notification_config_value(config, "pushover", "user_key")


def get_pushover_api_token(config: dict) -> str | None:
    """Return Pushover API token from config.

    Args:
        config: Configuration dictionary

    Returns:
        Pushover API token if configured, None otherwise
    """
    return get_notification_config_value(config, "pushover", "api_token")


def get_pushover_notification_priority(config: dict) -> int | None:
    """Return Pushover notification priority from config.

    Args:
        config: Configuration dictionary

    Returns:
        Pushover notification priority if configured, None otherwise
    """
    config_path = ["app", "pushover", "priority"]
    return get_config_value_or_none(config=config, config_path=config_path)


def get_webhook_url(config: dict, event: str) -> str | None:
    """Return the ping URL configured for a sync-lifecycle event.

    ``app.webhooks.start`` / ``success`` / ``failure`` are each optional and
    independent. Looked up quietly rather than through
    ``get_notification_config_value``: every event is consulted on every sync
    cycle, so the "not found" warning the other notification getters log would
    become three lines per cycle for anyone not using webhooks.

    Args:
        config: Configuration dictionary
        event: Event name -- ``start``, ``success`` or ``failure``

    Returns:
        The URL if configured and non-blank, None otherwise
    """
    config_path = ["app", "webhooks", event]
    value = get_config_value_or_none(config=config, config_path=config_path)
    if not value:
        return None
    return str(value).strip() or None


def get_webhook_post_url(config: dict) -> str | None:
    """Return ``app.webhooks.url`` -- the endpoint every event is POSTed to.

    Distinct from the ``start``/``success``/``failure`` GET pings: those report
    a cycle boundary to a monitor, this one receives the whole notification
    stream as JSON. Either, both or neither may be configured.

    Args:
        config: Configuration dictionary

    Returns:
        The URL if configured and non-blank, None otherwise
    """
    return get_webhook_url(config=config, event="url")


def get_webhook_events(config: dict) -> list[str] | None:
    """Return the ``app.webhooks.events`` allow-list, or None for "all".

    None and a configured list mean different things: no key at all sends
    every event, while an explicit (even empty) list sends only what it
    names. A non-list value is treated as absent rather than as an empty
    filter, so a typo cannot silently mute the endpoint.

    Args:
        config: Configuration dictionary

    Returns:
        List of event names, or None when unfiltered
    """
    value = get_config_value_or_none(config=config, config_path=["app", "webhooks", "events"])
    if not isinstance(value, list):
        return None
    return [str(event).strip() for event in value]


def get_webhook_headers(config: dict) -> dict[str, str]:
    """Return the extra request headers for ``app.webhooks.url``.

    Receivers behind an authenticating proxy need a bearer token or an API
    key, which has no other home in the config. Values are credentials and
    are never logged.

    Args:
        config: Configuration dictionary

    A key left without a value in YAML parses as None; such an entry is
    dropped rather than sent as the string "None".

    Returns:
        Mapping of header name to value; empty when unconfigured
    """
    value = get_config_value_or_none(config=config, config_path=["app", "webhooks", "headers"])
    if not isinstance(value, dict):
        return {}
    return {
        str(name): str(header_value)
        for name, header_value in value.items()
        if header_value is not None
    }


# =============================================================================
# Sync Summary Notification Configuration Functions
# =============================================================================


def get_sync_summary_enabled(config: dict) -> bool:
    """Return whether sync summary notifications are enabled.

    Args:
        config: Configuration dictionary

    Returns:
        True if sync summary is enabled, False otherwise (default: False)
    """
    config_path = ["app", "notifications", "sync_summary", "enabled"]
    if not traverse_config_path(config=config, config_path=config_path):
        return False

    value = get_config_value(config=config, config_path=config_path)
    return bool(value) if value is not None else False


def get_sync_summary_on_success(config: dict) -> bool:
    """Return whether to send summary on successful syncs.

    Args:
        config: Configuration dictionary

    Returns:
        True if should send on success, False otherwise (default: True)
    """
    config_path = ["app", "notifications", "sync_summary", "on_success"]
    if not traverse_config_path(config=config, config_path=config_path):
        return True  # Default to True if not configured

    value = get_config_value(config=config, config_path=config_path)
    return bool(value) if value is not None else True


def get_sync_summary_on_error(config: dict) -> bool:
    """Return whether to send summary when errors occur.

    Args:
        config: Configuration dictionary

    Returns:
        True if should send on error, False otherwise (default: True)
    """
    config_path = ["app", "notifications", "sync_summary", "on_error"]
    if not traverse_config_path(config=config, config_path=config_path):
        return True  # Default to True if not configured

    value = get_config_value(config=config, config_path=config_path)
    return bool(value) if value is not None else True


def get_sync_summary_min_downloads(config: dict) -> int:
    """Return minimum downloads required to trigger notification.

    Args:
        config: Configuration dictionary

    Returns:
        Minimum downloads threshold (default: 1)
    """
    config_path = ["app", "notifications", "sync_summary", "min_downloads"]
    if not traverse_config_path(config=config, config_path=config_path):
        return 1  # Default to 1 if not configured

    value = get_config_value(config=config, config_path=config_path)
    return int(value) if value is not None else 1
