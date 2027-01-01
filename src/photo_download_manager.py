"""Photo download task management module.

This module contains utilities for managing photo download tasks
and parallel execution during photo synchronization.
"""

___author___ = "Mandar Patil <mandarons@pm.me>"

import contextlib
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock

from src import DEFAULT_REQUEST_TIMEOUT_SEC, config_parser, get_logger
from src.download_report import get_download_report
from src.hardlink_registry import HardlinkRegistry
from src.immich_hearts import LISTING
from src.photo_file_utils import create_hardlink, download_photo_from_server
from src.photo_path_utils import (
    _LIVE_VIDEO_SIZES,
    create_folder_path_if_needed,
    generate_photo_filename_with_metadata,
    get_default_filename_format,
    get_file_format,
    normalize_file_path,
    photo_has_edit,
    rename_legacy_file_if_exists,
    version_record_id,
)
from src.shared_albums import photo_index

LOGGER = get_logger()

# Thread-safe lock for file set operations
files_lock = Lock()

# ``photos.filters.fallback_to_original``: download ``original`` when an
# asset has no copy of a requested size. ``sync_photos`` sets this once per
# run from the parsed filters.
_FALLBACK_TO_ORIGINAL = False


def set_fallback_to_original(value: bool) -> None:
    """Set whether an absent requested size falls back to ``original``."""
    global _FALLBACK_TO_ORIGINAL
    _FALLBACK_TO_ORIGINAL = bool(value)


def _size_present(photo, file_size: str, versions: dict) -> bool:
    """Whether ``file_size`` can be downloaded as itself.

    A ``full`` that only the master record carries is Apple's display
    rendition for a format iCloud does not render natively, not an edit (see
    ``photo_path_utils.photo_has_edit``), so it counts as absent here too.
    """
    if file_size not in versions:
        return False
    return file_size != "full" or photo_has_edit(photo)


def would_fall_back_to_original(photo, file_size: str) -> bool:
    """Whether ``collect_download_task`` would download ``original`` instead.

    The album orchestrator uses this to claim the substitution once per photo:
    with two requested sizes a photo lacks (e.g. ``[adjusted, alternative]``),
    both would otherwise resolve to the same ``original`` path and race.
    """
    if not _FALLBACK_TO_ORIGINAL:
        return False
    if file_size == "original" or file_size.startswith("live_video_"):
        return False
    versions = photo.versions
    return not _size_present(photo, file_size, versions) and "original" in versions


class DownloadTaskInfo:
    """Information about a photo download task."""

    def __init__(
        self,
        photo,
        file_size: str,
        photo_path: str,
        hardlink_source: str | None = None,
        hardlink_registry: HardlinkRegistry | None = None,
        timeout: int = DEFAULT_REQUEST_TIMEOUT_SEC,
    ):
        """Initialize download task info.

        Args:
            photo: Photo object from iCloudPy
            file_size: File size variant (original, medium, thumb, etc.)
            photo_path: Target path for photo download
            hardlink_source: Path to existing file for hardlink creation
            hardlink_registry: Registry for tracking downloaded files
            timeout: HTTP read timeout for the download, in seconds
        """
        self.photo = photo
        self.file_size = file_size
        self.photo_path = photo_path
        self.hardlink_source = hardlink_source
        self.hardlink_registry = hardlink_registry
        self.timeout = timeout
        # Filled by download_photo_from_server when the transfer is unusable,
        # and reported once the task finishes.
        self.failure: dict = {}
        # Paths the run owns, granted only after a verified write (or hardlink).
        self.files: set[str] | None = None
        # The photo index recorder of the pass that queued this task, and the
        # library it was queued for. The file is indexed only once it is written.
        self.recorder = photo_index.current()
        self.library = self.recorder.library if self.recorder else None


def get_max_threads_for_download(config) -> int:
    """Get maximum number of threads for parallel downloads.

    Args:
        config: Configuration dictionary

    Returns:
        Maximum number of threads to use for downloads
    """
    return config_parser.get_app_max_threads(config)


