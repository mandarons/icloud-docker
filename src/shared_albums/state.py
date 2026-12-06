"""Shared Albums state: which albums are known, their folders, and the change cursor.

Lives at ``/config/shared-albums.json`` beside the other state files. Album
objects come from icloudpy and are used here by their attributes only:
``guid``, ``name`` and ``owner_first_name``.
"""

from __future__ import annotations

import json
import os
import re
import stat
import unicodedata
from dataclasses import asdict, dataclass, field, fields
from typing import Any

from src import get_logger
from src.shared_albums import atomic_write, set_aside, state_file_path
from src.shared_albums.manifest import manifest_path, read_manifest

LOGGER = get_logger()

STATE_FILENAME = "shared-albums.json"
FORMAT_VERSION = 1
FALLBACK_FOLDER_NAME = "Untitled album"
_MAX_FOLDER_NAME = 120
# Characters a filesystem (or an SMB share) cannot hold, plus control characters.
_UNSAFE = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')


@dataclass
class AlbumState:
    """What this backup knows about one album.

    Attributes:
        guid: Apple's album id
        name: The album's name as of the last cycle
        folder: Folder under ``Shared Albums/`` (also the manifest's name, plus ``.json``)
        ctag: Change tag from the last complete listing; None until one succeeds
        owner: Owner's first name, when known
        created: When the owner made the album (ISO date-time from Apple), or None
        added: Date this backup first saw the album. Never changes.
        removed: Date the album disappeared from iCloud; cleared if it comes back
    """

    guid: str
    name: str
    folder: str
    ctag: str | None
    owner: str | None
    created: str | None
    added: str
    removed: str | None = None


@dataclass
class SharedAlbumsState:
    """The change cursor and every album ever seen, kept after it disappears."""

    path: str = field(default_factory=lambda: state_file_path(STATE_FILENAME))
    rootctag: str | None = None
    albums: dict[str, AlbumState] = field(default_factory=dict)
    # Consecutive cycles an asset's file failed to download, by asset id: {"count": n, "reason": why}.
    failures: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Files this feature downloaded, relative to the photos destination. Only these can ever be
    # removed by a reconcile; a file the plan adopted (it was already there) is never in the set.
    written: set[str] = field(default_factory=set)
    # Visual checks, by "<album asset id>|<library asset id>": True when the two look the same.
    pairs: dict[str, bool] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | None = None, manifests_root: str | None = None) -> SharedAlbumsState:
        """Read the state; an empty one when the file is missing.

        A corrupt or other-version file is moved aside as ``<name>.corrupt`` and
        the state starts over, so the next cycle re-lists everything rather
        than stopping. Nothing is ever deleted because of it. An I/O error
        other than "not found" is raised, not mistaken for an empty state.

        When the state starts over (missing or unreadable) and ``manifests_root``
        is given, each album that has a manifest there is brought back with the
        ``created``, ``added`` and ``removed`` dates, name, owner and folder its
        manifest holds, so a lost state does not re-stamp them. Its change tag
        is left empty, so it is listed again.

        Args:
            path: State file (defaults to ``/config/shared-albums.json``)
            manifests_root: The ``Shared Albums`` directory, to recover dates from
        """
        path = path or state_file_path(STATE_FILENAME)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return cls(path=path, albums=recover_albums(manifests_root))
        except ValueError:
            data = None
        try:
            if data is None or data["version"] != FORMAT_VERSION:
                msg = "unreadable shared albums state"
                raise ValueError(msg)
            known = {f.name for f in fields(AlbumState)}
            albums = {
                str(guid): AlbumState(**{k: v for k, v in raw.items() if k in known})
                for guid, raw in data["albums"].items()
            }
            return cls(
                path=path,
                rootctag=data["rootctag"],
                albums=albums,
                failures=dict(data["failures"]),
                written=set(data["written"]),
                pairs=dict(data["pairs"]),
            )
        except ValueError, KeyError, TypeError, AttributeError:
            LOGGER.warning("The Shared Albums state file could not be read; starting over and keeping a copy.")
            if not set_aside(path):
                LOGGER.warning("Could not set the unreadable Shared Albums state file aside.")
            return cls(path=path, albums=recover_albums(manifests_root))

    def save(self) -> None:
        """Write the state atomically and durably."""
        data: dict[str, Any] = {
            "version": FORMAT_VERSION,
            "rootctag": self.rootctag,
            "albums": {guid: asdict(album) for guid, album in sorted(self.albums.items())},
            "failures": dict(sorted(self.failures.items())),
            "written": sorted(self.written),
            "pairs": dict(sorted(self.pairs.items())),
        }
        text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        atomic_write(self.path, text.encode("utf-8"))


def recover_albums(root: str | None) -> dict[str, AlbumState]:
    """Rebuild album records from the manifests on disk.

    Args:
        root: The ``Shared Albums`` directory, or None to recover nothing

    Returns:
        Albums by guid, from every manifest that names its album id and its
        added date. A manifest that cannot be read is skipped and left alone.
    """
    albums: dict[str, AlbumState] = {}
    if root is None:
        return albums
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return albums
    for name in names:
        path = os.path.join(root, name)
        if not name.endswith(".json") or not os.path.isfile(path):
            continue
        try:
            data = read_manifest(path, set_aside=False)
        except OSError:
            continue
        if data is None or not isinstance(data.get("id"), str) or not isinstance(data.get("added"), str):
            continue
        folder = name[: -len(".json")]
        albums.setdefault(
            data["id"],
            AlbumState(
                guid=data["id"],
                name=data.get("album") or folder,
                folder=folder,
                ctag=None,
                owner=data.get("owner"),
                created=data.get("created"),
                added=data["added"],
                removed=data.get("removed"),
            ),
        )
    return albums


