"""Photo file operations module.

This module contains utilities for photo file operations including
downloading, hardlink creation, and file existence checking.
"""

___author___ = "Mandar Patil <mandarons@pm.me>"

import contextlib
import json
import os
import shutil
import threading
from datetime import UTC
from typing import Any
from urllib.parse import urlencode

from src import DEFAULT_REQUEST_TIMEOUT_SEC, get_logger, served_size_ledger
from src.photo_path_utils import version_record_id

LOGGER = get_logger()

# Module-level lock to protect thread-safe mutation of photo._versions during retries
_versions_refresh_lock = threading.Lock()

# Consecutive download-URL refresh failures, and how often to escalate them to WARNING.
# Downloads run in parallel, so the counter is guarded by its own lock.
_refresh_failure_lock = threading.Lock()
_consecutive_refresh_failures = 0
_REFRESH_FAILURE_WARN_INTERVAL = 3

# CloudKit fields to request when re-fetching a photo record for fresh download URLs.
# Mirrors the desiredKeys list used by icloudpy's PhotoAlbum._list_query_gen().
_DESIRED_KEYS = [
    "resJPEGFullWidth",
    "resJPEGFullHeight",
    "resJPEGFullFileType",
    "resJPEGFullFingerprint",
    "resJPEGFullRes",
    "resJPEGLargeWidth",
    "resJPEGLargeHeight",
    "resJPEGLargeFileType",
    "resJPEGLargeFingerprint",
    "resJPEGLargeRes",
    "resJPEGMedWidth",
    "resJPEGMedHeight",
    "resJPEGMedFileType",
    "resJPEGMedFingerprint",
    "resJPEGMedRes",
    "resJPEGThumbWidth",
    "resJPEGThumbHeight",
    "resJPEGThumbFileType",
    "resJPEGThumbFingerprint",
    "resJPEGThumbRes",
    "resVidFullWidth",
    "resVidFullHeight",
    "resVidFullFileType",
    "resVidFullFingerprint",
    "resVidFullRes",
    "resVidMedWidth",
    "resVidMedHeight",
    "resVidMedFileType",
    "resVidMedFingerprint",
    "resVidMedRes",
    "resVidSmallWidth",
    "resVidSmallHeight",
    "resVidSmallFileType",
    "resVidSmallFingerprint",
    "resVidSmallRes",
    "resSidecarWidth",
    "resSidecarHeight",
    "resSidecarFileType",
    "resSidecarFingerprint",
    "resSidecarRes",
    "itemType",
    "dataClassType",
    "filenameEnc",
    "originalOrientation",
    "resOriginalWidth",
    "resOriginalHeight",
    "resOriginalFileType",
    "resOriginalFingerprint",
    "resOriginalRes",
    "resOriginalAltWidth",
    "resOriginalAltHeight",
    "resOriginalAltFileType",
    "resOriginalAltFingerprint",
    "resOriginalAltRes",
    "resOriginalVidComplWidth",
    "resOriginalVidComplHeight",
    "resOriginalVidComplFileType",
    "resOriginalVidComplFingerprint",
    "resOriginalVidComplRes",
    "isDeleted",
    "isExpunged",
    "dateExpunged",
    "remappedRef",
    "recordName",
    "recordType",
    "recordChangeTag",
    "masterRef",
    "adjustmentRenderType",
    "assetDate",
    "addedDate",
    "isFavorite",
    "isHidden",
    "orientation",
    "duration",
    "assetSubtype",
    "assetSubtypeV2",
    "assetHDRType",
    "burstFlags",
    "burstFlagsExt",
    "burstId",
    "captionEnc",
    "extendedDescEnc",
    "locationEnc",
    "locationV2Enc",
    "locationLatitude",
    "locationLongitude",
    "adjustmentType",
    "timeZoneOffset",
    "vidComplDurValue",
    "vidComplDurScale",
    "vidComplDispValue",
    "vidComplDispScale",
    "vidComplVisibilityState",
    "customRenderedValue",
    "containerId",
    "itemId",
    "position",
    "isKeyAsset",
    "importedByBundleIdentifierEnc",
    "importedByDisplayNameEnc",
    "importedBy",
]


