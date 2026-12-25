"""Keeping exactly one local copy of each photo as the libraries change.

A photo in a Shared Album is downloaded when no library holds it. When a library
later does (you saved it from the album), the library copy is the better file
(album copies are re-encoded to about 2048 px), so the album copy goes and the
manifest points at the library file instead. If the library copy is deleted
again, ``step`` lists the album again and downloads the album copy (see
``step._force_lost_files``); this module only ever removes, never fetches, and
it never works on a file the step downloaded in the same cycle, so the two
cannot chase each other.

This is the only place in the feature that deletes anything, so every guard is
here and every one of them has to hold:

- the file is one this feature wrote (recorded in ``state.written`` when it was
  downloaded; a file the plan merely adopted is never in that set), is still the
  size it was downloaded at, and is inside the Shared Albums folder;
- every manifest item that points at it matches a library ``original`` by
  fingerprint (when ``MATCH_BY_FINGERPRINT``), by capture second and name, or by
  a visual check that already said yes and where the library copy has the same
  name and a capture time off by whole hours (a time zone). A look alone never
  decides otherwise: burst frames taken in one second look alike and are different
  photos, so a same-second look-alike with another name only leaves the manifest
  item marked ``possible duplicate``;
- that library file is there, is a regular file, is not empty and is not the album copy itself
  (the same file once links and case are resolved), checked now;
- ``safe`` is true: the photo index covers every library that is backed up, with
  none failed or still being indexed;
- it goes through the recycle bin when one is configured.

A Live Photo's video is kept unless the library photo has a video of its own.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from src import get_logger
from src.shared_albums import SHARED_ALBUMS_FOLDER
from src.shared_albums.manifest import MATCH_LOOKED_THE_SAME, MATCH_POSSIBLE_DUPLICATE
from src.shared_albums.plan import Library, same_name, second_of_iso

if TYPE_CHECKING:
    from collections.abc import Collection

    from src.shared_albums.manifest import ManifestItem
    from src.shared_albums.photo_index import Entry, PhotoIndex
    from src.shared_albums.state import SharedAlbumsState

LOGGER = get_logger()

# "IMG_1 (2)" is "IMG_1" that the plan renamed because of a clash.
_CLASH_SUFFIX = re.compile(r" \(\d+\)$")


@dataclass(frozen=True)
class Match:
    """The library copy of a photo and how it was recognised."""

    entry: Entry
    how: str
    removes: bool = True


@dataclass
class ReconcileResult:
    """What a reconcile did.

    Attributes:
        repointed: Manifest items now pointing at a library file
        removed: Files taken out of the album folders (video files included)
        changed: Guids of the albums whose items changed
    """

    repointed: int = 0
    removed: int = 0
    changed: set[str] = field(default_factory=set)


def _stem_of(path: str) -> str:
    """A file's name without its extension or a clash suffix."""
    return _CLASH_SUFFIX.sub("", os.path.splitext(os.path.basename(path))[0])


def _match(item: ManifestItem, library: Library, state: SharedAlbumsState) -> Match | None:
    """The library original that is this item's photo, or None."""
    second = second_of_iso(item.taken)
    stem = _stem_of(item.file or "")
    kind = item.kind or "photo"
    found = library.match(item.fingerprint, second, stem, kind)
    if found is not None:
        return Match(*found)
    hint = None
    for entry in library.unsure(second, stem, kind):
        if entry.asset_id and state.pairs.get(f"{item.id}|{entry.asset_id}") is True:
            if _is_time_zone_shift(entry, second, stem):
                return Match(entry, MATCH_LOOKED_THE_SAME)
            hint = Match(entry, MATCH_POSSIBLE_DUPLICATE, removes=False)
    return hint


def _is_time_zone_shift(entry: Entry, second: int | None, stem: str) -> bool:
    """Whether a library copy is this photo with its capture time moved by whole hours: same name, not same second."""
    return second is not None and entry.taken != second and (entry.taken - second) % 3600 == 0 and same_name(entry.stem, stem)


def _is_ours_to_remove(root: str, path: str, state: SharedAlbumsState, just_written: Collection[str]) -> bool:
    """Whether a path may be removed at all: ours, from an earlier cycle, inside Shared Albums."""
    if path not in state.written or path in just_written:
        return False
    albums = os.path.realpath(os.path.join(root, SHARED_ALBUMS_FOLDER))
    target = os.path.realpath(os.path.join(root, path))
    return target.startswith(albums + os.sep)


def _regular_and_not_empty(root: str, path: str) -> bool:
    """Whether a path is a plain file that is there and not empty, checked now."""
    full = os.path.join(root, path)
    try:
        return os.path.isfile(full) and not os.path.islink(full) and os.path.getsize(full) > 0
    except OSError:
        return False