def _move_master_named_edit(photo, file_size: str, folder: str, path: str) -> None:
    """Move an edit left under its old, master-record name onto ``path``.

    An edit was named after the master record until each copy's edit got
    its own record's ID (see ``version_record_id``); moving the file saves
    downloading it again. Only when its size says it is this version:
    copies of one photo shared that name, so the file there is whichever
    copy's edit was written last.
    """
    if version_record_id(photo, file_size) == photo.id or os.path.isfile(path):
        return
    master_named = normalize_file_path(
        os.path.join(folder, generate_photo_filename_with_metadata(photo, file_size, record_id=photo.id)),
    )
    expected_size = (photo.versions.get(file_size) or {}).get("size")
    try:
        master_named_size = os.path.getsize(master_named) if os.path.isfile(master_named) else None
    except OSError:  # pragma: no cover - raced away between the two calls
        master_named_size = None
    if master_named != path and expected_size is not None and master_named_size == expected_size:
        rename_legacy_file_if_exists(master_named, path)


def generate_photo_path(photo, file_size: str, destination_path: str, folder_format: str | None) -> str:
    """Generate full file path for photo with legacy file renaming.

    This function combines path generation, folder creation, and legacy
    file renaming into a single operation to maintain backward compatibility.

    Args:
        photo: Photo object from iCloudPy
        file_size: File size variant (original, medium, thumb, etc.)
        destination_path: Base destination path
        folder_format: strftime format string for folder creation

    Returns:
        Normalized full path where photo should be saved
    """
    # Generate filename with metadata
    filename_with_metadata = generate_photo_filename_with_metadata(photo, file_size)

    # Create folder path if needed
    final_destination = create_folder_path_if_needed(
        destination_path, folder_format, photo,
    )

    # Generate paths for legacy file format handling
    filename = photo.filename
    name, extension = filename.rsplit(".", 1) if "." in filename else [filename, ""]

    # Legacy file paths that need to be renamed
    file_path = os.path.join(destination_path, filename)
    file_size_path = os.path.join(
        destination_path,
        (f"{'__'.join([name, file_size])}" if extension == "" else f"{'__'.join([name, file_size])}.{extension}"),
    )

    # Final path with normalization
    final_file_path = os.path.join(final_destination, filename_with_metadata)
    normalized_path = normalize_file_path(final_file_path)

    # The path the still legitimately occupies under the active naming
    # scheme. Every legacy rename below moves a file onto *this* variant's
    # path, and os.rename replaces its target -- so a rename starting from
    # the still destroys the still and whatever stood at the target. Without
    # folder_format the destination and the photo's folder are the same
    # directory, which makes the flat "legacy" paths below identical to the
    # still's current one.
    still_path = normalize_file_path(
        os.path.join(
            final_destination,
            generate_photo_filename_with_metadata(photo, "original"),
        ),
    )
    _moves_the_still = file_size in _LIVE_VIDEO_SIZES

    # Rename legacy files if they exist
    if not (_moves_the_still and file_path == still_path):
        rename_legacy_file_if_exists(file_path, normalized_path)
    if not (_moves_the_still and file_size_path == still_path):
        rename_legacy_file_if_exists(file_size_path, normalized_path)

    # Self-heal the earlier .HEIC mislabeling of Live Photo videos: an older
    # version wrote the paired video with the still's extension. Rename that
    # file to the corrected path instead of re-downloading it (which would also
    # leave the broken duplicate behind).
    if file_size in _LIVE_VIDEO_SIZES and extension:
        root, _ = os.path.splitext(filename_with_metadata)
        legacy_mislabeled = normalize_file_path(
            os.path.join(final_destination, f"{root}.{extension}"),
        )
        # Under a naming scheme that keeps the photo's own filename, ``root``
        # is the still's stem, so the candidate above IS the still's correct
        # path -- renaming it would move the still onto the video's path and,
        # because os.rename replaces its target, destroy the video too. The
        # mislabeled file this heals only exists under a scheme that encodes
        # the variant in the name, where the two paths cannot coincide.
        # Confirm the candidate really is the paired video before moving it.
        # os.rename replaces its target, so an unverified rename destroys two
        # files at once and logs nothing. CloudKit already reports how long
        # the video should be, so this costs a stat and no extra I/O: a file
        # of some other length is not the video, whatever it is named.
        expected_size = (photo.versions.get(file_size) or {}).get("size")
        try:
            candidate_size = (
                os.path.getsize(legacy_mislabeled)
                if os.path.isfile(legacy_mislabeled)
                else None
            )
        except OSError:  # pragma: no cover - raced away between the two calls
            candidate_size = None
        if (
            legacy_mislabeled not in (normalized_path, still_path)
            and expected_size is not None
            and candidate_size == expected_size
        ):
            rename_legacy_file_if_exists(legacy_mislabeled, normalized_path)

    _move_master_named_edit(photo, file_size, final_destination, normalized_path)

    # Handle existing file with different normalization
    if os.path.isfile(final_file_path) and final_file_path != normalized_path:
        rename_legacy_file_if_exists(final_file_path, normalized_path)

    return normalized_path