def _note_refresh_success() -> None:
    """Reset the consecutive refresh-failure streak after a successful refresh."""
    global _consecutive_refresh_failures  # noqa: PLW0603
    with _refresh_failure_lock:
        _consecutive_refresh_failures = 0


def _note_refresh_failure(record_name: str, reason: str) -> None:
    """Record a failed URL refresh, escalating to WARNING once failures repeat.

    URL refresh is the last line of defence before a download is abandoned, so a
    systematically broken refresh path (rather than an occasional miss) should be
    visible without turning on debug logging.  Individual failures stay at DEBUG;
    every ``_REFRESH_FAILURE_WARN_INTERVAL`` consecutive failures emits a WARNING.

    Args:
        record_name: CloudKit recordName of the photo being refreshed
        reason: Human-readable description of why the refresh failed
    """
    global _consecutive_refresh_failures  # noqa: PLW0603
    with _refresh_failure_lock:
        _consecutive_refresh_failures += 1
        failures = _consecutive_refresh_failures

    if failures % _REFRESH_FAILURE_WARN_INTERVAL == 0:
        LOGGER.warning(
            f"Download URL refresh has failed {failures} times in a row - expired-URL (HTTP 410) "
            f"recovery is not working, so affected photos will be reported as failed downloads. "
            f"Most recent failure: {record_name} - {reason}",
        )
    else:
        LOGGER.debug(f"Failed to refresh download URL for {record_name}: {reason}")


