"""Listing only the albums that changed.

Listing an album is the slow part of Shared Albums (Apple signs download
URLs for every size of every asset), so a cycle reads the cheap change tags
first and re-lists only the albums whose tag moved. An album that cannot be
listed is left exactly as it was, so the next cycle tries it again and an
error can never delete or hide anything.

The service and its albums are icloudpy's ``SharedStreamsService`` and
``SharedAlbum``, used by their attributes only: ``changes(rootctag)``,
``views(albums)``, and per album ``guid``, ``name``, ``ctag`` and ``assets()``.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from src import get_logger

if TYPE_CHECKING:
    from collections.abc import Collection

    from src.shared_albums.state import SharedAlbumsState

LOGGER = get_logger()


@dataclass
class Listing:
    """What one cycle found.

    Attributes:
        seen: Albums Apple lists now, minus excluded ones, in Apple's order
        pending: The albums among ``seen`` whose assets have to be listed
        failed: Albums whose listing failed; nothing about them changes
        gone: Albums in the state that Apple no longer lists
        rootctag: The cursor to save once the whole cycle succeeds
    """

    seen: list[Any] = field(default_factory=list)
    pending: list[Any] = field(default_factory=list)
    failed: set[str] = field(default_factory=set)
    gone: set[str] = field(default_factory=set)
    rootctag: str | None = None

    def assets(self, album: Any) -> list[Any] | None:
        """List one pending album's assets, now.

        Albums are listed one at a time, each right before it is downloaded: Apple signs
        the download URLs while listing and they expire, so listing every album first
        and downloading afterwards would hand out dead URLs.

        Returns:
            The assets, or None when the listing failed (the album stays as it was)
        """
        try:
            return list(album.assets())
        except Exception as e:  # noqa: BLE001 - any failure leaves the album as it was
            LOGGER.warning(f"A Shared Album could not be listed this cycle and will be tried again: {type(e).__name__}")
            self.failed.add(album.guid)
            return None


def _excluded(album: Any, exclude: Collection[str]) -> bool:
    """Whether the album's name is in the exclude list (compared as NFC text)."""
    return bool(exclude) and unicodedata.normalize("NFC", album.name) in exclude


def needs_listing(album: Any, state: SharedAlbumsState, changed_ids: set[str]) -> bool:
    """Whether an album has to be listed again.

    That is so when it is new, when it came back after being removed, when its
    change tag moved or could not be read, or when Apple names it as changed.
    """
    known = state.albums.get(album.guid)
    return (
        known is None
        or known.removed is not None
        or known.ctag is None
        or album.ctag is None
        or album.ctag != known.ctag
        or album.guid in changed_ids
    )


def list_changes(service: Any, state: SharedAlbumsState, exclude: Collection[str]) -> Listing:
    """Read the albums and say which ones have to be listed.

    The album list always comes from a full ``changes(None)`` call, never from an
    answer to the saved cursor, which can name only the albums that moved: an album
    is "gone" only when a full list lacks it. The cursor call, when there is a
    cursor, only adds the albums Apple says changed. Without a cursor the change
    tags decide alone: the full call's change lists name every album, so reading
    them would re-list everything each cycle.

    Args:
        service: icloudpy's shared streams service
        state: What was saved last cycle; not modified here
        exclude: Album names (NFC) that are not backed up

    Returns:
        The listing. ``getchanges`` or the tag lookup failing raises, before
        anything has been listed, so a failed cycle changes nothing. An album
        whose name Apple did not give is left out of everything this cycle, so
        an exclude can never be bypassed by a nameless album.
    """
    full = service.changes(None)
    changed_ids = service.changes(state.rootctag).changed_ids if state.rootctag else set()
    service.views(full.albums)
    listing = Listing(rootctag=full.rootctag)
    for album in full.albums:
        if album.name is None or _excluded(album, exclude):
            continue
        listing.seen.append(album)
        if needs_listing(album, state, changed_ids):
            listing.pending.append(album)
    listed = {album.guid for album in full.albums}
    listing.gone = {
        guid
        for guid, known in state.albums.items()
        if guid not in listed
        and known.removed is None
        and not (exclude and unicodedata.normalize("NFC", known.name) in exclude)
    }
    return listing
