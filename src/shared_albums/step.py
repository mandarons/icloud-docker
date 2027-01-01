"""The Shared Albums step: one pass after the photo pass.

Reads which albums changed, lists only those, plans one file per photo
against the photo index, downloads what is missing, and writes a manifest per
album. An album or photo Apple drops stays on disk and is marked ``removed`` in
its manifest, and a listing or download that fails leaves that album exactly as
it was, to be tried again next cycle. The only removal is ``reconcile`` replacing
an album copy with the library original of the same photo.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from icloudpy.exceptions import ICloudPyServiceNotActivatedException

from src import config_parser, get_logger, recycle_bin, web_signals
from src.shared_albums import SHARED_ALBUMS_FOLDER, photo_index
from src.shared_albums import plan as planning
from src.shared_albums.download import download
from src.shared_albums.listing import Listing, list_changes
from src.shared_albums.looks_same import check_pairs
from src.shared_albums.manifest import (
    ManifestItem,
    build_manifest,
    manifest_path,
    mark_removed,
    read_items,
    rebase_path,
    repoint_manifest,
    write_if_changed,
)
from src.shared_albums.reconcile import reconcile
from src.shared_albums.state import AlbumState, SharedAlbumsState, assign_folder, rename_on_disk

if TYPE_CHECKING:
    from collections.abc import Iterable

LOGGER = get_logger()

# This container's own account. Household members join in a later change.
_SUBSCRIBERS = ["main"]
# A file that has failed this many cycles in a row is marked unavailable and stops holding back tags.
UNAVAILABLE_AFTER = 3
# Failures that say "this link is dead", not "this file is bad": the album is listed again for a fresh
# link, however often that happens, and the failure never counts toward UNAVAILABLE_AFTER.
EXPIRED_REASONS = frozenset({"gone_410"})
_missing_service_logged = False


@dataclass(frozen=True)
class SharedAlbumsResult:
    """What one cycle did.

    Attributes:
        albums: Albums Apple lists (excluded ones not counted)
        new: Photos downloaded this cycle
        failed: Albums that could not be listed plus files that could not be downloaded
    """

    albums: int
    new: int
    failed: int


def _repoint_all(root: str, old_folder: str, new_folder: str) -> None:
    """After a folder rename, repoint every manifest that has files in it.

    Another album's manifest can point into this folder (it holds the one copy
    of a photo both albums have), so all of them are looked at.
    """
    old_prefix = f"{SHARED_ALBUMS_FOLDER}/{old_folder}"
    new_prefix = f"{SHARED_ALBUMS_FOLDER}/{new_folder}"
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return
    for name in names:
        path = os.path.join(root, name)
        if name.endswith(".json") and os.path.isfile(path):
            repoint_manifest(path, old_prefix, new_prefix)


def _register_albums(state: SharedAlbumsState, listing: Listing, root: str, today: str) -> set[str]:
    """Bring the state up to date with what Apple lists.

    New albums get a folder; a renamed album gets its folder and manifest
    moved (and every manifest repointed), or keeps the old folder when the
    target is taken.

    Returns:
        Guids of albums whose name changed
    """
    renamed: set[str] = set()
    for album in listing.seen:
        known = state.albums.get(album.guid)
        created = planning.iso(album.created)
        if known is None:
            folder = assign_folder(state, album)
            state.albums[album.guid] = AlbumState(
                guid=album.guid,
                name=album.name or folder,
                folder=folder,
                ctag=None,
                owner=album.owner_first_name,
                created=created,
                added=today,
            )
            continue
        known.owner = album.owner_first_name or known.owner
        known.created = known.created or created
        if album.name and album.name != known.name:
            folder = assign_folder(state, album)
            known.name = album.name
            if folder != known.folder and rename_on_disk(root, known.folder, folder):
                _repoint_all(root, known.folder, folder)
                old_prefix, new_prefix = f"{SHARED_ALBUMS_FOLDER}/{known.folder}", f"{SHARED_ALBUMS_FOLDER}/{folder}"
                # The files this feature wrote moved with the folder, and stay ours to replace.
                state.written = {rebase_path(path, old_prefix, new_prefix) for path in state.written}
                known.folder = folder
                # Saved now: the folder has moved, and a crash before the end of the
                # cycle must not leave the state naming a folder that no longer exists.
                state.save()
            renamed.add(album.guid)
    return renamed


def _current_items(state: SharedAlbumsState, root: str) -> dict[str, list[ManifestItem]]:
    """Each known album's manifest items; an album without a usable manifest has none."""
    items: dict[str, list[ManifestItem]] = {}
    for guid, album in state.albums.items():
        items[guid] = read_items(manifest_path(root, album.folder)) or []
    return items