def _refresh_photo_download_url(photo, timeout: int = DEFAULT_REQUEST_TIMEOUT_SEC) -> bool:
    """Re-fetch the photo's CloudKit records from iCloud for fresh download URLs.

    iCloud download URLs are signed CDN tokens that expire after ~30–40 minutes.
    When a URL expires (HTTP 410 Gone), clearing ``photo._versions`` alone is
    insufficient because icloudpy re-parses the same stale records which still
    contain the expired URL. This function makes a ``records/lookup`` API call
    for the records that carry renditions -- the ``CPLMaster`` record and, for
    an edited asset, the ``CPLAsset`` record whose ``resJPEGFull*`` fields hold
    the edit's URL -- then updates them in place and clears ``_versions`` so
    the next ``download()`` call uses the fresh URLs.

    The two records have different ``recordName``s (the asset record links to
    the master through ``masterRef``), so looking up only the master leaves the
    ``full`` URL stale and an edited photo never recovers from a 410.

    ``records/lookup`` is used rather than ``records/query`` because ``CPLMaster``
    is not a query-indexable CloudKit type: querying it fails every time with
    ``Type is not marked indexable: CPLMaster (BAD_REQUEST)``. Lookup fetches
    records by name and returns the same ``{"records": [...]}`` shape.

    Args:
        photo: PhotoAsset object from icloudpy
        timeout: HTTP read timeout in seconds for the lookup POST. Without
            one a stalled connection blocks the calling worker forever,
            the same hang the download timeout fixed for transfers.

    Returns:
        True if every record that carries a rendition was refreshed, False
        otherwise.
    """
    try:
        record_name = photo._master_record["recordName"]  # noqa: SLF001
        # The record's own zone. icloudpy gives every asset the photos
        # service, whose zone is always the primary library, so a Shared
        # Library asset looked up there is never found.
        record_zone = photo._master_record.get("zoneID")  # noqa: SLF001
    except (AttributeError, KeyError, TypeError):
        _note_refresh_failure("<unknown>", "photo missing _master_record or recordName")
        return False

    # The edited rendition lives on the asset (``CPLAsset``) record, which has
    # its own ``recordName`` -- CloudKit links it to the master through
    # ``masterRef``, and the two names differ. Refreshing only the master
    # leaves a stale ``full`` URL, so the retry hits 410 again and the photo is
    # reported as a failed download.
    asset_record = getattr(photo, "_asset_record", None)
    asset_name = asset_record.get("recordName") if isinstance(asset_record, dict) else None
    asset_fields = (asset_record.get("fields") or {}) if isinstance(asset_record, dict) else {}
    # Only ask for the asset record when it carries a rendition: an unedited
    # asset's record holds dates and metadata, not download URLs.
    needs_asset = bool(
        asset_name
        and asset_name != record_name
        and any(key.endswith("Res") for key in asset_fields),
    )
    record_names = [record_name]
    if needs_asset:
        record_names.append(asset_name)

    service = getattr(photo, "_service", None)
    if service is None:
        _note_refresh_failure(record_name, "photo missing _service")
        return False

    endpoint = getattr(service, "_service_endpoint", None)
    session = getattr(service, "session", None)
    params = getattr(service, "params", None)
    zone_id = record_zone if isinstance(record_zone, dict) and record_zone else getattr(service, "zone_id", None)

    if not all([endpoint, session, params, zone_id]):
        _note_refresh_failure(record_name, "photo._service missing required attributes")
        return False

    try:
        url = f"{endpoint}/records/lookup?{urlencode(params)}"
        query = {
            "records": [{"recordName": name} for name in record_names],
            "desiredKeys": _DESIRED_KEYS,
            "zoneID": zone_id,
        }
        request = session.post(
            url,
            data=json.dumps(query),
            headers={"Content-type": "text/plain"},
            timeout=timeout,
        )
        response = request.json()
        records = response.get("records", [])

        # A failed lookup is not an HTTP error: CloudKit returns it as a
        # record inside ``records`` carrying the requested recordName and a
        # ``serverErrorCode``/``reason`` in place of ``fields``. Matching on
        # the name alone therefore accepts an error payload as a fresh
        # record -- the refresh reports success, and the retrying download
        # raises KeyError('fields') deep inside icloudpy, which surfaces as an
        # unexplained "Failed to download <path>: 'fields'" and is charged to
        # the download rather than to the refresh.
        #
        # An empty ``fields`` is no better than a missing one: icloudpy builds
        # ``versions`` by testing ``f"{prefix}Res" in fields``, so an empty
        # dict yields no versions at all, ``download()`` returns None, and the
        # caller dereferences ``.raw`` on it. Accepting either shape also
        # discards the still-valid record we already hold, poisoning the asset
        # for the rest of the sync.
        #
        # Failures are collected per record so a master that refreshed is not
        # thrown away because the asset lookup failed for an unedited photo --
        # and, conversely, a stale ``full`` URL never reports success.
        refreshed = {}
        failures = {}
        for rec in records:
            name = rec.get("recordName")
            if name not in record_names:
                continue
            if rec.get("serverErrorCode"):
                failures[name] = (
                    f"CloudKit error {rec['serverErrorCode']}: "
                    f"{rec.get('reason') or 'no reason given'}"
                )
                continue
            if not rec.get("fields"):
                failures[name] = "record came back with no usable fields"
                continue
            refreshed[name] = rec

        if record_name not in refreshed:
            _note_refresh_failure(
                record_name,
                failures.get(record_name, "record not found in iCloud response"),
            )
            return False
        if needs_asset and asset_name is not None and asset_name not in refreshed:
            _note_refresh_failure(
                asset_name,
                failures.get(asset_name, "record not found in iCloud response"),
            )
            return False

        photo._master_record = refreshed[record_name]  # noqa: SLF001
        if asset_name in refreshed:
            photo._asset_record = refreshed[asset_name]  # noqa: SLF001
        with _versions_refresh_lock:
            photo._versions = None  # noqa: SLF001
        LOGGER.debug(f"Refreshed download URL for {record_name}")
        _note_refresh_success()
        return True

    except Exception as e:  # noqa: BLE001
        _note_refresh_failure(record_name, str(e))
        return False


