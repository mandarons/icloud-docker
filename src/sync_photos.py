"""Sync photos module.

This module provides the main photo synchronization functionality,
orchestrating the downloading of photos from iCloud to local storage.
"""

___author___ = "Mandar Patil <mandarons@pm.me>"

import os

import requests
from icloudpy import exceptions

from src import accounts, config_parser, configure_icloudpy_logging, get_logger, recycle_bin
from src.album_sync_orchestrator import sync_album_photos
from src.download_report import log_download_summary, reset_download_report
from src.hardlink_registry import create_hardlink_registry
from src.photo_cleanup_utils import remove_obsolete_files
from src.photo_path_utils import version_record_id
from src.shared_albums import SHARED_ALBUMS_FOLDER, photo_index

# Configure icloudpy logging immediately after import
configure_icloudpy_logging()

LOGGER = get_logger()


# Legacy functions preserved for backward compatibility with existing tests
# These functions are now implemented using the new modular architecture


def get_max_threads(config):
    """Get maximum number of threads for parallel downloads.

    Legacy function - now delegates to config_parser.

    Args:
        config: Configuration dictionary

    Returns:
        Maximum number of threads to use for downloads
    """
    return config_parser.get_app_max_threads(config)


def get_name_and_extension(photo, file_size):
    """Extract filename and extension.

    Legacy function - now delegates to photo_path_utils.

    Args:
        photo: Photo object from iCloudPy
        file_size: File size variant

    Returns:
        Tuple of (name, extension)
    """
    from src.photo_path_utils import get_photo_name_and_extension

    return get_photo_name_and_extension(photo, file_size)


def photo_wanted(photo, extensions):
    """Check if photo is wanted based on extension.

    Legacy function - now delegates to photo_filter_utils.

    Args:
        photo: Photo object from iCloudPy
        extensions: List of allowed extensions

    Returns:
        True if photo should be synced, False otherwise
    """
    from src.photo_filter_utils import is_photo_wanted

    return is_photo_wanted(photo, extensions)


def generate_file_name(photo, file_size, destination_path, folder_format):
    """Generate full path to file.

    Legacy function - now delegates to photo_download_manager.

    Args:
        photo: Photo object from iCloudPy
        file_size: File size variant
        destination_path: Base destination path
        folder_format: Folder format string

    Returns:
        Full file path
    """
    from src.photo_download_manager import generate_photo_path

    return generate_photo_path(photo, file_size, destination_path, folder_format)


def photo_exists(photo, file_size, local_path):
    """Check if photo exist locally.

    Legacy function - now delegates to photo_file_utils.

    Args:
        photo: Photo object from iCloudPy
        file_size: File size variant
        local_path: Local file path to check

    Returns:
        True if photo exists with correct size, False otherwise
    """
    from src.photo_file_utils import check_photo_exists

    return check_photo_exists(photo, file_size, local_path)


def create_hardlink(source_path, destination_path):
    """Create a hard link from source to destination.

    Legacy function - now delegates to photo_file_utils.

    Args:
        source_path: Path to source file
        destination_path: Path for new hardlink

    Returns:
        True if successful, False otherwise
    """
    from src.photo_file_utils import create_hardlink as create_hardlink_impl

    return create_hardlink_impl(source_path, destination_path)


def download_photo(photo, file_size, destination_path):
    """Download photo from server.

    Legacy function - now delegates to photo_file_utils.

    Args:
        photo: Photo object from iCloudPy
        file_size: File size variant
        destination_path: Where to save the photo

    Returns:
        True if successful, False otherwise
    """
    from src.photo_file_utils import download_photo_from_server

    return download_photo_from_server(photo, file_size, destination_path)


def process_photo(photo, file_size, destination_path, files, folder_format, hardlink_registry=None):
    """Process photo details (legacy function for backward compatibility).

    Args:
        photo: Photo object from iCloudPy
        file_size: File size variant
        destination_path: Base destination path
        files: Set to track downloaded files
        folder_format: Folder format string
        hardlink_registry: Registry for hardlinks (legacy dict format)

    Returns:
        True if photo was processed successfully, False otherwise
    """
    from src.photo_download_manager import collect_download_task, execute_download_task

    # Convert legacy hardlink registry dict to new registry format if needed
    converted_registry = None
    if hardlink_registry is not None:
        from src.hardlink_registry import HardlinkRegistry

        converted_registry = HardlinkRegistry()
        for key, path in hardlink_registry.items():
            # Legacy format: photo_id_file_size -> path
            if "_" in key:
                parts = key.rsplit("_", 1)
                if len(parts) == 2:
                    photo_id, file_sz = parts
                    converted_registry.register_photo_path(photo_id, file_sz, path)

    # Collect download task
    task_info = collect_download_task(
        photo,
        file_size,
        destination_path,
        files,
        folder_format,
        converted_registry,
    )

    if task_info is None:
        return False

    # Execute task
    result = execute_download_task(task_info)

    # Update legacy registry if provided
    if result and hardlink_registry is not None:
        photo_key = f"{version_record_id(photo, file_size)}_{file_size}"
        hardlink_registry[photo_key] = task_info.photo_path

    return result


