"""Parallel download utilities.

This module provides parallel download coordination for iCloud Drive sync,
separating parallel execution logic from sync operations per SRP.
"""

__author__ = "Mandar Patil (mandarons@pm.me)"

import hashlib
import os
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import unquote

from src import (
    DEFAULT_REQUEST_TIMEOUT_SEC,
    config_parser,
    configure_icloudpy_logging,
    get_logger,
)
from src.drive_file_download import download_file
from src.drive_file_existence import file_exists, is_package, package_bundle_unchanged, package_exists
from src.drive_filtering import wanted_file

# Configure icloudpy logging immediately after import
configure_icloudpy_logging()

LOGGER = get_logger()

# Thread-safe lock for file set operations
files_lock = Lock()


def local_drive_filename(name: str) -> str:
    """Decode and normalize a Drive filename, leaving room for temporary suffixes."""
    decoded = unicodedata.normalize("NFC", unquote(name))
    encoded = decoded.encode()
    if len(encoded) <= 240:
        return decoded

    stem, extension = os.path.splitext(decoded)
    digest = hashlib.sha256(encoded).hexdigest()[:16]
    suffix = f"__{digest}{extension}"
    if len(suffix.encode()) > 240:
        return digest
    prefix = stem.encode()[: 240 - len(suffix.encode())]
    # The byte limit can split the last UTF-8 character.
    return prefix.decode(errors="ignore") + suffix


def collect_file_for_download(
    item: Any,
    destination_path: str,
    filters: list[str] | None,
    ignore: list[str] | None,
    files: set[str],
    config: dict | None = None,
) -> dict[str, Any] | None:
    """Collect file information for parallel download without immediately downloading.

    Args:
        item: iCloud file item
        destination_path: Local destination directory
        filters: File extension filters
        ignore: Ignore patterns
        files: Set to track processed files (thread-safe updates)
        config: Configuration dictionary (used to resolve request timeout)

    Returns:
        Download task info dict, or None if file should be skipped
    """
    if not (item and destination_path and files is not None):
        return None

    # Decode URL-encoded filename from iCloud API
    # This handles special characters like %CC%88 (combining diacritical marks)
    decoded_name = local_drive_filename(item.name)
    local_file = os.path.join(destination_path, decoded_name)
    local_file = unicodedata.normalize("NFC", local_file)

    if not wanted_file(filters=filters, ignore=ignore, file_path=local_file):
        return None

    # Thread-safe file set update
    with files_lock:
        files.add(local_file)

    flatten_packages = (
        bool(config_parser.get_drive_flatten_packages(config))
        if config
        else False
    )

    # Check local existence FIRST to avoid unnecessary network requests.
    # is_package() makes an HTTP call for every file, which is very slow
    # when syncing thousands of already-up-to-date files.
    if os.path.isfile(local_file):
        # It's a regular file locally — check if it's up-to-date (no network call)
        if file_exists(item=item, local_file=local_file):
            return None
        # File is outdated; still need to determine its type for re-download
    elif os.path.isdir(local_file):
        # A directory at this path means the item was previously downloaded as a
        # package. iCloud Drive items do not change type between file and package,
        # so package_exists() is the correct check here (no is_package() needed).
        # Note: package_exists() deletes the directory if it is outdated.
        if package_exists(item=item, local_package_path=local_file):
            with files_lock:
                for f in Path(local_file).glob("**/*"):
                    files.add(str(f))
            return None
        # Directory was deleted by package_exists(); schedule re-download as a package
        return {
            "item": item,
            "local_file": local_file,
            "is_package": True,
            "files": files,
            "timeout": config_parser.get_drive_request_timeout(config),
            "flatten_packages": flatten_packages,
        }

    # File/directory doesn't exist locally (or was an outdated regular file that needs
    # re-download) — make the network call to determine the item type
    timeout = config_parser.get_drive_request_timeout(config)
    item_is_package = is_package(item=item, timeout=timeout)

    # A package stored as a flat single-file bundle (unrecognised-mime package,
    # or flatten_packages=true) reports item.size as the package's *logical*
    # size, which never equals the on-disk bundle's byte count -- so file_exists()
    # above sees a spurious size mismatch and we'd re-download the bundle on every
    # sync. When it IS a package and the on-disk bundle's mtime already matches the
    # remote, the bytes are unchanged; skip the wasteful re-download. is_package()
    # was just called above, so this adds no extra network round-trip.
    if item_is_package and package_bundle_unchanged(item=item, local_file=local_file):
        return None

    # Return download task info
    return {
        "item": item,
        "local_file": local_file,
        "is_package": item_is_package,
        "files": files,
        "timeout": timeout,
        "flatten_packages": flatten_packages,
    }


def download_file_task(download_info: dict[str, Any]) -> bool:
    """Download a single file as part of parallel execution.

    Args:
        download_info: Dictionary containing download task information

    Returns:
        True if download succeeded, False otherwise
    """
    item = download_info["item"]
    local_file = download_info["local_file"]
    is_package = download_info["is_package"]
    files = download_info["files"]

    LOGGER.debug(f"[Thread] Starting download of {local_file}")

    try:
        downloaded_file = download_file(
            item=item,
            local_file=local_file,
            timeout=download_info.get("timeout", DEFAULT_REQUEST_TIMEOUT_SEC),
            flatten_packages=download_info.get("flatten_packages", False),
        )
        if not downloaded_file:
            return False

        if is_package:
            # Record the package's contents exactly as they are on disk, so
            # obsolete-file cleanup keeps them. They used to be renamed to the
            # NFD form of their whole path first, which on Linux failed under
            # a non-ASCII parent folder and otherwise moved the package's
            # mtime off iCloud's, so package_exists re-downloaded it every sync.
            with files_lock:
                files.update(str(f) for f in Path(downloaded_file).glob("**/*"))

        LOGGER.debug(f"[Thread] Completed download of {local_file}")
        return True
    except Exception as e:
        LOGGER.error(f"[Thread] Failed to download {local_file}: {e!s}")
        return False


def execute_parallel_downloads(
    download_tasks: list[dict[str, Any]],
    max_threads: int,
) -> tuple[int, int]:
    """Execute multiple file downloads in parallel.

    Args:
        download_tasks: List of download task dictionaries
        max_threads: Maximum number of concurrent threads

    Returns:
        Tuple of (successful_downloads, failed_downloads) counts
    """
    if not download_tasks:
        return 0, 0

    LOGGER.info(
        f"Starting parallel downloads with {max_threads} threads for {len(download_tasks)} files...",
    )

    successful_downloads = 0
    failed_downloads = 0

    with ThreadPoolExecutor(max_workers=max_threads) as executor:
        # Submit all download tasks
        future_to_task = {
            executor.submit(download_file_task, task): task for task in download_tasks
        }

        # Process completed downloads
        for future in as_completed(future_to_task):
            try:
                result = future.result()
                if result:
                    successful_downloads += 1
                else:
                    failed_downloads += 1
            except Exception as e:  # noqa: PERF203
                LOGGER.error(f"Download task failed with exception: {e!s}")
                failed_downloads += 1

    LOGGER.info(
        f"Parallel downloads completed: {successful_downloads} successful, {failed_downloads} failed",
    )
    return successful_downloads, failed_downloads