def _ledger_key(photo: Any, file_size: str) -> tuple[str, str] | None:
    """The ledger key for this rendition, or None when the photo has no id.

    Ledger bookkeeping must never fail a transfer that already verified: a
    partial/mock photo object without ``id`` simply gets no exception entry.
    """
    try:
        return version_record_id(photo, file_size), file_size
    except (AttributeError, KeyError, TypeError):
        return None


def check_photo_exists(photo, file_size: str, local_path: str) -> bool:
    """Check if photo exists locally with correct size.

    Args:
        photo: Photo object from iCloudPy
        file_size: File size variant (original, medium, thumb, etc.)
        local_path: Local file path to check

    Returns:
        True if photo exists locally with correct size, False otherwise
    """
    if not (photo and local_path and os.path.isfile(local_path)):
        return False

    local_size = os.path.getsize(local_path)
    remote_size = int(photo.versions[file_size]["size"])

    if local_size == remote_size:
        LOGGER.debug(f"No changes detected. Skipping the file {local_path} ...")
        return True

    # A complete response whose byte count differed from the declared size was
    # kept by the download path. Recognise it here too, or every sync would
    # treat the file as missing and download it again forever. The entry pins
    # both sizes, so a changed declaration or a different file length does not
    # inherit the exception.
    key = _ledger_key(photo, file_size)
    if key is not None and served_size_ledger.matches(*key, remote_size, local_size):
        LOGGER.debug(
            f"No changes detected. Skipping the file {local_path}: it matches the "
            f"accepted {local_size}-byte transfer for a declared {remote_size} bytes.",
        )
        return True

    LOGGER.debug(f"Change detected: local_file_size is {local_size} and remote_file_size is {remote_size}.")
    return False


def create_hardlink(source_path: str, destination_path: str) -> bool:
    """Create a hard link from source to destination.

    Args:
        source_path: Path to existing file to link from
        destination_path: Path where hardlink should be created

    Returns:
        True if hardlink was created successfully, False otherwise
    """
    try:
        # Ensure destination directory exists
        os.makedirs(os.path.dirname(destination_path), exist_ok=True)
        # Create hard link
        os.link(source_path, destination_path)
        LOGGER.info(f"Created hard link: {destination_path} (linked to existing file: {source_path})")
        return True
    except (OSError, FileNotFoundError) as e:
        LOGGER.warning(f"Failed to create hard link {destination_path}: {e!s}")
        return False


def _asset_record_id(photo: Any) -> str | None:
    """The asset record's id when icloudpy carries one, else the master id."""
    record = getattr(photo, "_asset_record", None)
    if isinstance(record, dict) and record.get("recordName"):
        return record["recordName"]
    try:
        return photo.id
    except (AttributeError, KeyError):
        return None


def _note_failure(
    failure: dict | None,
    photo: Any,
    file_size: str,
    path: str,
    reason: str,
    declared: int | None,
    received: int | None,
) -> None:
    """Fill the caller's failure record, if it asked for one."""
    if failure is None:
        return
    failure.update(
        path=path,
        file_size=file_size,
        asset_id=_asset_record_id(photo),
        reason=reason,
        declared_bytes=declared,
        received_bytes=received,
    )


def _header_value(response: Any, name: str) -> str | None:
    """Return a response header as text, or None when absent/unreadable."""
    try:
        value = response.headers.get(name)
    except AttributeError:  # pragma: no cover - a response without headers
        return None
    return value if isinstance(value, str) else None