def collect_photo_for_download(photo, file_size, destination_path, files, folder_format, hardlink_registry=None):
    """Collect photo info for parallel download without immediately downloading.

    Legacy function - now delegates to photo_download_manager.

    Args:
        photo: Photo object from iCloudPy
        file_size: File size variant
        destination_path: Base destination path
        files: Set to track downloaded files
        folder_format: Folder format string
        hardlink_registry: Registry for hardlinks (legacy dict format)

    Returns:
        Download task info or None
    """
    from src.photo_download_manager import collect_download_task

    # Convert legacy hardlink registry dict to new registry format if needed
    converted_registry = None
    if hardlink_registry is not None:
        from src.hardlink_registry import HardlinkRegistry

        converted_registry = HardlinkRegistry()
        for key, path in hardlink_registry.items():
            if "_" in key:
                parts = key.rsplit("_", 1)
                if len(parts) == 2:
                    photo_id, file_sz = parts
                    converted_registry.register_photo_path(photo_id, file_sz, path)

    task_info = collect_download_task(
        photo,
        file_size,
        destination_path,
        files,
        folder_format,
        converted_registry,
    )

    if task_info is None:
        return None

    # Convert back to legacy format for compatibility
    return {
        "photo": task_info.photo,
        "file_size": task_info.file_size,
        "photo_path": task_info.photo_path,
        "hardlink_source": task_info.hardlink_source,
        "hardlink_registry": hardlink_registry,
    }


def download_photo_task(download_info):
    """Download a single photo or create hardlink as part of parallel execution.

    Legacy function - maintains original implementation for backward compatibility.

    Args:
        download_info: Dictionary with download task information

    Returns:
        True if successful, False otherwise
    """
    photo = download_info["photo"]
    file_size = download_info["file_size"]
    photo_path = download_info["photo_path"]
    hardlink_source = download_info.get("hardlink_source")
    hardlink_registry = download_info.get("hardlink_registry")

    LOGGER.debug(f"[Thread] Starting processing of {photo_path}")

    try:
        # Try hardlink first if source exists
        if hardlink_source:
            if create_hardlink(hardlink_source, photo_path):
                LOGGER.debug(f"[Thread] Created hardlink for {photo_path}")
                return True
            else:
                # Fallback to download if hard link creation fails
                LOGGER.warning(f"Hard link creation failed, downloading {photo_path} instead")

        # Download the photo - this maintains the original function call for test compatibility
        result = download_photo(photo, file_size, photo_path)
        if result:
            # Register for future hard links if enabled
            if hardlink_registry is not None:
                photo_key = f"{version_record_id(photo, file_size)}_{file_size}"
                hardlink_registry[photo_key] = photo_path
            LOGGER.debug(f"[Thread] Completed download of {photo_path}")
        return result
    except Exception as e:
        LOGGER.error(f"[Thread] Failed to process {photo_path}: {e!s}")
        return False


def sync_album(
    album,
    destination_path,
    file_sizes,
    extensions=None,
    files=None,
    folder_format=None,
    hardlink_registry=None,
    config=None,
):
    """Sync given album.

    Legacy function - now delegates to album_sync_orchestrator with conversion
    for legacy hardlink registry format.

    Args:
        album: Album object from iCloudPy
        destination_path: Path where photos should be saved
        file_sizes: List of file size variants to download
        extensions: List of allowed file extensions
        files: Set to track downloaded files
        folder_format: Folder format string
        hardlink_registry: Registry for hardlinks (legacy dict format)
        config: Configuration dictionary

    Returns:
        True on success, None on invalid input
    """
    # Convert legacy hardlink registry dict to new registry format if needed
    converted_registry = None
    if hardlink_registry is not None:
        from src.hardlink_registry import HardlinkRegistry

        converted_registry = HardlinkRegistry()
        for key, path in hardlink_registry.items():
            if "_" in key:
                parts = key.rsplit("_", 1)
                if len(parts) == 2:
                    photo_id, file_sz = parts
                    converted_registry.register_photo_path(photo_id, file_sz, path)

    result = sync_album_photos(
        album=album,
        destination_path=destination_path,
        file_sizes=file_sizes,
        extensions=extensions,
        files=files,
        folder_format=folder_format,
        hardlink_registry=converted_registry,
        config=config,
    )

    # Update legacy registry if provided and new registry was created
    if hardlink_registry is not None and converted_registry is not None:
        # This is a simplified approach - in practice, we'd need to track new entries
        # But for legacy compatibility, we'll maintain the existing behavior
        pass

    return result


