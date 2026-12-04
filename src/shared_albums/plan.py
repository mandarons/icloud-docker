"""Deciding which files to download, so each photo exists once.

Albums are planned in the order Apple lists them. For every photo the plan
takes the first of these that applies:

1. Its file is already known: another album (this cycle or an earlier one)
   holds the same photo, recognised by fingerprint, or by capture second and
   size. The manifest points at that file.
2. A household library holds it, matched against the photo index (see
   ``MATCH_BY_FINGERPRINT``): the manifest points at the library file.
3. Otherwise it is downloaded into ``Shared Albums/<Album>/``.

Who added a photo never decides anything. A photo the plan cannot place is
always downloaded, because something that is not downloaded must be somewhere
else here. Nothing in this module touches the disk beyond checking that a
library file it would rely on is really there.

Albums and assets are icloudpy's ``SharedAlbum`` and ``SharedAsset``, used by
their attributes only.
"""

from __future__ import annotations

import hashlib
import os
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from src import get_logger
from src.shared_albums import SHARED_ALBUMS_FOLDER
from src.shared_albums.manifest import (
    MATCH_FINGERPRINT,
    MATCH_POSSIBLE_DUPLICATE,
    MATCH_TIME_AND_NAME,
    ManifestItem,
)
from src.shared_albums.photo_index import LIVE_VIDEO
from src.shared_albums.state import clean_file_name

if TYPE_CHECKING:
    from collections.abc import Iterable

    from src.shared_albums.photo_index import Entry, PhotoIndex

LOGGER = get_logger()

# Tier 1 of the library match: the same fingerprint. Whether a photo saved from
# a shared album keeps the album's fingerprint is still to be measured on the
# real account; set this to False to drop the tier. Tier 2 (capture second, name
# and kind) and the dedupe between albums do not depend on it.
MATCH_BY_FINGERPRINT = True

# A time zone can shift a capture time by whole hours; look this far either way.
_MAX_HOUR_SHIFT = 14
_MAX_UNSURE = 5
_LIVE_PREFIX = "lv:"
_ISO = "%Y-%m-%dT%H:%M:%SZ"
_VIDEO_EXTENSIONS = {"com.apple.quicktime-movie": ".MOV", "public.mpeg-4": ".MP4"}


@dataclass(frozen=True)
class Download:
    """One file to fetch.

    Attributes:
        asset: The icloudpy asset
        rel_path: Where it goes, relative to the photos destination
        version: ``original`` (the photo, or a movie) or ``live_video`` (a Live Photo's video)
        mtime: Capture time, else the date it was added, for the file's modification time
        size: Declared size in bytes, or None
    """

    asset: Any
    rel_path: str
    version: str = "original"
    mtime: datetime | None = None
    size: int | None = None


@dataclass
class Plan:
    """What to download and what each album's manifest should say.

    Attributes:
        downloads: Files to fetch
        items: Each planned album's manifest items, in album order
        unsure: Photos that might match a library photo (same second, another
            name; or same name, time off by whole hours). They are downloaded
            now; a later visual check may find them to be library copies.
        broken: How many assets of each album could not be read; they are left
            without a file and tried again next cycle, and the rest of the album goes on
    """

    downloads: list[Download] = field(default_factory=list)
    items: dict[str, list[ManifestItem]] = field(default_factory=dict)
    unsure: list[tuple[Any, Entry]] = field(default_factory=list)
    broken: dict[str, int] = field(default_factory=dict)


def iso(moment: datetime | None) -> str | None:
    """UTC ``YYYY-MM-DDTHH:MM:SSZ`` for a datetime, None for None (naive times are UTC)."""
    if moment is None:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).astimezone(UTC).strftime(_ISO)


