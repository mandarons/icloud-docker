"""Index of the household's library photos, for matching Shared Album photos.

The photo pass already holds everything the index needs (capture time, name,
kind, fingerprint, size and the path it computed), so building it costs no
file reads. It is written only when ``photos.shared_albums`` is on; when it is
off there is no recorder and the photo pass does nothing extra.

Paths are stored relative to the photos destination so a moved mount does not
break them. Only the ``original`` files (and a Live Photo's video) are indexed:
an edit, a thumbnail or a medium copy is not "the library copy" of anything.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import threading
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from src import get_logger
from src.photo_path_utils import photo_has_edit
from src.shared_albums import atomic_write, state_file_path

if TYPE_CHECKING:
    from collections.abc import Iterator

LOGGER = get_logger()

INDEX_FILENAME = "photo-index.json"
FORMAT_VERSION = 5
# The file sizes worth indexing. A Live Photo's own video is indexed too, under the
# variant "live_video", so a reconcile can tell that a library copy has a video of its
# own; photo lookups never return it.
INDEXED_VARIANTS = ("original", "live_video_original")
ORIGINAL = "original"
LIVE_VIDEO = "live_video"
# Anything this early is a missing date (iCloudPy falls back to the epoch), not a capture time.
_MIN_CAPTURE_SECOND = 86400


@dataclass(frozen=True)
class Entry:
    """One library file a Shared Album photo can match.

    Attributes:
        library: Library the photo came from
        path: File path, relative to the photos destination
        taken: Capture time in whole seconds since the epoch
        stem: File name without its extension
        kind: ``photo`` or ``video``
        fingerprint: Apple's fingerprint of the original, when it has one
        pixels: Width times height of the original, 0 when unknown
        variant: Which file this is: ``original`` or ``live_video`` (a Live Photo's video)
        asset_id: The library asset's id (its master record name); a Live Photo's video carries its still's
        edited: The library photo has an edit, so its original is not what an album shows
    """

    library: str
    path: str
    taken: int
    stem: str
    kind: str
    fingerprint: str | None
    pixels: int
    variant: str = ORIGINAL
    asset_id: str = ""
    edited: bool = False


class PhotoIndex:
    """Library photos by capture second and by fingerprint."""

    def __init__(self, path: str):
        """Create an empty index that saves to ``path``."""
        self.path = path
        self._by_second: dict[int, list[Entry]] = {}
        self._by_fingerprint: dict[str, list[Entry]] = {}
        self._complete: set[str] = set()

    def add(self, entry: Entry) -> None:
        """Record one library file. Adding the same library and path again is a no-op."""
        found = self._by_second.setdefault(entry.taken, [])
        if any(e.library == entry.library and e.path == entry.path for e in found):
            return
        found.append(entry)
        if entry.fingerprint:
            self._by_fingerprint.setdefault(entry.fingerprint, []).append(entry)

    def by_fingerprint(self, fingerprint: str, variant: str | None = None) -> list[Entry]:
        """Entries whose original has this fingerprint; ``variant="original"`` skips edits."""
        found = self._by_fingerprint.get(fingerprint, [])
        return [e for e in found if variant is None or e.variant == variant]

    def by_second(self, second: int, variant: str | None = None) -> list[Entry]:
        """Entries captured in this whole second; ``variant="original"`` skips edits."""
        found = self._by_second.get(second, [])
        return [e for e in found if variant is None or e.variant == variant]

    def mark_complete(self, libraries: set[str]) -> None:
        """Say which libraries the pass that built this index finished."""
        self._complete = set(libraries)

    def complete_for(self, libraries: set[str]) -> bool:
        """True only when the last photo pass finished every one of ``libraries``."""
        return set(libraries) <= self._complete

    def save(self) -> None:
        """Write the index atomically."""
        entries = [asdict(e) for _, found in sorted(self._by_second.items()) for e in found]
        data = {"version": FORMAT_VERSION, "complete": sorted(self._complete), "entries": entries}
        atomic_write(self.path, json.dumps(data, separators=(",", ":")).encode("utf-8"))

    @classmethod
    def load(cls, path: str) -> PhotoIndex | None:
        """Read an index; None when the file is missing, corrupt or another version."""
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if data["version"] != FORMAT_VERSION:
                return None
            index = cls(path)
            index._complete = {str(name) for name in data["complete"]}
            for raw in data["entries"]:
                index.add(Entry(**raw))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
        return index


def default_path() -> str:
    """Where the photo index lives, beside the other state files."""
    return state_file_path(INDEX_FILENAME)


def _pixels(photo) -> int:
    """Width times height of the original, 0 when iCloud does not say."""
    try:
        width, height = photo.dimensions
        return int(width) * int(height)
    except (KeyError, TypeError, ValueError):
        return 0


class Recorder:
    """Fills a photo index during one photo pass.

    One recorder belongs to one pass. It remembers whether any download failed,
    because then the index cannot vouch for the completeness of any library.
    """

    def __init__(self, index: PhotoIndex, root: str | None = None):
        """Create a recorder.

        Args:
            index: Index to fill
            root: Photos destination; recorded paths are stored relative to it
        """
        self.index = index
        self.root = root
        self.library: str | None = None
        self.failed = False
        self._lock = threading.Lock()

    def set_library(self, library: str) -> None:
        """Name the library the photos collected next belong to."""
        self.library = library

    def note_failure(self) -> None:
        """A download in this pass failed, so no library is complete."""
        self.failed = True

    def record(self, photo, file_size: str, path: str, library: str | None = None) -> None:
        """Record a library file that is on disk and verified.

        Only the original and a Live Photo's video are indexed. Nothing is recorded for a
        photo without a capture time. Never raises: a record the index cannot
        read is simply not matched.

        Args:
            photo: Photo object from iCloudPy
            file_size: The size variant the file is
            path: The file's path as the photo pass computed it
            library: Library it belongs to (defaults to the current one)
        """
        library = library or self.library
        if library is None or file_size not in INDEXED_VARIANTS:
            return
        try:
            taken = photo.created
            if taken.timestamp() < _MIN_CAPTURE_SECOND:
                return
            fields = photo._master_record["fields"]  # noqa: SLF001 - no public accessor for the fingerprint
            fingerprint = (fields.get("resOriginalFingerprint") or {}).get("value")
            live = file_size == "live_video_original"
            entry = Entry(
                library=library,
                path=os.path.relpath(path, self.root) if self.root else path,
                taken=int(taken.timestamp()),
                stem=os.path.splitext(photo.filename)[0],
                kind="video" if live or photo.item_type == "movie" else "photo",
                fingerprint=fingerprint,
                pixels=_pixels(photo),
                variant=LIVE_VIDEO if live else file_size,
                asset_id=photo.id,
                edited=photo_has_edit(photo),
            )
            with self._lock:
                self.index.add(entry)
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError, OSError):
            LOGGER.debug("Photo index: skipped a photo whose details could not be read.")

    def finish(self, libraries: list[str], not_finished: set[str]) -> None:
        """End a successful pass: mark the libraries it completed, and save.

        A library counts as complete only if it did not fail or still index, and
        no download in the pass failed.

        Args:
            libraries: Libraries the pass synced
            not_finished: Those among them that failed or are still being indexed
        """
        done = set() if self.failed else {n for n in libraries if n not in not_finished}
        self.index.mark_complete(done)
        try:
            self.index.save()
        except OSError as e:
            LOGGER.warning(f"Could not write the photo index: {e!s}")


_CURRENT: contextvars.ContextVar[Recorder | None] = contextvars.ContextVar("shared_albums_recorder", default=None)


def current() -> Recorder | None:
    """The recorder of the photo pass running in this context, if any."""
    return _CURRENT.get()


@contextlib.contextmanager
def recording(recorder: Recorder | None) -> Iterator[None]:
    """Make ``recorder`` current for a photo pass, and clear it afterwards, even on error."""
    token = _CURRENT.set(recorder)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def set_library(library: str) -> None:
    """Name the library being synced, for the current recorder. No-op when off."""
    recorder = current()
    if recorder is not None:
        recorder.set_library(library)