def remove_obsolete(destination_path, files, exclude_dirs=None):
    """Remove local obsolete file.

    Legacy function - now delegates to photo_cleanup_utils.

    Args:
        destination_path: Path to search for obsolete files
        files: Set of files that should be kept
        exclude_dirs: Directories to leave alone, such as the Shared Albums folder

    Returns:
        Set of removed file paths
    """
    return remove_obsolete_files(destination_path, files, exclude_dirs=exclude_dirs)


def apply_naming_settings(config) -> dict:
    """Set the process-wide naming switches a photo pass reads; return the filters.

    Called at the start of every pass, and by read-only reports that must
    name files exactly as a pass would.
    """
    # Apply the requested filename convention for this sync run. The module-level
    # default in photo_path_utils flows down through generate_photo_path -> all
    # downloads without requiring a per-call signature change.
    from src.photo_path_utils import FOLDER_TZ, set_default_filename_format, set_file_format
    FOLDER_TZ.set(config_parser.get_photos_folder_timezone(config=config))
    set_default_filename_format(config_parser.get_photos_filename_format(config=config))
    set_file_format(
        config_parser.get_photos_file_format(config=config),
        config_parser.get_photos_variant_separator(config=config),
    )
    filters = config_parser.get_photos_filters(config=config)
    file_sizes = filters.get("file_sizes") or []
    # preserve_originals_as_bak invariant: at least ONE visible file per
    # photo must always land on disk. The suffix only hides ``original``
    # behind ``.bak`` -- so if the edit (``full``) is not ALSO being
    # downloaded, enabling the suffix would leave nothing visible. Gate the
    # toggle on both ``preserve_originals_as_bak: true`` AND ``full`` in
    # ``file_sizes``. ``original_alt`` is the RAW/JPEG pair alternate, not an
    # edit, and no longer activates the toggle. If a photo is later removed
    # from iCloud, the normal remove_obsolete sweep cascades to both the
    # visible file AND the ``.bak`` sidecar (neither is in tracked_files, both
    # get deleted) -- so there's no risk of orphan ``.bak`` files outliving
    # their parent.
    from src.photo_download_manager import set_fallback_to_original
    from src.photo_path_utils import set_adjusted_suffix, set_preserve_originals_as_bak

    set_preserve_originals_as_bak(
        config_parser.get_photos_preserve_originals_as_bak(config=config)
        and "full" in file_sizes,
    )
    # With both the original and the edit requested, a plain filename can
    # resolve the two versions to one path; mark the edit so one cannot
    # overwrite the other.
    set_adjusted_suffix("original" in file_sizes and "full" in file_sizes)
    # When ``original`` is itself requested it is downloaded on its own, so a
    # fallback task for a missing size would target the same path and race that
    # download. Only substitute when the original is not already in the list.
    set_fallback_to_original(
        bool(filters.get("fallback_to_original")) and "original" not in file_sizes,
    )
    return filters


def sync_photos(config, photos):
    """Sync all photos, building the Shared Albums photo index on the way when that is on.

    The recorder is current only for the duration of the pass and is cleared
    even if the pass raises; the index is saved only when the pass completes.

    Args:
        config: Configuration dictionary
        photos: Photos object from iCloudPy

    Returns:
        Tuple of (total_successful, total_failed) download counts
    """
    recorder = None
    if config_parser.get_photos_shared_albums(config=config) is not None:
        recorder = photo_index.Recorder(
            photo_index.PhotoIndex(photo_index.default_path()),
            root=accounts.marker_dir(config, config_parser.prepare_photos_destination(config=config), "photos"),
        )
    with photo_index.recording(recorder):
        return _sync_photos(config, photos, recorder)