def _register_existing_source(
    hardlink_registry: HardlinkRegistry | None,
    photo,
    file_size: str,
    photo_path: str,
) -> None:
    """Offer an already-present file as a hardlink source for later albums.

    The registry's other writer is ``execute_download_task``, which records
    only the transfers this process made. Without this, a run over an existing
    backup finds every "All Photos" file already on disk, registers nothing,
    and downloads each album photo again instead of linking to the copy that
    is right there. Registration is best-effort: bookkeeping must never turn a
    verified skip into a failure, so an unusable id is logged and ignored.

    Args:
        hardlink_registry: Registry to seed, or None when hardlinks are off
        photo: Photo object from iCloudPy
        file_size: File size variant (original, medium, thumb, etc.)
        photo_path: Existing file that holds this version's bytes
    """
    if hardlink_registry is None:
        return
    try:
        photo_key = version_record_id(photo, file_size)
    except Exception as e:  # noqa: BLE001 - a skip must not fail on naming
        LOGGER.debug(
            f"Not offering {photo_path} as a hardlink source: {type(e).__name__}: {e!s}",
        )
        return
    # First writer wins: "All Photos" is synced before the albums and is the
    # designated reference, so an album's own existing copy must not displace
    # it. The registry outlives every album pass in the run.
    if hardlink_registry.get_existing_path(photo_key, file_size) is None:
        hardlink_registry.register_photo_path(photo_key, file_size, photo_path)


def _note_heart(photo, file_size: str, path: str) -> None:
    """Tell the Immich hearts step where this photo is kept, when that is on."""
    seen = LISTING.get()
    if seen is not None:
        seen.add(photo, file_size, path)


def _adopted(photo, file_size: str, destination_path: str, folder_format: str | None, files) -> bool:
    """True when another tool's copy of this version was found and tracked."""
    from src.photo_adopt import ADOPTER, expected_path
    from src.photo_file_utils import check_photo_exists

    adopter = ADOPTER.get()
    if adopter is None:
        return False
    if check_photo_exists(photo, file_size, expected_path(photo, file_size, destination_path, folder_format)):
        return False
    lock = files_lock if files is not None else contextlib.nullcontext()
    with lock:
        found = adopter.find(photo, file_size, destination_path, folder_format, claimed=files)
        if found is None:
            return False
        if files is not None:
            files.add(found)
    adopter.adopted += 1
    _note_heart(photo, file_size, found)
    LOGGER.debug(f"Already backed up by {adopter.source}: {found}")
    return True