def _is_same_file(root: str, first: str, second: str) -> bool:
    """Whether two photos-relative paths are one file once links and case are resolved."""
    return os.path.realpath(os.path.join(root, first)).casefold() == os.path.realpath(os.path.join(root, second)).casefold()


def _is_unchanged(root: str, path: str, sizes: list[int | None]) -> bool:
    """Whether the album copy is still the size it was downloaded at (someone may have replaced it)."""
    try:
        actual = os.path.getsize(os.path.join(root, path))
    except OSError:
        return False
    return all(size is None or size == actual for size in sizes)


def _remove(root: str, path: str, recycle_bin: Any) -> bool:
    """Take a file out of the photos folder: into the recycle bin when there is one, else delete it."""
    full = os.path.join(root, path)
    try:
        if recycle_bin:
            recycle_bin.discard(full, root)
        else:
            os.remove(full)
    except OSError as e:
        LOGGER.warning(f"Shared Albums could not remove an album copy, leaving it: {type(e).__name__}")
        return False
    return True


def reconcile(  # noqa: PLR0913 - one argument per guard
    state: SharedAlbumsState,
    items_by_guid: dict[str, list[ManifestItem]],
    index: PhotoIndex | None,
    root: str,
    recycle_bin: Any,
    safe: bool,
    just_written: Collection[str] = frozenset(),
) -> tuple[ReconcileResult, dict[str, list[ManifestItem]]]:
    """Replace album copies with the library originals that now exist.

    Args:
        state: Which files this feature wrote, and the visual-check verdicts
        items_by_guid: Every album's manifest items, as just written
        index: The household's library photos; None means nothing can be matched
        root: The photos destination
        recycle_bin: The Photos recycle bin when configured, else None
        safe: The index is complete for every backed-up library; nothing is removed otherwise
        just_written: Files downloaded this cycle, which are left for the next one

    Returns:
        The result, and the items with matched ones repointed. ``items_by_guid``
        itself is not changed; ``state.written`` loses the files removed.
    """
    items = {guid: list(found) for guid, found in items_by_guid.items()}
    result = ReconcileResult()
    if not safe or index is None or not state.written:
        return result, items

    library = Library(index, root)
    stills: dict[str, list[tuple[str, int]]] = {}
    videos: dict[str, list[tuple[str, int]]] = {}
    for guid, found in items.items():
        for position, item in enumerate(found):
            if item.file and not item.in_library and _is_ours_to_remove(root, item.file, state, just_written):
                stills.setdefault(item.file, []).append((guid, position))
            if item.live_video and _is_ours_to_remove(root, item.live_video, state, just_written):
                videos.setdefault(item.live_video, []).append((guid, position))

    # Decide with the items as they are now, before any is repointed.
    matches = {
        ref: _match(items[ref[0]][ref[1]], library, state)
        for refs in (*stills.values(), *videos.values())
        for ref in refs
    }

    for path, refs in stills.items():
        found = [matches[ref] for ref in refs]
        for ref, m in zip(refs, found, strict=True):
            if m is not None and not m.removes and items[ref[0]][ref[1]].match is None:
                items[ref[0]][ref[1]] = replace(items[ref[0]][ref[1]], match=m.how)
                result.changed.add(ref[0])
        if any(m is None or not m.removes for m in found):
            continue
        if not _is_unchanged(root, path, [items[g][i].size for g, i in refs]):
            continue
        if not all(_regular_and_not_empty(root, m.entry.path) for m in found):
            continue
        if any(_is_same_file(root, path, m.entry.path) for m in found):
            continue  # the "library copy" is the album copy itself; removing it would lose the photo
        if not _remove(root, path, recycle_bin):
            continue
        state.written.discard(path)
        result.removed += 1
        for (guid, position), m in zip(refs, found, strict=True):
            items[guid][position] = replace(items[guid][position], file=m.entry.path, in_library=True, match=m.how)
            result.repointed += 1
            result.changed.add(guid)

    for path, refs in videos.items():
        own = [library.live_video(m.entry) if (m := matches[ref]) and m.removes else None for ref in refs]
        if any(entry is None for entry in own) or not all(_regular_and_not_empty(root, e.path) for e in own):
            continue
        if any(_is_same_file(root, path, e.path) for e in own):
            continue
        if not _remove(root, path, recycle_bin):
            continue
        state.written.discard(path)
        result.removed += 1
        for (guid, position), entry in zip(refs, own, strict=True):
            items[guid][position] = replace(items[guid][position], live_video=entry.path)
            result.changed.add(guid)

    if result.removed:
        LOGGER.info(
            f"Shared Albums: replaced {result.repointed} album copies with library originals "
            f"({result.removed} files removed).",
        )
    return result, items
