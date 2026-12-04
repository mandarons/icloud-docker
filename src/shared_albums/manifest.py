"""Album manifests: ``Shared Albums/<Album>.json``, one per album.

A manifest lists every photo in album order and says where its file is, so a
photo that is not in the album's folder (because the household's library
already holds it, or another album holds the file) can always be found.
Paths are relative to the photos destination. A manifest is rewritten only
when its content changes, so backups do not churn.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, fields, replace
from typing import TYPE_CHECKING, Any

from src import get_logger
from src.shared_albums import atomic_write
from src.shared_albums import set_aside as move_aside

LOGGER = get_logger()

if TYPE_CHECKING:
    from collections.abc import Collection

    from src.shared_albums.state import AlbumState

# How a photo was recognised in the library: an exact fingerprint, the same
# capture second and name, a visual check, or only a hint that it may be one.
MATCH_FINGERPRINT = "fingerprint"
MATCH_TIME_AND_NAME = "time and name"
MATCH_LOOKED_THE_SAME = "looked the same"
MATCH_POSSIBLE_DUPLICATE = "possible duplicate"


@dataclass(frozen=True)
class ManifestItem:
    """One photo or video of an album.

    Attributes:
        id: Apple's id for the asset; how a later cycle recognises it
        file: Path relative to the photos destination, or None when no local file holds it
        added_by: First name of the person who added it
        added: When it was added to the album (ISO date-time)
        taken: When it was captured (ISO date-time)
        kind: ``photo`` or ``video``
        live_video: Path of a Live Photo's video, relative to the photos destination
        in_library: True when the file is in a household library, not the album folder
        match: How the library file was recognised; one of the ``MATCH_*`` values
        removed: Date the item vanished from the album (YYYY-MM-DD); its file stays
        fingerprint: Apple's fingerprint of the original; with ``taken`` and ``size`` it
            lets a later cycle recognise the same photo in another album
        size: Size in bytes of the album's copy
        unavailable: Why no file could be fetched, once that has failed for several cycles in a row
            (Apple does not offer the file, the name is too long, ...). The item stays listed, with no file.
    """

    id: str
    file: str | None
    added_by: str | None = None
    added: str | None = None
    taken: str | None = None
    kind: str | None = None
    live_video: str | None = None
    in_library: bool = False
    match: str | None = None
    removed: str | None = None
    fingerprint: str | None = None
    size: int | None = None
    unavailable: str | None = None


def manifest_path(root: str, folder: str) -> str:
    """Where an album's manifest lives: beside its folder, named after it."""
    return os.path.join(root, f"{folder}.json")


def _item_dict(item: ManifestItem) -> dict[str, Any]:
    """An item as it appears in the manifest: unset fields are left out."""
    result: dict[str, Any] = {"id": item.id, "file": item.file}
    for name in ("added_by", "added", "taken", "kind", "live_video", "match", "removed", "fingerprint", "size", "unavailable"):
        value = getattr(item, name)
        if value is not None:
            result[name] = value
    if item.in_library:
        result["in_library"] = True
    return result


def build_manifest(album: AlbumState, items: list[ManifestItem], subscribed_by: list[str]) -> dict[str, Any]:
    """Build an album's manifest.

    Args:
        album: The album's state (name, owner and the created, added and removed dates)
        items: Its photos in album order; vanished ones carry ``removed``
        subscribed_by: The household accounts that see the album

    Returns:
        A JSON-ready dict
    """
    return {
        "album": album.name,
        "id": album.guid,
        "owner": album.owner,
        "subscribed_by": list(subscribed_by),
        "created": album.created,
        "added": album.added,
        "removed": album.removed,
        "items": [_item_dict(item) for item in items],
    }


def read_manifest(path: str, set_aside: bool = True) -> dict[str, Any] | None:
    """Read a manifest file.

    Args:
        path: The manifest
        set_aside: When the file is not a manifest, move it to ``<path>.corrupt``
            (``.corrupt.1`` and so on when taken, with a warning) so the next write cannot overwrite what is in it

    Returns:
        The manifest, or None when the file is missing or was unusable. An I/O
        error other than "not found" is raised: the album is skipped this cycle
        rather than rebuilt from nothing.
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return data
    if set_aside:
        LOGGER.warning("A Shared Album manifest could not be read; keeping a copy as .corrupt and starting it over.")
        if not move_aside(path):
            LOGGER.warning("Could not set the unreadable manifest aside.")
    return None


def read_items(path: str) -> list[ManifestItem] | None:
    """Read the items of an existing manifest.

    Returns:
        The items, or None when there is no usable manifest (missing, or set
        aside as ``.corrupt``). Items are parsed one by one: an item that is
        not readable is skipped with a warning and the rest are kept.
    """
    data = read_manifest(path)
    if data is None:
        return None
    known = {f.name for f in fields(ManifestItem)}
    items = []
    skipped = 0
    for raw in data["items"]:
        try:
            items.append(ManifestItem(**{k: v for k, v in raw.items() if k in known}))
        except TypeError, AttributeError:
            skipped += 1
    if skipped:
        LOGGER.warning(f"Skipped {skipped} unreadable item(s) in a Shared Album manifest.")
    return items


def rebase_path(path: str | None, old_prefix: str, new_prefix: str) -> str | None:
    """``path`` moved from under ``old_prefix`` to under ``new_prefix``; anything else is returned as it is."""
    if path is not None and path.startswith(old_prefix + "/"):
        return new_prefix + path[len(old_prefix) :]
    return path


def repoint_manifest(path: str, old_prefix: str, new_prefix: str) -> bool:
    """Rewrite a manifest on disk after a folder was renamed.

    Works on the raw file, so nothing else in it changes. A manifest that is
    missing or unreadable is left alone (not set aside: it is another album's).

    Returns:
        True when the manifest was rewritten
    """
    data = read_manifest(path, set_aside=False)
    if data is None:
        return False
    for item in data["items"]:
        if isinstance(item, dict):
            for key in ("file", "live_video"):
                if isinstance(item.get(key), str):
                    item[key] = rebase_path(item[key], old_prefix, new_prefix)
    return write_if_changed(path, data)


def write_if_changed(path: str, manifest: dict[str, Any]) -> bool:
    """Write the manifest atomically, but only when its bytes would change.

    Keys are sorted and the output is stable, so an unchanged album leaves the
    file (and its modification time) alone.

    Returns:
        True when the file was written, False when it already held these bytes
    """
    payload = (json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        with open(path, "rb") as f:
            if f.read() == payload:
                return False
    except OSError:
        pass
    atomic_write(path, payload)
    return True


def mark_removed(old_items: list[ManifestItem], current_ids: Collection[str], today: str) -> list[ManifestItem]:
    """The items an album used to hold and no longer lists, marked removed.

    An item is stamped with ``today`` the first time it is seen missing and
    keeps that date afterwards. Their files are never touched: the caller
    appends these after the current items.

    Args:
        old_items: Items from the album's previous manifest
        current_ids: Asset ids the album lists now
        today: Date to stamp (YYYY-MM-DD)

    Returns:
        The vanished items only, in their old order
    """
    current = set(current_ids)
    return [item if item.removed else replace(item, removed=today) for item in old_items if item.id not in current]