def clean_folder_name(name: str | None) -> str:
    """Make an album name safe to use as a folder name.

    Characters a filesystem cannot hold become ``_``, the result is NFC
    normalized and trimmed, and an empty or dot-only name gets a fixed
    fallback. Apostrophes, spaces and non-Latin letters are kept.
    """
    cleaned = _UNSAFE.sub("_", unicodedata.normalize("NFC", name or ""))
    cleaned = " ".join(cleaned.split())[:_MAX_FOLDER_NAME].strip(" .")
    return cleaned or FALLBACK_FOLDER_NAME


def clean_file_name(name: str | None, fallback: str) -> str:
    """Make a file name from Apple safe to write.

    Only the last path component is kept, characters a filesystem cannot hold
    become ``_``, and the result is NFC normalized. Nothing is shortened except
    for stray spaces, so extensions survive.

    Args:
        name: The name Apple gave, or None
        fallback: Used when nothing usable is left
    """
    cleaned = _UNSAFE.sub("_", unicodedata.normalize("NFC", (name or "").replace("\\", "/").rsplit("/", 1)[-1]))
    cleaned = cleaned.strip(" .")
    return cleaned or fallback


def assign_folder(state: SharedAlbumsState, album: Any) -> str:
    """Choose the album's folder name under ``Shared Albums/``.

    An album that is already known and has not been renamed keeps its folder.
    Otherwise the cleaned name is used, and when another album already holds
    it (compared without regard to case, as macOS and SMB shares do) the
    owner's first name is added, then ``(2)``, ``(3)`` and so on. Folders of
    albums that have disappeared stay reserved. Nothing is changed in
    ``state``; the caller records the result and renames on disk.

    Args:
        state: The known albums
        album: Album from icloudpy (``guid``, ``name``, ``owner_first_name``)

    Returns:
        The folder, relative to ``Shared Albums/``
    """
    known = state.albums.get(album.guid)
    if known is not None and known.name == album.name:
        return known.folder
    # Every folder and every manifest name (``<folder>.json``) another album holds.
    taken = set()
    for guid, other in state.albums.items():
        if guid != album.guid:
            taken.update((other.folder.casefold(), f"{other.folder}.json".casefold()))
    base = clean_folder_name(album.name)
    owner = clean_folder_name(album.owner_first_name) if album.owner_first_name else None
    candidates = [base, f"{base} ({owner})"] if owner else [base]
    for candidate in candidates:
        if not _clashes(candidate, taken):
            return candidate
    number = 2
    while _clashes(f"{candidates[-1]} ({number})", taken):
        number += 1
    return f"{candidates[-1]} ({number})"


def _clashes(folder: str, taken: set[str]) -> bool:
    """Whether this folder, or its manifest, would land on a name another album holds.

    An album called ``Foo.json`` has a folder named like ``Foo``'s manifest, and
    ``Foo``'s manifest is named like its folder, so both directions count.
    """
    return folder.casefold() in taken or f"{folder}.json".casefold() in taken


def rename_on_disk(root: str, old: str, new: str) -> bool:
    """Move an album's folder and manifest to a new name.

    Args:
        root: The ``Shared Albums`` directory
        old: Current folder name
        new: New folder name

    Returns:
        True when the album now lives at ``new``: including when there was
        nothing on disk to move, and when the move was already done (nothing
        left under ``old`` and something under ``new``), which is what a crash
        between the move and saving the state leaves behind. False, with
        nothing changed, when the target folder or manifest already exists
        beside an ``old`` that is still there, or a move failed; the caller
        keeps ``old``.
    """
    if old == new:
        return True
    pairs = [
        (os.path.join(root, old), os.path.join(root, new), os.path.isdir),
        (manifest_path(root, old), manifest_path(root, new), _is_regular_file),
    ]
    targets_exist = any(os.path.lexists(target) for _, target, _ in pairs)
    if targets_exist and not any(is_ours(source) for source, _, is_ours in pairs):
        return True
    if targets_exist:
        return False
    moved: list[tuple[str, str]] = []
    try:
        for source, target, is_ours in pairs:
            # A folder of another album can be named like this album's manifest
            # (an album called "Foo.json"); only a plain file is the manifest.
            if is_ours(source):
                os.rename(source, target)
                moved.append((source, target))
    except OSError as e:
        LOGGER.warning(f"Could not rename a Shared Album folder: {e!s}")
        for source, target in reversed(moved):
            try:
                os.rename(target, source)
            except OSError as undo_error:
                LOGGER.warning(f"Could not undo a partial Shared Album rename: {undo_error!s}")
        return False
    return True


def _is_regular_file(path: str) -> bool:
    """True for a plain file, not a folder, link or anything else."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False