def collect_download_task(
    photo,
    file_size: str,
    destination_path: str,
    files: set[str] | None,
    folder_format: str | None,
    hardlink_registry: HardlinkRegistry | None,
    claimed_paths: set[str] | None = None,
) -> DownloadTaskInfo | None:
    """Collect photo info for parallel download without immediately downloading.

    Args:
        photo: Photo object from iCloudPy
        file_size: File size variant (original, medium, thumb, etc.)
        destination_path: Base destination path
        files: Set of paths the run owns; a task's path is added there only
            after its write succeeds (or when an existing file is verified)
        folder_format: strftime format string for folder creation
        hardlink_registry: Registry for tracking downloaded files
        claimed_paths: Set of paths already queued earlier in this album pass.
            Used only to route an in-flight collision to the suffix name; the
            path is not treated as owned until the transfer verifies.

    Returns:
        DownloadTaskInfo if photo needs to be processed, None if skipped
    """
    # Check if file size exists on server. With ``fallback_to_original`` on, an
    # absent size downloads the original instead of skipping -- that is what
    # makes ``[adjusted]`` mean "the edit, or the untouched original if the
    # photo was never edited".
    #
    # ``full`` only counts as present when the asset record carries the edit
    # (see ``photo_has_edit``): a master-carried ``full`` is Apple's display
    # rendition for a format it does not render natively, and treating it as
    # an edit would hide a PNG/RAW original behind ``.original.bak``.
    #
    # ``live_video_*`` never falls back: those versions are QuickTime movies,
    # and writing the still image's bytes under a ``.mov`` name would be
    # corrupt data rather than a substitute.
    versions = photo.versions
    if not _size_present(photo, file_size, versions):
        if would_fall_back_to_original(photo, file_size):
            LOGGER.debug(
                f"File size {file_size} not found on server for {photo.filename}. "
                "Downloading original instead.",
            )
            file_size = "original"
        else:
            photo_path = generate_photo_path(photo, file_size, destination_path, folder_format)
            # A missing live_video_* version just means this isn't a Live Photo --
            # expected for most assets, so log at DEBUG to avoid warning-spam when
            # live_video_original is in file_sizes. Other sizes warn as before.
            msg = f"File size {file_size} not found on server. Skipping the photo {photo_path} ..."
            if file_size.startswith("live_video_"):
                LOGGER.debug(msg)
            else:
                LOGGER.warning(msg)
            return None

    # A tree adopted from another tool (``photos.adopt``): if the photo is
    # missing where this app would put it but is there under the old tool's
    # name, track that file and stop. Checked before ``generate_photo_path``,
    # which creates the dated folder and would leave an empty one behind.
    if _adopted(photo, file_size, destination_path, folder_format, files):
        return None

    # Generate photo path
    photo_path = generate_photo_path(photo, file_size, destination_path, folder_format)

    # Check if photo already exists with correct size
    from src.photo_file_utils import check_photo_exists

    if check_photo_exists(photo, file_size, photo_path):
        _note_heart(photo, file_size, photo_path)
        _own(photo, file_size, photo_path, files, photo_index.current())
        _register_existing_source(hardlink_registry, photo, file_size, photo_path)
        return None

    # Filename-collision fallback (``simple`` mode only): a plain
    # ``IMG_1234.HEIC`` path may already be claimed by a DIFFERENT iCloud
    # photo that happens to share the human filename. Two collision sources:
    #
    #   1. On-disk collision: ``check_photo_exists`` returned False but the
    #      path is occupied -- size mismatch with a photo from a prior sync.
    #   2. In-flight collision: an earlier call in this same album pass
    #      already queued this plain path. Without this check the later
    #      parallel download silently overwrites the earlier one and we lose
    #      data. ``claimed_paths`` is separate from ``files``: a queued path is
    #      not owned until its transfer verifies, so a failed download cannot
    #      shelter a file that was never written from obsolete cleanup.
    #      Collection runs sequentially, so a plain membership test is enough.
    #
    # In either case we route this photo to the metadata-suffix filename so
    # both files coexist and both round-trip stably on future syncs. We use
    # the ``get_default_filename_format()`` accessor (rather than importing
    # the module-level constant) so ``set_default_filename_format`` updates
    # are observed live on every call.
    # Non-unique naming (simple mode, or a photos.file_format template that may
    # omit a unique component) can collide; the metadata format cannot.
    is_non_unique = get_default_filename_format() == "simple" or get_file_format() is not None
    in_flight_collision = False
    if is_non_unique and claimed_paths is not None:
        in_flight_collision = photo_path in claimed_paths
    if is_non_unique and (os.path.isfile(photo_path) or in_flight_collision):
        # Protect the file we are stepping around. This branch exists to
        # "preserve both photos", but obsolete-file cleanup deletes anything
        # absent from ``files`` -- so without this the run writes the suffix
        # copy and then deletes the very file it just refused to overwrite.
        # On a library with many repeated filenames that is not a rare edge
        # case: it deletes a large share of the library every sync, and the
        # next sync re-downloads it, because freeing the plain path changes
        # the collision outcome. Only an on-disk collision needs this; an
        # in-flight one means this run already claimed the path.
        if files is not None and os.path.isfile(photo_path):
            with files_lock:
                files.add(photo_path)
        suffix_folder = create_folder_path_if_needed(
            destination_path, folder_format, photo,
        )
        suffix_basename = generate_photo_filename_with_metadata(
            photo, file_size, "metadata",
        )
        photo_path = normalize_file_path(os.path.join(suffix_folder, suffix_basename))
        LOGGER.info(
            f"Filename collision for {photo.filename} (id={photo.id}); "
            f"using suffix path {photo_path} to preserve both photos.",
        )
        if check_photo_exists(photo, file_size, photo_path):
            _note_heart(photo, file_size, photo_path)
            _own(photo, file_size, photo_path, files, photo_index.current())
            # The suffix path holds this photo's bytes too, so it is a valid
            # source for the later albums that reference the same asset.
            _register_existing_source(hardlink_registry, photo, file_size, photo_path)
            return None

    if claimed_paths is not None:
        claimed_paths.add(photo_path)

    # Check for existing hardlink source
    hardlink_source = None
    if hardlink_registry is not None:
        hardlink_source = hardlink_registry.get_existing_path(version_record_id(photo, file_size), file_size)

    task = DownloadTaskInfo(
        photo=photo,
        file_size=file_size,
        photo_path=photo_path,
        hardlink_source=hardlink_source,
        hardlink_registry=hardlink_registry,
    )
    _note_heart(photo, file_size, photo_path)
    # Bound here, granted only when execute_download_task's write verifies.
    task.files = files
    return task