def _usable(photos_root: str, path: str | None) -> bool:
    """Whether a manifest path is a file that is there and not empty."""
    if path is None:
        return True
    try:
        return os.path.getsize(os.path.join(photos_root, path)) > 0
    except OSError:
        return False


def _force_lost_files(state: SharedAlbumsState, root: str, photos_root: str) -> None:
    """Make every album whose manifest points at a file that is gone be listed again this cycle.

    A tag that has not moved would otherwise leave the album alone, so a photo deleted
    from a library (the manifest points there) or an album copy someone removed would
    stay lost for as long as the album did not change. Clearing the tag is what
    ``list_changes`` reads as "list it again"; the plan then matches the library again
    or downloads the album copy. One stat per manifest item, in this background step only.

    Items that vanished from the album, or that are marked unavailable, are not looked at.
    An album whose manifest is missing or unreadable (the file is set aside) is listed again
    too, so the manifest is rewritten rather than left absent until the album next changes.
    """
    for album in state.albums.values():
        items = read_items(manifest_path(root, album.folder))
        if items is None:
            album.ctag = None
        elif any(
            not (_usable(photos_root, item.file) and _usable(photos_root, item.live_video))
            for item in items
            if item.removed is None and item.unavailable is None
        ):
            album.ctag = None


def _files_that_exist(items: Iterable[ManifestItem], photos_root: str) -> list[ManifestItem]:
    """The items whose file is really on disk, so the plan never counts on a file that is gone.

    ``_force_lost_files`` makes sure an album with a lost file is listed, so the plan sees it.

    An item whose Live Photo video is missing keeps its still and loses only the video,
    which the plan then fetches again.
    """
    found = []
    for item in items:
        if not (item.file and os.path.isfile(os.path.join(photos_root, item.file))):
            continue
        if item.live_video and not os.path.isfile(os.path.join(photos_root, item.live_video)):
            item = replace(item, live_video=None)  # noqa: PLW2901
        found.append(item)
    return found


def _apply_failures(
    items: list[ManifestItem],
    failed_paths: set[str],
    unavailable: dict[str, str],
) -> tuple[list[ManifestItem], bool]:
    """Say honestly in the manifest that a file did not arrive.

    Args:
        items: An album's planned items
        failed_paths: Files that did not download this cycle
        unavailable: The failed files that have failed for good, with why

    Returns:
        The items with failed files set to None (and ``unavailable`` set for ones
        that failed for good), and whether any failure is one that should be retried,
        which is what keeps the album's tag back
    """
    fixed = []
    retry = False
    for item in items:
        bad = [path for path in (item.file, item.live_video) if path in failed_paths]
        if bad:
            changes: dict[str, Any] = {}
            if item.file in failed_paths:
                changes["file"] = None
            if item.live_video in failed_paths:
                changes["live_video"] = None
            if all(path in unavailable for path in bad):
                changes["unavailable"] = unavailable[bad[0]]
            else:
                retry = True
            item = replace(item, **changes)  # noqa: PLW2901
        fixed.append(item)
    return fixed, retry