def _content_length(response: Any) -> int | None:
    """Return the response's own Content-Length, or None when it does not say."""
    value = _header_value(response, "Content-Length")
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _transfer_is_complete(response: Any, written: int) -> bool:
    """Whether a size-mismatching body is nonetheless a complete transfer.

    iCloud's declared size can be stale for a ``full`` rendition whose signed
    URL serves a different encoding. Accept that body only when the response
    is a success, is not content-encoded (so the bytes on disk are the bytes
    Content-Length describes), and its own Content-Length equals what was
    written. Anything else stays a failure rather than risking a partial file
    or an error page being recorded as the photo.
    """
    status = getattr(response, "status_code", None)
    if isinstance(status, int) and status >= 400:
        return False
    encoding = (_header_value(response, "Content-Encoding") or "").lower()
    if encoding not in ("", "identity"):
        return False
    served = _content_length(response)
    return served is not None and served == written


def _file_time(photo: Any, file_size: str) -> float:
    """The photo's added date, or for an edit when the photo was last changed.

    An edit can take its original's name, so it needs another time than the
    original had, or a program watching the folder may miss that it changed.
    """
    if file_size == "full":
        record = getattr(photo, "_asset_record", None)
        changed = (record.get("modified") or {}).get("timestamp") if isinstance(record, dict) else None
        if changed:
            return changed / 1000
    # iCloudPy returns added_date as an aware UTC datetime; replace() is a
    # safe no-op here because tzinfo is already UTC. If it ever returns a
    # naive datetime, replace(tzinfo=utc) correctly treats it as UTC.
    return photo.added_date.replace(tzinfo=UTC).timestamp()


def _finalize_download(photo: Any, file_size: str, partial: str, destination_path: str) -> None:
    """Move a verified transfer into place and set its file time."""
    os.replace(partial, destination_path)
    modified_time = _file_time(photo, file_size)
    os.utime(destination_path, (modified_time, modified_time))