def _own(photo, file_size: str, path: str, files: set[str] | None, recorder=None, library: str | None = None) -> None:
    """The run owns a verified file: keep it from obsolete cleanup, and index it when Shared Albums is on."""
    if recorder is not None:
        recorder.record(photo, file_size, path, library)
    if files is not None:
        with files_lock:
            files.add(path)


def _claim_owned(task_info: DownloadTaskInfo) -> None:
    """Record the task's path as owned once its write (or hardlink) succeeded."""
    _own(
        task_info.photo,
        task_info.file_size,
        task_info.photo_path,
        task_info.files,
        task_info.recorder,
        task_info.library,
    )


def execute_download_task(task_info: DownloadTaskInfo) -> bool:
    """Download a single photo or create hardlink as part of parallel execution.

    Args:
        task_info: Download task information

    Returns:
        True if task completed successfully, False otherwise
    """
    LOGGER.debug(f"[Thread] Starting processing of {task_info.photo_path}")

    try:
        # Try hardlink first if source exists
        if task_info.hardlink_source:
            if create_hardlink(task_info.hardlink_source, task_info.photo_path):
                _claim_owned(task_info)
                LOGGER.debug(f"[Thread] Created hardlink for {task_info.photo_path}")
                return True
            else:
                # Fallback to download if hard link creation fails
                LOGGER.warning(
                    f"Hard link creation failed, downloading {task_info.photo_path} instead",
                )

        # Download the photo
        result = download_photo_from_server(
            task_info.photo,
            task_info.file_size,
            task_info.photo_path,
            timeout=task_info.timeout,
            failure=task_info.failure,
        )
        if result:
            _claim_owned(task_info)
        else:
            if task_info.recorder is not None:
                task_info.recorder.note_failure()
            if task_info.failure:
                get_download_report().record(task_info.failure)

        if result and task_info.hardlink_registry is not None:
            # Register for future hard links if enabled
            task_info.hardlink_registry.register_photo_path(
                version_record_id(task_info.photo, task_info.file_size),
                task_info.file_size,
                task_info.photo_path,
            )
            LOGGER.debug(f"[Thread] Completed download of {task_info.photo_path}")

        return result

    except Exception as e:
        LOGGER.error(f"[Thread] Failed to process {task_info.photo_path}: {e!s}")
        if task_info.recorder is not None:
            task_info.recorder.note_failure()
        return False


def execute_parallel_downloads(
    download_tasks: list[DownloadTaskInfo], config,
) -> tuple[int, int]:
    """Execute download tasks in parallel using thread pool.

    Args:
        download_tasks: List of download tasks to execute
        config: Configuration dictionary for thread settings

    Returns:
        Tuple of (successful_downloads, failed_downloads)
    """
    if not download_tasks:
        return 0, 0

    max_threads = get_max_threads_for_download(config)

    # Resolved once here rather than per task: without it a stalled CDN
    # connection blocks its worker thread for the life of the process.
    timeout = config_parser.get_photos_request_timeout(config)
    for task in download_tasks:
        task.timeout = timeout

    # Count hardlink tasks vs download tasks for logging
    hardlink_tasks = sum(1 for task in download_tasks if task.hardlink_source)
    download_only_tasks = len(download_tasks) - hardlink_tasks

    if hardlink_tasks > 0:
        LOGGER.info(
            f"Starting parallel processing with {max_threads} threads: "
            f"{hardlink_tasks} hard links, {download_only_tasks} downloads...",
        )
    else:
        LOGGER.info(
            f"Starting parallel photo downloads with {max_threads} threads for {len(download_tasks)} photos...",
        )

    successful_downloads = 0
    failed_downloads = 0

    with ThreadPoolExecutor(max_workers=max_threads) as executor:
        # Submit all download tasks
        future_to_task = {
            executor.submit(execute_download_task, task): task
            for task in download_tasks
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
                LOGGER.error(f"Unexpected error during photo download: {e!s}")
                failed_downloads += 1

    LOGGER.info(
        f"Photo processing complete: {successful_downloads} successful, {failed_downloads} failed",
    )
    return successful_downloads, failed_downloads