def _sync_photos(config, photos, recorder):
    """Sync all photos.

    Main orchestration function that coordinates the entire photo sync process.
    This function has been refactored to use the new modular architecture while
    maintaining backward compatibility.

    Args:
        config: Configuration dictionary
        photos: Photos object from iCloudPy
        recorder: Photo index recorder, or None when Shared Albums is off

    Returns:
        Tuple of (total_successful, total_failed) download counts
    """
    # A new report per run: failures are reported once per asset per pass.
    reset_download_report()
    # Parse configuration using centralized config parser
    destination_path = config_parser.prepare_photos_destination(config=config)
    library_destinations = config_parser.get_photos_library_destinations(config=config)
    filters = apply_naming_settings(config)
    files = set()
    download_all = config_parser.get_photos_all_albums(config=config)
    use_hardlinks = config_parser.get_photos_use_hardlinks(config=config)
    libraries = filters["libraries"] if filters["libraries"] is not None else photos.libraries
    folder_format = config_parser.get_photos_folder_format(config=config)
    # The scope switch is inert without a format to apply; say so instead of
    # leaving the user to wonder why their new key changed nothing.
    if folder_format is None and not config_parser.get_photos_folder_format_in_albums(config=config):
        LOGGER.info(
            "photos.folder_format_in_albums is false, but photos.folder_format "
            "is not set; album folders are already flat.",
        )

    # Initialize hard link registry using new modular approach
    hardlink_registry = create_hardlink_registry(use_hardlinks)

    total_successful, total_failed = 0, 0
    # Libraries we could not read. They must be barred from the cleanup
    # below: a library that failed contributes nothing to ``files``, so
    # cleaning its destination would read as "the server has none of these"
    # and delete every local copy.
    failed_libraries: set = set()
    libraries = _listed_libraries(photos, libraries, failed_libraries)
    # Libraries Apple is still indexing. They are synced -- the listing is
    # usually complete long before the index says so -- but, like a failed
    # library, kept out of cleanup: an incomplete listing would read as
    # deletions.
    indexing_libraries = _libraries_still_indexing(photos, libraries)
    library_destinations, implicit = _household_fallback(config, libraries, library_destinations)

    # Special handling for "All Photos" when hardlinks are enabled
    if use_hardlinks and download_all:
        sub_successful, sub_failed = _sync_all_photos_first_for_hardlinks(
            photos,
            libraries,
            destination_path,
            filters,
            files,
            folder_format,
            hardlink_registry,
            config,
            library_destinations=library_destinations,
            failed_libraries=failed_libraries,
        )
        total_successful += sub_successful
        total_failed += sub_failed

    # Sync albums based on configuration
    sub_successful, sub_failed = _sync_albums_by_configuration(
        photos,
        libraries,
        download_all,
        destination_path,
        filters,
        files,
        folder_format,
        hardlink_registry,
        config,
        library_destinations=library_destinations,
        failed_libraries=failed_libraries,
    )
    total_successful += sub_successful
    total_failed += sub_failed

    # Shared Albums are not part of any library's listing, so ``files`` never holds
    # them; cleanup must never enter that folder, whichever layout reaches it.
    # It sits at the top of ``photos/``, beside the accounts' folders.
    shared_albums_dir = {os.path.join(accounts.marker_dir(config, destination_path, "photos"), SHARED_ALBUMS_FOLDER)}

    # Clean up obsolete files if enabled. When per-library destinations are
    # configured we walk each library's subdir independently, otherwise the
    # legacy single-destination walk preserves backward compatibility.
    if config_parser.get_photos_remove_obsolete(config=config):
        marker_filename = config_parser.get_mount_marker_filename(config=config)
        exclude = {marker_filename}
        limit = config_parser.get_photos_obsolete_delete_limit_percent(config=config)
        bin_ = recycle_bin.from_config(config, "photos")
        # In household mode every mapped folder is judged on its own, and
        # may hold another library's folder (``Shared`` inside ``me``).
        root_mode = config.get(accounts.ROOT_KEY)
        space = "" if root_mode else config.get(accounts.SPACE_KEY) or ""
        household = bool(space or root_mode)
        cleaned: set[str] = set()
        if library_destinations:
            for library in libraries:
                if library in failed_libraries:
                    LOGGER.warning(
                        f"Skipping obsolete-file cleanup for {library}: it could not "
                        f"be read this run, so its local files cannot be verified.",
                    )
                    continue
                if library in indexing_libraries:
                    LOGGER.warning(
                        f"Skipping obsolete-file cleanup for {library}: Apple is still "
                        f"indexing it, or its index could not be checked, so its "
                        f"listing may be incomplete.",
                    )
                    continue
                if library in implicit:
                    LOGGER.warning(
                        f"Skipping obsolete-file cleanup for {library}: it has no "
                        f"library_destinations entry, so it is kept in {implicit[library]} "
                        f"and never cleaned.",
                    )
                    continue
                lib_dest = _library_destination(destination_path, library, library_destinations)
                exclude_dirs = set(shared_albums_dir)
                if household and _is_mapped(library, library_destinations):
                    # Clean the library's folder once, however many libraries
                    # share it, but not the folders other libraries are mapped
                    # to inside it.
                    folder = os.path.normpath(lib_dest)
                    if folder in cleaned:
                        continue
                    if _folder_libraries_unsafe(
                        libraries,
                        destination_path,
                        library_destinations,
                        failed_libraries | indexing_libraries,
                        folder,
                    ):
                        LOGGER.warning(
                            f"Skipping obsolete-file cleanup of {lib_dest}: a library "
                            f"that is stored there could not be read, or is still being indexed.",
                        )
                        continue
                    cleaned.add(folder)
                    exclude_dirs |= _nested_directories(folder, destination_path, library_destinations)
                elif lib_dest == destination_path:
                    # An unmapped library falls through to the shared root,
                    # which holds every other library's tree -- and anything
                    # else the user keeps there. Cleaning it on behalf of one
                    # library would delete all of them. Apple invents
                    # libraries (backend migration zones), so this is reached
                    # by doing nothing wrong.
                    LOGGER.warning(
                        f"Skipping obsolete-file cleanup for {library}: it has no "
                        f"library_destinations entry, so its destination is the "
                        f"shared root and cleaning it would affect other libraries.",
                    )
                    continue
                subfolder = _bin_subfolder(lib_dest, destination_path, library)
                if space:
                    subfolder = os.path.normpath(os.path.join(space, subfolder))
                remove_obsolete_files(
                    lib_dest,
                    files,
                    exclude_filenames=exclude,
                    limit_percent=limit,
                    recycle_bin=bin_ and bin_.within(subfolder),
                    exclude_dirs=exclude_dirs,
                )
        elif failed_libraries:
            # One shared destination: ``files`` cannot say which library a
            # path came from, so a single failure makes the whole set
            # untrustworthy for deletion.
            LOGGER.warning(
                "Skipping obsolete-file cleanup: "
                f"{len(failed_libraries)} library(ies) could not be read this run.",
            )
        elif indexing_libraries:
            # Same reasoning: one shared destination cannot be cleaned while
            # any library's listing may be incomplete.
            LOGGER.warning(
                "Skipping obsolete-file cleanup: Apple is still indexing (or could "
                f"not be checked for) {', '.join(sorted(indexing_libraries))}, so the "
                "listing may be incomplete.",
            )
        else:
            remove_obsolete_files(
                destination_path,
                files,
                exclude_filenames=exclude,
                limit_percent=limit,
                recycle_bin=bin_.within(space) if bin_ and space else bin_,
                exclude_dirs=shared_albums_dir,
            )

    if recorder is not None:
        recorder.finish(libraries, failed_libraries | indexing_libraries)
    log_download_summary()
    return total_successful, total_failed