def download_photo_from_server(
    photo,
    file_size: str,
    destination_path: str,
    max_retries: int = 1,
    timeout: int = DEFAULT_REQUEST_TIMEOUT_SEC,
    failure: dict | None = None,
) -> bool:
    """Download photo from iCloud server to local path.

    This function implements automatic retry logic for HTTP 410 (Gone) errors,
    which occur when iCloud download URLs expire. When a 410 error is detected,
    the function re-fetches the photo's master record from iCloud to obtain
    fresh download URLs, then retries the download.

    Args:
        photo: Photo object from iCloudPy
        file_size: File size variant (original, medium, thumb, etc.)
        destination_path: Local path where photo should be saved
        max_retries: Maximum number of retries on 410 errors (default: 1)
        timeout: HTTP read timeout in seconds. Without one a stalled CDN
            connection blocks the worker thread forever.
        failure: Optional dict filled with the failure's asset id, reason and
            declared/received byte counts when the transfer cannot be used.

    Returns:
        True if download was successful, False otherwise
    """
    if not (photo and file_size and destination_path):
        return False

    LOGGER.info(f"Downloading {destination_path} ...")

    max_retries = max(0, max_retries)  # Clamp to minimum 0 for predictable behavior
    attempt = 0
    max_attempts = max_retries + 1  # Initial attempt + retries

    # Download beside the target and move it into place only once it is
    # complete. Writing straight to destination_path left a failed transfer's
    # partial file where the real photo belongs, where anything reading the
    # library (an Immich external library, a backup) takes it for the photo,
    # and it also destroyed the previous good copy before the new one existed.
    # A partial stranded by a killed process is untracked, so obsolete-file
    # cleanup removes it.
    partial = f"{destination_path}.part"

    while attempt < max_attempts:  # noqa: PERF203
        try:
            download = photo.download(file_size, timeout=timeout)
            with open(partial, "wb") as file_out:
                shutil.copyfileobj(download.raw, file_out)

            # iCloud declares every version's size, and photo_exists already
            # treats a mismatch as "not this file". Check it here too, so a
            # body that is short or is not the photo at all (an error page)
            # fails now instead of being recorded as downloaded.
            expected = _declared_size(photo, file_size)
            written = os.path.getsize(partial)
            if expected is not None and written != expected:
                # The declared size can be stale for a ``full`` rendition
                # whose signed URL serves a different encoding. A success
                # response that carried exactly its own Content-Length is a
                # complete transfer, so keep it rather than downloading it
                # again on every sync; anything less complete stays a failure.
                if _transfer_is_complete(download, written):
                    _finalize_download(photo, file_size, partial, destination_path)
                    key = _ledger_key(photo, file_size)
                    if key is not None:
                        served_size_ledger.record(*key, expected, written)
                    LOGGER.warning(
                        f"Accepted {destination_path}: iCloud declares {expected} bytes, "
                        f"but the served response is a complete {written}-byte transfer.",
                    )
                    return True
                _discard(partial)
                _note_failure(
                    failure, photo, file_size, destination_path, "size_mismatch", expected, written,
                )
                if failure is None:
                    LOGGER.error(
                        f"Incomplete download of {destination_path}: got {written} of {expected} bytes. "
                        "Will retry on the next sync.",
                    )
                return False
            _finalize_download(photo, file_size, partial, destination_path)
            # The declared size matches again: drop any acceptance exception
            # recorded for this rendition so it cannot outlive its cause.
            key = _ledger_key(photo, file_size)
            if key is not None:
                served_size_ledger.forget(*key)

            return True

        except Exception as e:  # noqa: PERF203
            _discard(partial)
            # Enhanced error logging with file path context
            # This catches all exceptions including iCloudPy errors like ObjectNotFoundException
            error_msg = str(e)

            # Check for HTTP 410 Gone error - download URL has expired
            # The iCloudPy library raises exceptions with "Gone (410)" in the message
            # when the download URL has expired (typically after 30-40 minutes)
            if "Gone (410)" in error_msg:
                attempt += 1
                if attempt < max_attempts:
                    LOGGER.warning(
                        f"Download URL expired (410) for {destination_path}. "
                        f"Refreshing URL and retrying (attempt {attempt}/{max_attempts})...",
                    )
                    # Re-fetch the master record from iCloud to obtain fresh download URLs.
                    # Simply clearing _versions is insufficient because icloudpy re-parses
                    # the same stale _master_record which still contains the expired URL.
                    _refresh_photo_download_url(photo, timeout=timeout)
                    continue
                else:
                    _note_failure(
                        failure,
                        photo,
                        file_size,
                        destination_path,
                        "gone_410",
                        _declared_size(photo, file_size),
                        None,
                    )
                    LOGGER.error(
                        f"Failed to download {destination_path} after {max_retries} retries: {error_msg}",
                    )
                    return False

            # Handle other errors
            reason = "not_found" if "ObjectNotFoundException" in error_msg or "NOT_FOUND" in error_msg else "download_error"
            _note_failure(
                failure,
                photo,
                file_size,
                destination_path,
                reason,
                _declared_size(photo, file_size),
                None,
            )
            if reason == "not_found":
                LOGGER.error(f"Photo not found in iCloud Photos - {destination_path}: {error_msg}")
            else:
                LOGGER.error(f"Failed to download {destination_path}: {error_msg}")
            return False

    # This line should never be reached due to the logic above, but is kept as defensive programming
    return False  # pragma: no cover


def _declared_size(photo, file_size: str) -> int | None:
    """The size iCloud declares for this version, or None if it does not say."""
    try:
        return int(photo.versions[file_size]["size"])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _discard(path: str) -> None:
    """Remove a partial download if one was written."""
    with contextlib.suppress(FileNotFoundError):
        os.remove(path)


def rename_legacy_file_if_exists(old_path: str, new_path: str) -> None:
    """Rename legacy file format to new format if it exists.

    Args:
        old_path: Path to legacy file format
        new_path: Path to new file format
    """
    if os.path.isfile(old_path):
        os.rename(old_path, new_path)