def _second(moment: datetime | None) -> int | None:
    """Whole seconds since the epoch, or None when there is no capture time."""
    if moment is None:
        return None
    return int((moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp())


def second_of_iso(text: str | None) -> int | None:
    """Inverse of ``iso`` for the ``taken`` of a manifest item."""
    try:
        return int(datetime.strptime(text, _ISO).replace(tzinfo=UTC).timestamp())  # noqa: DTZ007
    except TypeError, ValueError:
        return None


def same_name(left: str, right: str) -> bool:
    """File name stems compare as NFC text, ignoring case."""
    return unicodedata.normalize("NFC", left).casefold() == unicodedata.normalize("NFC", right).casefold()


def photo_keys(fingerprint: str | None, second: int | None, size: int | None) -> list[str]:
    """The keys that say two files are the same photo: its fingerprint, or capture second and size."""
    keys = []
    if fingerprint:
        keys.append(f"fp:{fingerprint}")
    if second is not None and size is not None:
        keys.append(f"ts:{second}:{size}")
    return keys


def _name_key(second: int | None, stem: str) -> str | None:
    """Key for "same second and name", used to flag a possible duplicate of a different size."""
    return None if second is None else f"nm:{second}:{stem.casefold()}"


def register(
    known: dict[str, str],
    fingerprint: str | None,
    second: int | None,
    size: int | None,
    stem: str,
    path: str,
    live_video: str | None = None,
) -> None:
    """Record that ``path`` holds this photo, so another album's copy can point at it.

    A Live Photo's video is remembered under ``lv:<path>``, so a copy that points at the still
    can point at the video too.
    """
    for key in [*photo_keys(fingerprint, second, size), _name_key(second, stem)]:
        if key:
            known.setdefault(key, path)
    if live_video:
        known.setdefault(f"{_LIVE_PREFIX}{path}", live_video)


def known_from_items(items: Iterable[ManifestItem]) -> dict[str, str]:
    """The files the album folders already hold, from manifest items.

    Only items whose file sits in the Shared Albums folder count; a library
    file is looked up in the photo index instead.
    """
    known: dict[str, str] = {}
    prefix = f"{SHARED_ALBUMS_FOLDER}/"
    for item in items:
        if item.file and item.file.startswith(prefix) and not item.in_library:
            stem = os.path.splitext(os.path.basename(item.file))[0]
            register(known, item.fingerprint, second_of_iso(item.taken), item.size, stem, item.file, item.live_video)
    return known


class Library:
    """The household's library photos, as the photo index describes them, for matching.

    Used by the plan (is this album photo already in a library?) and by the reconcile
    (is it now?). Only files that are really there and not empty count, and only
    ``original`` entries are matched.
    """

    def __init__(self, index: PhotoIndex | None, root: str | None):
        """Create a view of ``index``; ``root`` is the photos destination (None skips the file checks)."""
        self.index = index
        self.root = root

    def usable(self, entries: list[Entry]) -> list[Entry]:
        """Entries whose file really is there and not empty (always true without a root)."""
        if self.root is None:
            return entries
        found = []
        for entry in entries:
            try:
                if os.path.getsize(os.path.join(self.root, entry.path)) > 0:
                    found.append(entry)
            except OSError:
                continue
        return found

    @staticmethod
    def best(entries: list[Entry]) -> Entry:
        """The library copy with the most pixels (then the first path, for a stable choice)."""
        return min(entries, key=lambda e: (-e.pixels, e.path))

    def match(self, fingerprint: str | None, second: int | None, stem: str, kind: str) -> tuple[Entry, str] | None:
        """Tier 1 (fingerprint), then tier 2 (capture second, name and kind), against original files only.

        Tier 2 skips an edited library photo: an album shows the edit, and the library keeps only
        the original, so standing in for the album copy would lose the edit. A fingerprint match
        is the album's own original, so an edit made later in the library does not matter.
        """
        if self.index is None:
            return None
        if MATCH_BY_FINGERPRINT and fingerprint:
            found = self.usable(self.index.by_fingerprint(fingerprint, variant="original"))
            if found:
                return self.best(found), MATCH_FINGERPRINT
        if second is not None:
            found = [
                e
                for e in self.usable(self.index.by_second(second, variant="original"))
                if e.kind == kind and not e.edited and same_name(e.stem, stem)
            ]
            if found:
                return self.best(found), MATCH_TIME_AND_NAME
        return None

    def unsure(self, second: int | None, stem: str, kind: str) -> list[Entry]:
        """Library photos that might be this one: same second, another name; or same name, off by whole hours.

        Returns:
            Up to ``_MAX_UNSURE`` candidates, the ones with the most pixels first
        """
        if self.index is None or second is None:
            return []
        same_second = [
            e for e in self.usable(self.index.by_second(second, variant="original")) if e.kind == kind and not e.edited
        ]
        found = [e for e in same_second if not same_name(e.stem, stem)]
        for hours in range(1, _MAX_HOUR_SHIFT + 1):
            for shifted in (second - hours * 3600, second + hours * 3600):
                found.extend(
                    e
                    for e in self.usable(self.index.by_second(shifted, variant="original"))
                    if e.kind == kind and not e.edited and same_name(e.stem, stem)
                )
        return sorted(found, key=lambda e: (-e.pixels, e.path))[:_MAX_UNSURE]

    def live_video(self, entry: Entry) -> Entry | None:
        """The library video that belongs to a library Live Photo, when the library backs it up and it is there."""
        if self.index is None or not entry.asset_id:
            return None
        for candidate in self.usable(self.index.by_second(entry.taken, variant=LIVE_VIDEO)):
            if candidate.library == entry.library and candidate.asset_id == entry.asset_id:
                return candidate
        return None


class Planner:
    """Holds what one cycle has decided so far, album by album.

    Albums are planned one at a time, in the order Apple lists them, so the first
    album that holds a photo gets the file and the later ones point at it.
    """

    def __init__(self, index: PhotoIndex | None, existing: dict[str, str], root: str | None):
        """Start a cycle from the photo index and the album files already on disk (see ``known_from_items``)."""
        self.library = Library(index, root)
        self.root = root
        self.known = dict(existing)
        # Paths already spoken for: files of earlier cycles, and ones planned now.
        self.tracked = {path.casefold() for path in self.known.values()}
        self.plan = Plan()

    # -- paths

    def _claim(self, folder: str, filename: str, size: int | None) -> tuple[str, bool]:
        """A free path for a file, with `` (2)``, `` (3)`` added on a clash.

        Returns:
            The path relative to the photos destination, and whether a file of
            exactly the declared size already sits there that nothing else
            owns (a copy a lost manifest forgot), which is adopted, not fetched again.
        """
        stem, extension = os.path.splitext(filename)
        number = 1
        while True:
            name = filename if number == 1 else f"{stem} ({number}){extension}"
            rel = f"{folder}/{name}"
            number += 1
            if rel.casefold() in self.tracked:
                continue
            absolute = os.path.join(self.root, rel) if self.root else None
            if absolute and os.path.lexists(absolute):
                if size is not None and os.path.isfile(absolute) and os.path.getsize(absolute) == size:
                    self.tracked.add(rel.casefold())
                    return rel, True
                continue
            self.tracked.add(rel.casefold())
            return rel, False

    @staticmethod
    def _live_extension(live: dict[str, Any]) -> str:
        """The extension of a Live Photo's video, from its type; ``.MOV`` when unsure."""
        return _VIDEO_EXTENSIONS.get(live.get("type"), ".MOV")

    def _queue_video(self, asset: Any, live: dict[str, Any], mtime: datetime | None, folder: str, still_rel: str) -> str:
        """Claim a path for a Live Photo's video, named after its still, and queue the download.

        Returns:
            The video's path relative to the photos destination
        """
        video_name = f"{os.path.splitext(os.path.basename(still_rel))[0]}{self._live_extension(live)}"
        live_rel, adopted = self._claim(folder, video_name, live.get("size"))
        if not adopted:
            self.plan.downloads.append(Download(asset, live_rel, "live_video", mtime, live.get("size")))
        return live_rel

    # -- one asset

    def asset(self, album_folder: str, asset: Any) -> ManifestItem:
        """Decide one asset: point at a known file, point at a library file, or queue a download.

        Everything is read from the asset first, so an asset that cannot be read fails
        before anything is claimed or queued.
        """
        fingerprint = asset.fingerprint
        created = asset.created
        live = asset.live_video
        second = _second(created)
        size = asset.size
        kind = "video" if asset.item_type == "movie" else "photo"
        default_extension = ".MOV" if kind == "video" else ".JPG"
        digest = hashlib.sha1(str(asset.id).encode(), usedforsecurity=False).hexdigest()[:8]
        filename = clean_file_name(asset.filename, f"Untitled-{digest}{default_extension}")
        stem = os.path.splitext(filename)[0]
        facts = {
            "id": asset.id,
            "added": iso(asset.added_date),
            "taken": iso(created),
            "kind": kind,
            "fingerprint": fingerprint,
            "size": size,
        }
        mtime = created or asset.added_date
        folder = f"{SHARED_ALBUMS_FOLDER}/{album_folder}"

        for key in photo_keys(fingerprint, second, size):
            if key in self.known:
                still = self.known[key]
                live_rel = self.known.get(f"{_LIVE_PREFIX}{still}")
                if live_rel is None and live:
                    # The still is here but its video is not (never fetched, or deleted).
                    live_rel = self._queue_video(asset, live, mtime, os.path.dirname(still), still)
                    self.known[f"{_LIVE_PREFIX}{still}"] = live_rel
                self.plan.unsure.extend((asset, e) for e in self.library.unsure(second, stem, kind))
                return ManifestItem(file=still, live_video=live_rel, **facts)

        library = self.library.match(fingerprint, second, stem, kind)
        if library is not None:
            entry, how = library
            live_rel = None
            if live:
                # The library usually keeps no video of its own, so the album's video is kept.
                own = self.library.live_video(entry)
                live_rel = own.path if own else self._queue_video(asset, live, mtime, folder, filename)
            return ManifestItem(file=entry.path, live_video=live_rel, in_library=True, match=how, **facts)

        duplicate = _name_key(second, stem) in self.known
        self.plan.unsure.extend((asset, e) for e in self.library.unsure(second, stem, kind))

        rel, adopted = self._claim(folder, filename, size)
        if not adopted:
            self.plan.downloads.append(Download(asset, rel, "original", mtime, size))
        live_rel = self._queue_video(asset, live, mtime, folder, rel) if live else None
        register(self.known, fingerprint, second, size, stem, rel, live_rel)
        return ManifestItem(
            file=rel,
            live_video=live_rel,
            match=MATCH_POSSIBLE_DUPLICATE if duplicate else None,
            **facts,
        )

    def plan_album(self, guid: str, folder: str, assets: list[Any], names: dict[str, str] | None = None) -> Plan:
        """Plan one listed album.

        Args:
            guid: The album's id
            folder: Its folder under ``Shared Albums/``
            assets: Its assets as listed
            names: First name of each person id, to say who added a photo

        Returns:
            The plan for this album only: its downloads, its manifest items, and the
            unsure pairs. The album is not marked removed or written here. An asset that
            cannot be read gets an item with no file (so it is not mistaken for a
            removed one) and is counted in ``broken``; it never stops the album.
        """
        self.plan = Plan()
        items = []
        for asset in sorted(assets, key=_position):
            try:
                item = self.asset(folder, asset)
                who = (names or {}).get(asset.contributed_by)
                items.append(replace(item, added_by=who) if who else item)
            except Exception as e:  # noqa: BLE001 - one odd asset must not stop the cycle
                LOGGER.warning(f"A Shared Album photo could not be read and will be tried again: {type(e).__name__}")
                self.plan.broken[guid] = self.plan.broken.get(guid, 0) + 1
                try:
                    items.append(ManifestItem(id=str(asset.id), file=None))
                except Exception:  # noqa: BLE001, S110 - without an id there is nothing to record
                    pass
        self.plan.items[guid] = items
        return self.plan


def _position(asset: Any) -> tuple[bool, int]:
    """Sort key for album order; an asset whose position cannot be read goes last."""
    try:
        return asset.position is None, asset.position or 0
    except Exception:  # noqa: BLE001 - the asset is handled (and counted) when it is planned
        return True, 0