def _is_mapped(library: str, library_destinations: dict) -> bool:
    """Whether ``library_destinations`` names this library, as ``_library_destination`` reads it."""
    return library in library_destinations or (
        library.startswith("SharedSync-") and "SharedLibrary" in library_destinations
    )


def _household_fallback(config: dict, libraries, library_destinations: dict) -> tuple[dict, dict[str, str]]:
    """Where the main account's unmapped libraries go in household mode, and which they are.

    The photos folder is everyone's root there, so a library the mapping
    doesn't name goes to ``<folder>/<library>`` rather than the root. It
    is never cleaned: only a mapping says a folder is the library's own.
    Returns the mapping with those added, and library -> folder for each.
    """
    folder = config.get(accounts.ROOT_KEY)
    if not folder:
        return library_destinations, {}
    mapping = dict(library_destinations)
    implicit = {}
    for library in libraries:
        if not _is_mapped(library, library_destinations):
            implicit[library] = mapping[library] = os.path.join(folder, library)
    return mapping, implicit


def _folder_libraries_unsafe(libraries, destination_path: str, library_destinations: dict, unsafe: set, folder: str):
    """Whether a library stored in ``folder`` failed or is indexing.

    Cleaning a folder judges every file under it, so one such library
    makes the whole walk untrustworthy.
    """
    return any(
        library in unsafe
        and os.path.normpath(_library_destination(destination_path, library, library_destinations)) == folder
        for library in libraries
    )


def _nested_directories(folder: str, destination_path: str, library_destinations: dict) -> set[str]:
    """Folders inside ``folder`` that libraries are mapped to, for its walk to leave alone.

    Every mapping counts, synced or not: a library filtered out of this
    run still keeps its files there.
    """
    root = os.path.normpath(destination_path)
    directories = set()
    for subdir in library_destinations.values():
        path = os.path.normpath(os.path.join(root, subdir))
        if path != folder and path.startswith(folder + os.sep):
            directories.add(path)
    return directories


def _bin_subfolder(lib_dest: str, destination_path: str, library: str) -> str:
    """Where a library's files go inside the shared Photos bin.

    The library's folder under the Photos destination, as it appears on
    disk, so a restore is the same relative move. A mapping that points
    outside the destination has no such folder, so the library's own name
    stands in for it.
    """
    relative = os.path.relpath(lib_dest, destination_path)
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return library
    return relative