def _count_failures(state: SharedAlbumsState, plan: Any, result: Any) -> dict[str, str]:
    """Update the per-asset failure counts, and say which failed files have failed for good.

    An asset that fails in several cycles in a row (Apple has no original, a name too long
    for the disk) must not hold back its album's tag and the cursor forever; one that
    arrives clears its count. An expired link (``EXPIRED_REASONS``) is not the file's fault:
    it is never counted, so it can never make a photo unavailable.

    Returns:
        ``rel_path -> reason`` for the failed files that are now unavailable
    """
    failed_assets = {item.asset.id for item in result.failed}
    failed_paths = {item.rel_path for item in result.failed}
    for item in plan.downloads:
        if item.rel_path not in failed_paths and item.asset.id not in failed_assets:
            state.failures.pop(item.asset.id, None)
    counted: set[str] = set()
    for item in result.failed:
        reason = result.reasons.get(item.rel_path, "download_error")
        if reason in EXPIRED_REASONS:
            continue
        record = state.failures.setdefault(item.asset.id, {"count": 0, "reason": ""})
        record["reason"] = reason
        if item.asset.id not in counted:  # a Live Photo's still and video fail as one asset
            record["count"] += 1
            counted.add(item.asset.id)
    return {
        item.rel_path: state.failures[item.asset.id]["reason"]
        for item in result.failed
        if state.failures.get(item.asset.id, {}).get("count", 0) >= UNAVAILABLE_AFTER
    }


def _write_items(state: SharedAlbumsState, guid: str, items: list[ManifestItem], root: str) -> None:
    """Rewrite an album's manifest with exactly these items (they already include removed ones)."""
    album = state.albums[guid]
    write_if_changed(manifest_path(root, album.folder), build_manifest(album, items, _SUBSCRIBERS))


def _write_manifest(
    state: SharedAlbumsState,
    guid: str,
    items: list[ManifestItem],
    old_items: list[ManifestItem],
    root: str,
    today: str,
) -> None:
    """Write an album's manifest: its current items, then the ones it lost (marked removed)."""
    vanished = mark_removed(old_items, {item.id for item in items}, today)
    _write_items(state, guid, [*items, *vanished], root)


def _backed_up_libraries(filters: dict, api: Any) -> set[str] | None:
    """The libraries the photo pass backs up, or None when they cannot be listed."""
    if filters["libraries"] is not None:
        return set(filters["libraries"])
    try:
        return set(api.photos.libraries)
    except Exception:  # noqa: BLE001 - not knowing which libraries are backed up means nothing is safe to remove
        return None


def _is_safe_to_remove(config: dict, api: Any, index: photo_index.PhotoIndex | None) -> bool:
    """Whether the index vouches for every backed-up library, so a missing library copy means something.

    The index is written by the photo pass that has just run, and marks a library complete only
    if it did not fail, was not still being indexed and had no failed download. Filters that hide
    some photos of a library (albums, extensions, no ``original`` size) mean it cannot vouch for it.
    """
    if index is None:
        return False
    filters = config_parser.get_photos_filters(config=config)
    if filters["albums"] or filters["extensions"] or "original" not in (filters.get("file_sizes") or []):
        return False
    libraries = _backed_up_libraries(filters, api)
    return bool(libraries) and index.complete_for(libraries)