def _library_destination(base_destination: str, library: str, library_destinations: dict) -> str:
    """Resolve the on-disk destination for a given iCloud photo library.

    When ``library_destinations`` provides a mapping for ``library``, joins
    the configured subdirectory under ``base_destination`` and ensures the
    directory exists. Otherwise returns ``base_destination`` unchanged
    (preserving mandarons' legacy single-destination behaviour).

    Library-name matching has three rules, in priority order:

    1. **Exact match.** ``library_destinations[library]`` if present.
    2. **Role alias for `SharedLibrary`.** Apple's modern iCloud Shared
       Photo Library is exposed by icloudpy under a GUID-based zone name
       like ``SharedSync-<guid>``. A config
       key of ``SharedLibrary`` matches any zone whose name starts with
       ``SharedSync-`` so users don't need to discover and hardcode the
       per-account GUID. (Configs that already use the literal current
       Apple zone name still work via rule 1.)
    3. **Fallthrough.** Returns ``base_destination`` unchanged.
    """
    if not library_destinations:
        return base_destination
    # ``get`` returns None only when the key is absent -- the config parser
    # coerces every configured value to str, so an explicit "" stays "".
    # Key on ``is None`` (not falsiness) so an explicitly-mapped library
    # always wins over the SharedLibrary alias and the default, honouring
    # the rule 1 > rule 2 > rule 3 priority documented above.
    subdir = library_destinations.get(library)
    if subdir is None and library.startswith("SharedSync-"):
        subdir = library_destinations.get("SharedLibrary")
    if subdir is None:
        return base_destination
    dest = os.path.join(base_destination, subdir)
    os.makedirs(dest, exist_ok=True)
    return dest


# An account can be shown libraries it never created -- zones left behind
# by Apple's own backend migrations -- and some of them answer every query
# with ZONE_NOT_FOUND or BAD_REQUEST. One of those must not be able to
# abort the sync for the libraries that work.
_LIBRARY_FAULTS = (exceptions.ICloudPyAPIResponseException, requests.exceptions.RequestException)


def _signal_library(action: str, library: str, **kwargs) -> None:
    """Publish per-library progress for the dashboard, best effort.

    A library can take an hour, so "which one is running right now" is
    only knowable while it runs. Wrapped because the web-signal module is
    optional and a dashboard write must never affect the sync.
    """
    try:
        from src import web_signals

        getattr(web_signals, action)(library, **kwargs)
    except Exception as e:  # noqa: BLE001 -- reporting must not break syncing
        LOGGER.debug(f"web_signals: {action} for {library} raised: {e!s}")


def _libraries_still_indexing(photos, libraries) -> set:
    """Names of the libraries to sync that Apple has not finished indexing.

    icloudpy opens such a library when asked to and records how far Apple
    got as ``indexing_state``. Only an explicit ``FINISHED`` counts as
    finished: a missing or empty state is treated as still indexing,
    since a partial listing would read as deletions.

    Fails closed: if the libraries cannot be listed here, every one is
    returned, because a later attempt in the same cycle can succeed and
    would otherwise let cleanup run on a library whose state was never
    seen. A configured library that is not listed is returned for the
    same reason.
    """
    try:
        available = photos.libraries
    except _LIBRARY_FAULTS as e:
        LOGGER.warning(
            f"Could not check whether Apple has finished indexing the photo "
            f"libraries ({e!s}); obsolete-file cleanup is skipped this cycle.",
        )
        return set(libraries)
    indexing = set()
    for name in libraries:
        if name not in available:
            indexing.add(name)
            continue
        # Anything but an explicit FINISHED, a missing or empty state
        # included, keeps the library out of cleanup.
        state = getattr(available[name], "indexing_state", None)
        still_indexing = state != "FINISHED"
        _signal_library("record_library_indexing", name, state=str(state) if still_indexing else None)
        if still_indexing:
            LOGGER.warning(
                f"Apple is still indexing {name} ({state}). Downloading what it "
                f"lists; obsolete-file cleanup waits until the index finishes.",
            )
            indexing.add(name)
    return indexing


def _listed_libraries(photos, libraries, failed_libraries) -> list:
    """The configured libraries Apple lists; the others are failed, not fatal.

    ``filters.libraries`` can name a library Apple no longer lists, such as
    a Shared Library that was left. Looking one up raises a KeyError outside
    the per-library isolation, which stopped Photos for every library. Each
    one dropped here is barred from cleanup like any failed library.

    If the libraries cannot be listed, all are kept, and each fails on its
    own when it is synced.
    """
    try:
        available = photos.libraries
    except _LIBRARY_FAULTS:
        return list(libraries)
    listed = []
    for library in libraries:
        if library in available:
            listed.append(library)
            continue
        _note_library_failure(library, "Apple does not list this library", failed_libraries)
        _signal_library("record_library_finished", library, ok=False, error="Apple does not list this library")
    return listed


def _note_library_failure(library, error, failed_libraries) -> None:
    """Record a library we could not read, and say so in the log.

    Never silent: the count is reported as failures by the caller, and the
    library is barred from obsolete-file cleanup so an unreadable library
    can never be mistaken for an empty one.
    """
    LOGGER.error(f"Library {library} could not be synced, skipping it: {error!s}")
    if failed_libraries is not None:
        failed_libraries.add(library)


def _sync_all_photos_first_for_hardlinks(
    photos,
    libraries,
    destination_path,
    filters,
    files,
    folder_format,
    hardlink_registry,
    config,
    library_destinations: dict | None = None,
    failed_libraries: set | None = None,
) -> tuple[int, int]:
    """Sync 'All Photos' album first to populate hardlink registry.

    Args:
        photos: Photos object from iCloudPy
        libraries: List of photo libraries to sync
        destination_path: Base destination path
        filters: Photo filters configuration
        files: Set to track downloaded files
        folder_format: Folder format string
        hardlink_registry: Registry for tracking downloaded files
        config: Configuration dictionary

    Returns:
        Tuple of (total_successful, total_failed) download counts
    """
    for library in libraries:
        photo_index.set_library(library)
        try:
            if library == "PrimarySync" and "All Photos" in photos.libraries[library].albums:
                LOGGER.info("Syncing 'All Photos' album first for hard link reference...")
                lib_dest = _library_destination(destination_path, library, library_destinations or {})
                result = sync_album_photos(
                    album=photos.libraries[library].albums["All Photos"],
                    destination_path=os.path.join(lib_dest, "All Photos"),
                    file_sizes=filters["file_sizes"],
                    extensions=filters["extensions"],
                    files=files,
                    folder_format=folder_format,
                    hardlink_registry=hardlink_registry,
                    config=config,
                )
                if hardlink_registry:
                    LOGGER.info(
                        f"'All Photos' sync complete. Hard link registry populated with "
                        f"{hardlink_registry.get_registry_size()} reference files.",
                    )
                if result is not None:
                    return result
                break
        except _LIBRARY_FAULTS as e:
            _note_library_failure(library, e, failed_libraries)
    return 0, 0


def _folder_format_for_album(album_title: str, folder_format: str | None, config) -> str | None:
    """Folder format to use inside one album directory.

    ``photos.folder_format_in_albums`` only scopes ``folder_format``; it
    never supplies a format of its own. When it is false, user albums are
    written flat, while ``All Photos`` keeps the configured structure --
    it is the whole-library view, not an album the user created, so
    flattening it would collapse months of the entire library into one
    directory. Subalbums receive their parent album's value through
    ``sync_album_photos`` and so inherit the same choice.
    """
    if album_title == "All Photos":
        return folder_format
    if config_parser.get_photos_folder_format_in_albums(config=config):
        return folder_format
    return None


def _sync_albums_by_configuration(
    photos,
    libraries,
    download_all,
    destination_path,
    filters,
    files,
    folder_format,
    hardlink_registry,
    config,
    library_destinations: dict | None = None,
    failed_libraries: set | None = None,
) -> tuple[int, int]:
    """Sync albums based on configuration settings.

    Args:
        photos: Photos object from iCloudPy
        libraries: List of photo libraries to sync
        download_all: Whether to download all albums
        destination_path: Base destination path
        filters: Photo filters configuration
        files: Set to track downloaded files
        folder_format: Folder format string
        hardlink_registry: Registry for tracking downloaded files
        config: Configuration dictionary

    Returns:
        Tuple of (total_successful, total_failed) aggregated across all libraries
    """
    total_successful, total_failed = 0, 0
    for library in libraries:
        photo_index.set_library(library)
        try:
            _signal_library("record_library_started", library)
            lib_dest = _library_destination(destination_path, library, library_destinations or {})
            if download_all and library == "PrimarySync":
                sub_successful, sub_failed = _sync_all_albums_except_filtered(
                    photos,
                    library,
                    filters,
                    lib_dest,
                    files,
                    folder_format,
                    hardlink_registry,
                    config,
                )
            elif filters["albums"] and library == "PrimarySync":
                sub_successful, sub_failed = _sync_filtered_albums(
                    photos,
                    library,
                    filters,
                    lib_dest,
                    files,
                    folder_format,
                    hardlink_registry,
                    config,
                )
            elif filters["albums"]:
                sub_successful, sub_failed = _sync_filtered_albums_in_library(
                    photos,
                    library,
                    filters,
                    lib_dest,
                    files,
                    folder_format,
                    hardlink_registry,
                    config,
                )
            else:
                sub_successful, sub_failed = _sync_all_photos_in_library(
                    photos,
                    library,
                    lib_dest,
                    filters,
                    files,
                    folder_format,
                    hardlink_registry,
                    config,
                )
            total_successful += sub_successful
            total_failed += sub_failed
            _signal_library(
                "record_library_finished",
                library,
                ok=True,
                downloaded=sub_successful,
                skipped=sub_failed,
            )
        # Per-iteration by design: isolating one library from the next is
        # the whole point, so the handler cannot be hoisted out of the loop.
        except _LIBRARY_FAULTS as e:  # noqa: PERF203
            _note_library_failure(library, e, failed_libraries)
            _signal_library("record_library_finished", library, ok=False, error=str(e))
    return total_successful, total_failed