def sync_shared_albums(config: dict, api: Any, photos_root: str) -> SharedAlbumsResult | None:
    """Back up the household's Shared Albums.

    Args:
        config: Configuration dictionary
        api: The signed-in iCloud service (``api.shared_albums`` needs a recent icloudpy)
        photos_root: The photos destination

    Returns:
        The result, or None when the setting is off or the service is not there.
        An error that stops the whole cycle (the album list cannot be read) is raised.
    """
    global _missing_service_logged
    settings = config_parser.get_photos_shared_albums(config=config)
    if settings is None:
        return None
    try:
        service = api.shared_albums
    except (AttributeError, ICloudPyServiceNotActivatedException) as e:
        if not _missing_service_logged:
            LOGGER.warning(
                "Shared Albums is on, but this iCloudPy is too old to read them or the account has no "
                f"Shared Albums service ({type(e).__name__}); skipping it.",
            )
            _missing_service_logged = True
        web_signals.record_shared_albums_problem("unavailable")
        return None

    root = os.path.join(photos_root, SHARED_ALBUMS_FOLDER)
    state = SharedAlbumsState.load(manifests_root=root)
    index = photo_index.PhotoIndex.load(photo_index.default_path())
    # Forget files that are gone: a different file later put at the same path is not ours.
    state.written = {path for path in state.written if os.path.isfile(os.path.join(photos_root, path))}
    _force_lost_files(state, root, photos_root)
    listing = list_changes(service, state, settings.exclude)
    today = datetime.now(UTC).date().isoformat()

    renamed = _register_albums(state, listing, root, today)
    old_items = _current_items(state, root)
    existing = planning.known_from_items(
        item for items in old_items.values() for item in _files_that_exist(items, photos_root)
    )
    names = {
        album.owner_person_id: album.owner_first_name
        for album in listing.seen
        if getattr(album, "owner_person_id", None) and album.owner_first_name
    }
    planner = planning.Planner(index, existing, photos_root)
    run = _Run()
    timeout = config_parser.get_photos_request_timeout(config)
    for album in listing.pending:
        # List, download and write one album before the next is listed: Apple's download
        # links expire, and listing them all first would let the later ones die in the wait.
        assets = listing.assets(album)
        if assets is None:
            continue
        guid = album.guid
        # Back again, now that it could be listed. Left marked when the listing fails, so the
        # next cycle still sees an album that came back and lists it.
        state.albums[guid].removed = None
        plan = planner.plan_album(guid, state.albums[guid].folder, assets, names)
        result = download(plan, photos_root, max_threads=config_parser.get_app_max_threads(config), timeout=timeout)
        failed_paths = {item.rel_path for item in result.failed}
        # Recorded as ours at download time; a file the plan adopted never gets here.
        run.just_written |= {item.rel_path for item in plan.downloads if item.rel_path not in failed_paths}
        state.written |= run.just_written
        run.failed_paths |= failed_paths
        run.unavailable |= _count_failures(state, plan, result)
        items, incomplete = _apply_failures(plan.items[guid], run.failed_paths, run.unavailable)
        _write_manifest(state, guid, items, old_items[guid], root, today)
        # A tag is saved only for an album that arrived whole, so a failure is retried. An album
        # that was listed for another reason than a moved tag is made to look moved.
        incomplete = incomplete or guid in plan.broken
        state.albums[guid].ctag = None if incomplete else album.ctag
        run.written_guids.add(guid)
        run.retrying += sum(1 for item in result.failed if item.rel_path not in run.unavailable)
        run.broken += plan.broken.get(guid, 0)
        run.new += sum(1 for item in plan.downloads if item.version == "original" and item.rel_path not in failed_paths)
        run.unsure += plan.unsure
        state.save()
    for guid in renamed - run.written_guids:
        _write_manifest(state, guid, old_items[guid], old_items[guid], root, today)
    for guid in listing.gone:
        # Apple dropped the album. Its folder and manifest stay, with all three dates.
        state.albums[guid].removed = today
        _write_manifest(state, guid, [], old_items[guid], root, today)

    # Settle candidate pairs by how they look (needs Pillow; bounded per cycle), then reconcile.
    check_pairs(run.unsure, state, api, service, timeout=timeout)
    # One copy, always: where a library now holds a photo, its original replaces the album copy.
    # Last, and never for a file downloaded this cycle.
    replaced, reconciled = reconcile(
        state,
        _current_items(state, root),
        index,
        photos_root,
        recycle_bin.from_config(config, "photos"),
        _is_safe_to_remove(config, api, index),
        run.just_written,
    )
    for guid in replaced.changed:
        _write_items(state, guid, reconciled[guid], root)

    if not (listing.failed or run.retrying or run.broken):
        state.rootctag = listing.rootctag
    state.save()

    outcome = SharedAlbumsResult(
        albums=len(listing.seen),
        new=run.new,
        failed=len(listing.failed) + run.retrying + run.broken,
    )
    web_signals.record_shared_albums(albums=outcome.albums, new=outcome.new, failed=outcome.failed)
    return outcome


@dataclass
class _Run:
    """What the albums of one cycle have added up to so far."""

    just_written: set[str] = field(default_factory=set)
    failed_paths: set[str] = field(default_factory=set)
    unavailable: dict[str, str] = field(default_factory=dict)
    written_guids: set[str] = field(default_factory=set)
    unsure: list[Any] = field(default_factory=list)
    new: int = 0
    retrying: int = 0
    broken: int = 0