def _sync_all_albums_except_filtered(
    photos,
    library,
    filters,
    destination_path,
    files,
    folder_format,
    hardlink_registry,
    config,
) -> tuple[int, int]:
    """Sync all albums except those in the filter exclusion list.

    Args:
        photos: Photos object from iCloudPy
        library: Library name to sync
        filters: Photo filters configuration
        destination_path: Base destination path
        files: Set to track downloaded files
        folder_format: Folder format string
        hardlink_registry: Registry for tracking downloaded files
        config: Configuration dictionary

    Returns:
        Tuple of (total_successful, total_failed) aggregated across all synced albums
    """
    total_successful, total_failed = 0, 0
    for album in photos.libraries[library].albums.keys():
        # Skip All Photos if we already synced it first
        if hardlink_registry and album == "All Photos":
            continue
        if filters["albums"] and album in iter(filters["albums"]):
            continue
        result = sync_album_photos(
            album=photos.libraries[library].albums[album],
            destination_path=os.path.join(destination_path, album),
            file_sizes=filters["file_sizes"],
            extensions=filters["extensions"],
            files=files,
            folder_format=_folder_format_for_album(album, folder_format, config),
            hardlink_registry=hardlink_registry,
            config=config,
        )
        if result is not None:
            sub_successful, sub_failed = result
            total_successful += sub_successful
            total_failed += sub_failed
    return total_successful, total_failed


def _sync_filtered_albums(
    photos,
    library,
    filters,
    destination_path,
    files,
    folder_format,
    hardlink_registry,
    config,
) -> tuple[int, int]:
    """Sync only albums specified in filters.

    Args:
        photos: Photos object from iCloudPy
        library: Library name to sync
        filters: Photo filters configuration
        destination_path: Base destination path
        files: Set to track downloaded files
        folder_format: Folder format string
        hardlink_registry: Registry for tracking downloaded files
        config: Configuration dictionary

    Returns:
        Tuple of (total_successful, total_failed) aggregated across all synced albums
    """
    total_successful, total_failed = 0, 0
    for album in iter(filters["albums"]):
        result = sync_album_photos(
            album=photos.libraries[library].albums[album],
            destination_path=os.path.join(destination_path, album),
            file_sizes=filters["file_sizes"],
            extensions=filters["extensions"],
            files=files,
            folder_format=_folder_format_for_album(album, folder_format, config),
            hardlink_registry=hardlink_registry,
            config=config,
        )
        if result is not None:
            sub_successful, sub_failed = result
            total_successful += sub_successful
            total_failed += sub_failed
    return total_successful, total_failed


def _sync_filtered_albums_in_library(
    photos,
    library,
    filters,
    destination_path,
    files,
    folder_format,
    hardlink_registry,
    config,
) -> tuple[int, int]:
    """Sync filtered albums in a specific library.

    Args:
        photos: Photos object from iCloudPy
        library: Library name to sync
        filters: Photo filters configuration
        destination_path: Base destination path
        files: Set to track downloaded files
        folder_format: Folder format string
        hardlink_registry: Registry for tracking downloaded files
        config: Configuration dictionary

    Returns:
        Tuple of (total_successful, total_failed) aggregated across all synced albums
    """
    total_successful, total_failed = 0, 0
    for album in iter(filters["albums"]):
        if album in photos.libraries[library].albums:
            result = sync_album_photos(
                album=photos.libraries[library].albums[album],
                destination_path=os.path.join(destination_path, album),
                file_sizes=filters["file_sizes"],
                extensions=filters["extensions"],
                files=files,
                folder_format=_folder_format_for_album(album, folder_format, config),
                hardlink_registry=hardlink_registry,
                config=config,
            )
            if result is not None:
                sub_successful, sub_failed = result
                total_successful += sub_successful
                total_failed += sub_failed
        else:
            LOGGER.warning(f"Album {album} not found in {library}. Skipping the album {album} ...")
    return total_successful, total_failed


def _all_photos_folder(destination_path: str, config) -> str:
    """Where a library's whole tree goes: ``<dest>/all`` unless configured."""
    folder = config_parser.get_photos_all_folder(config=config)
    return os.path.join(destination_path, folder) if folder else destination_path


def _sync_all_photos_in_library(
    photos,
    library,
    destination_path,
    filters,
    files,
    folder_format,
    hardlink_registry,
    config,
) -> tuple[int, int]:
    """Sync all photos in a library.

    Args:
        photos: Photos object from iCloudPy
        library: Library name to sync
        destination_path: Base destination path
        filters: Photo filters configuration
        files: Set to track downloaded files
        folder_format: Folder format string
        hardlink_registry: Registry for tracking downloaded files
        config: Configuration dictionary

    Returns:
        Tuple of (total_successful, total_failed) download counts
    """
    result = sync_album_photos(
        album=photos.libraries[library].all,
        destination_path=_all_photos_folder(destination_path, config),
        file_sizes=filters["file_sizes"],
        extensions=filters["extensions"],
        files=files,
        folder_format=folder_format,
        hardlink_registry=hardlink_registry,
        config=config,
    )
    if result is not None:
        return result
    return 0, 0
