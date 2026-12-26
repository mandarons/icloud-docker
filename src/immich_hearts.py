"""Carry iCloud hearts into Immich.

Runs after the photo pass. Immich reads the folder this app writes, so a photo is
found by its path, never by time or name. A small ledger remembers every heart
seen, by path, so only a heart this step set is ever cleared, and one someone
cleared in Immich is not put back.

.. code-block:: yaml

    photos:
      immich:
        url: http://immich.example:2283
        folder: /photos                  # Immich's path of the photos destination
        api_key_file: /config/immich_api_key   # needs asset.read and asset.update
        hearts: dry_run                  # on, dry_run or off
        max_clears: 50                   # optional: more un-hearts than this at once clears none

A dry run only reads. Without a key it can still count the hearts in iCloud.

To take back every heart this step set, turn ``hearts`` to off or dry_run (while it
is on, the next pass would set them again), let a running pass finish, then run
``python -m src.immich_hearts undo``.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import requests

from src import (
    DEFAULT_CONFIG_FILE_PATH,
    ENV_CONFIG_FILE_PATH_KEY,
    config_parser,
    get_logger,
    read_config,
    web_signals,
)
from src.photo_path_utils import normalize_file_path

if TYPE_CHECKING:
    from collections.abc import Iterator

LOGGER = get_logger()

LEDGER_FILENAME = "immich-hearts.json"
# More un-hearts than this in one run looks like a bad listing, not a person.
MAX_CLEARS = 50
# Immich answers a lookup of 1000 paths (its limit) about as fast as one of 200;
# changes go out in smaller calls, which it asks for.
_FIND_BATCH = 1000
_BATCH = 200
_TIMEOUT = 60

# Ledger values: we set it, someone set it in Immich, we set it and someone
# cleared it there, or our write to it may not have finished (so the next run
# does what iCloud says now).
OURS, THEIRS, CLEARED, SETTING = "ours", "theirs", "cleared", "setting"


@dataclass(frozen=True)
class Settings:
    """The ``photos.immich`` settings once hearts are on."""

    write: bool
    url: str
    folder: str
    api_key_file: str
    max_clears: int


def settings(config: dict, *, undo: bool = False) -> Settings | None:
    """The setting, or None when it is off or not usable (which logs a warning).

    ``undo`` asks where Immich is even while the step is off.
    """
    raw = config_parser.get_config_value_or_none(config=config, config_path=["photos", "immich"])
    if not raw:
        return None
    mode = raw.get("hearts") if isinstance(raw, dict) else None
    # YAML reads a bare ``on`` as true and ``off`` as false.
    if mode in (None, False, "off") and not (undo and isinstance(raw, dict)):
        return None
    if mode not in (None, False, "off", True, "on", "dry_run") or not raw.get("url") or not raw.get("folder"):
        LOGGER.warning("photos.immich needs url, folder and hearts (on, dry_run or off); leaving it off.")
        return None
    max_clears = raw.get("max_clears", MAX_CLEARS)
    if type(max_clears) is not int:
        LOGGER.warning("photos.immich.max_clears is not a number; leaving it off.")
        return None
    return Settings(
        write=mode in (True, "on"),
        url=str(raw["url"]).rstrip("/"),
        folder=str(raw["folder"]).rstrip("/"),
        api_key_file=str(raw.get("api_key_file") or "/config/immich_api_key"),
        max_clears=max_clears,
    )


class Listing:
    """What one photo pass saw in iCloud: each photo's file, and whether it is hearted."""

    def __init__(self, root: str):
        """Paths are kept relative to ``root``, the photos destination."""
        self._root = normalize_file_path(root)  # as the paths are
        self.photos: list[tuple[str, str, bool]] = []
        # A library failed or is still being indexed, so a heart may be missing from what was seen.
        self.partial = False

    def add(self, photo: Any, file_size: str, path: str) -> None:
        """Note where one version of a photo is kept.

        A Live Photo's video has no heart of its own, and Immich never sees a hidden original.
        """
        if file_size.startswith("live_video") or path.endswith(".original.bak"):
            return
        record = photo._asset_record  # noqa: SLF001 - no accessor
        favorite = (record.get("fields") or {}).get("isFavorite") or {}
        # Copies and edits share photo.id, but each has a heart, and a record name, of its own.
        asset_id = record.get("recordName") or photo.id
        self.photos.append((os.path.relpath(path, self._root), asset_id, bool(favorite.get("value"))))


# The listing of the pass under way; None when hearts are off.
LISTING: ContextVar[Listing | None] = ContextVar("immich_hearts_listing", default=None)


@contextlib.contextmanager
def listing(config: dict, root: str) -> Iterator[Listing | None]:
    """Collect the hearts a photo pass sees, when hearts are on."""
    seen = Listing(root) if settings(config) else None
    token = LISTING.set(seen)
    try:
        yield seen
    finally:
        LISTING.reset(token)


class Immich:
    """The Immich calls this needs."""

    def __init__(self, url: str, key: str):
        """Talk to the server at ``url`` as the owner of ``key``."""
        self._url = url
        self._headers = {"x-api-key": key, "Accept": "application/json"}

    def find(self, paths: list[str]) -> dict[str, dict]:
        """The assets at exactly these paths, by path. Trashed ones are not returned."""
        found = {}
        for batch in _batches(paths, _FIND_BATCH):
            wanted = {"originalPath": {"in": batch}, "trashedAt": {"eq": None}}
            answer = requests.post(
                f"{self._url}/api/search/metadata",
                headers=self._headers,
                json={"filter": wanted, "size": _FIND_BATCH},
                timeout=_TIMEOUT,
            )
            answer.raise_for_status()
            found.update({a["originalPath"]: a for a in answer.json()["assets"]["items"]})
        return found

    def is_hearted(self, asset: str) -> bool | None:
        """Whether this asset is hearted, trashed or not; None when Immich no longer has it."""
        answer = requests.get(f"{self._url}/api/assets/{asset}", headers=self._headers, timeout=_TIMEOUT)
        if answer.status_code in (400, 404):  # Immich answers 400 for an id it does not know
            return None
        answer.raise_for_status()
        return answer.json()["isFavorite"]

    def heart(self, ids: list[str], value: bool) -> set[str]:
        """Set or clear the heart on these assets; returns the ones Immich accepted.

        One id it refuses fails the whole call, so then each is sent by itself.
        """
        accepted = set()
        for batch in _batches(ids, _BATCH):
            if self._put(batch, value):
                accepted.update(batch)
            else:
                accepted.update(i for i in batch if self._put([i], value))
        return accepted

    def _put(self, ids: list[str], value: bool) -> bool:
        """Send one change; False when Immich refuses an id in it."""
        answer = requests.put(
            f"{self._url}/api/assets",
            headers=self._headers,
            json={"ids": ids, "isFavorite": value},
            timeout=_TIMEOUT,
        )
        if answer.status_code == 400:  # noqa: PLR2004 - bad request: an id it does not know or own
            return False
        answer.raise_for_status()
        return True


def _batches(items: list, size: int) -> list[list]:
    """Split ``items`` into lists of at most ``size``."""
    return [items[i : i + size] for i in range(0, len(items), size)]


def _ledger_path() -> str:
    """Where the ledger lives, beside the other state files."""
    return os.path.join(web_signals._config_dir(), LEDGER_FILENAME)  # noqa: SLF001 - where the state files live


def _load_ledger() -> dict[str, dict]:
    """Every heart seen, by path. A ledger that can't be read raises, so nothing is written."""
    try:
        with open(_ledger_path(), encoding="utf-8") as f:
            return json.load(f)["hearts"]
    except FileNotFoundError:
        return {}


def _save_ledger(ledger: dict[str, dict]) -> None:
    """Replace the ledger in one step, synced first so a power cut can't leave it empty."""
    path = _ledger_path()
    with open(f"{path}.tmp", "w", encoding="utf-8") as f:
        json.dump({"hearts": ledger}, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f"{path}.tmp", path)


def _read_key(path: str) -> str | None:
    """The API key in this file, or None."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def sync_hearts(config: dict, seen: Listing | None) -> None:
    """Bring Immich's hearts in line with what the photo pass saw."""
    chosen = settings(config)
    if chosen is None:
        return
    if seen is None or not seen.photos:
        LOGGER.info("Immich hearts: the photo pass listed no photos; nothing to do.")
        web_signals.record_immich_hearts(problem="waiting")
        return
    ledger = _load_ledger()
    # Two iCloud records can share one file; a heart on either counts.
    kept = {path for path, _, hearted in seen.photos if hearted} | ledger.keys()
    files: dict[str, _File] = {}
    # One photo can be in two libraries; a heart in either counts.
    hearts: dict[str, bool] = {}
    for path, photo, hearted in seen.photos:
        hearts[photo] = hearts.get(photo, False) or hearted
        if path in kept:
            file = files.setdefault(path, _File())
            file.photos.append(photo)
            file.hearted |= hearted
    key = _read_key(chosen.api_key_file)
    if key is None:
        wanted = [path for path, file in files.items() if file.hearted]
        LOGGER.warning(
            "Immich hearts: no API key in the file photos.immich.api_key_file names, so nothing was looked up. "
            f"iCloud has {len(wanted)} hearts, {sum(path not in ledger for path in wanted)} not yet carried over.",
        )
        web_signals.record_immich_hearts(problem="no_key")
        return
    immich = Immich(chosen.url, key)
    # Like cleanup, removing waits for a pass that saw every library.
    unhearted = [] if seen.partial else [p for p in ledger if _is_unhearted(p, ledger[p], files, hearts)]
    held = _clear(chosen, immich, ledger, unhearted)
    new, total, missing = _set(chosen, immich, ledger, files)
    web_signals.record_immich_hearts(dry_run=not chosen.write, new=new, total=total, missing=missing, held=held)


def problem_of(error: Exception) -> str:
    """What to tell the dashboard when a run fails."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    if status in (401, 403):
        return "key_refused"
    return "unreachable" if isinstance(error, requests.ConnectionError | requests.Timeout) else "failed"


@dataclass
class _File:
    """One file of the last pass: the iCloud photos it holds, and whether any is hearted."""

    photos: list[str] = field(default_factory=list)
    hearted: bool = False


def _is_unhearted(path: str, entry: dict, files: dict[str, _File], hearts: dict[str, bool]) -> bool:
    """Whether iCloud says this heart is gone. A photo missing from the pass says nothing."""
    if path in files:
        return not files[path].hearted
    # The photo's file has another name now; its old one follows the photo.
    known = [hearts[photo] for photo in entry["photos"] if photo in hearts]
    return bool(known) and not any(known)


def _set(chosen: Settings, immich: Immich, ledger: dict, files: dict[str, _File]) -> tuple[int, int, int]:
    """Heart the hearted photos that Immich does not have hearted yet.

    Returns how many it set, how many of iCloud's hearts Immich now shows, and how many it does not have.
    """
    before: dict[str, list[dict]] = {}
    for path, entry in ledger.items():
        for photo in entry["photos"]:
            if path not in files or photo not in files[path].photos:
                before.setdefault(photo, []).append(entry)

    def was_cleared(photos: list[str]) -> bool:
        """Whether someone cleared the heart of one of these photos under an earlier file name."""
        for entry in [entry for photo in photos for entry in before.get(photo, ())]:
            hearted = immich.is_hearted(entry["asset"])
            if (entry["by"] == CLEARED and not hearted) or (entry["by"] != SETTING and hearted is False):
                return True
        return False

    done = kept = already = missing = cleared = refused = 0
    for batch in _batches([path for path, file in files.items() if file.hearted], _FIND_BATCH):
        found = immich.find([f"{chosen.folder}/{path}" for path in batch])
        new, changed = {}, False
        for path in batch:
            asset = found.get(f"{chosen.folder}/{path}")
            if asset is None:
                missing += 1  # Immich has not scanned it yet, or has it in the trash; the next run asks again
                continue
            kept += asset["isFavorite"]
            photos, entry = files[path].photos, ledger.get(path)
            # A new asset at a known path is a new photo to Immich, and another photo may reuse a file name.
            known = entry is not None and entry["asset"] == asset["id"]
            if known and entry["by"] != SETTING and not asset["isFavorite"]:
                known = bool(set(photos) & set(entry["photos"]))
            if known and entry["by"] != SETTING:
                by = entry["by"]
                if not asset["isFavorite"]:
                    by = CLEARED
                elif by == CLEARED:
                    by = THEIRS  # hearted again by hand
            elif asset["isFavorite"] and not known:
                already += 1
                by = THEIRS
            elif not known and was_cleared(photos):
                cleared += 1  # someone cleared it under its old name
                by = CLEARED
            else:
                by = SETTING
            fresh = {"asset": asset["id"], "by": by, "photos": photos}
            changed |= fresh != entry
            if by == SETTING:
                new[path] = fresh, entry
            if chosen.write:
                ledger[path] = fresh
        done += len(new)
        if chosen.write and changed:
            _save_ledger(ledger)
        if chosen.write and new:
            accepted = immich.heart([fresh["asset"] for fresh, _ in new.values()], True)
            for path, (fresh, entry) in new.items():
                if fresh["asset"] in accepted:
                    fresh["by"] = OURS
                    continue
                refused += 1
                del ledger[path]
                if entry is not None and entry["asset"] != fresh["asset"]:
                    ledger[path] = entry
            _save_ledger(ledger)
    verb = "set" if chosen.write else "would set"
    LOGGER.info(
        f"Immich hearts: {verb} {done - refused}, {already} already hearted, {missing} not in Immich now, "
        f"{cleared} cleared there before a rename, {refused} refused",
    )
    return done - refused, kept + done - refused, missing


def _clear(chosen: Settings, immich: Immich, ledger: dict, unhearted: list[str]) -> int:
    """Clear the hearts this step set whose photo is no longer hearted in iCloud.

    Returns how many the limit held back.
    """
    if not unhearted:
        return 0
    theirs = [path for path in unhearted if ledger[path]["by"] in (THEIRS, CLEARED)]
    settled, ours, gone = _look_up(immich, ledger, [p for p in unhearted if ledger[p]["by"] in (OURS, SETTING)])
    if len(ours) > chosen.max_clears:
        LOGGER.warning(
            f"Immich hearts: {len(ours)} un-hearted at once is over the limit of {chosen.max_clears}; clearing none. "
            "If they are right, raise photos.immich.max_clears for one pass.",
        )
        return len(ours)
    if chosen.write:
        # Over the limit in all may be a bad list. Forgetting what people changed would undo it on the next good one.
        forget = theirs + settled if len(theirs + settled + ours) <= chosen.max_clears else []
        ours = _take_back(immich, ledger, ours)
        for path in forget:
            del ledger[path]
        _save_ledger(ledger)
    verb = "cleared" if chosen.write else "would clear"
    LOGGER.info(
        f"Immich hearts: {verb} {len(ours)}, left {len(theirs)} that people changed in Immich, "
        f"{len(gone)} no longer there",
    )
    return 0


def _look_up(immich: Immich, ledger: dict, paths: list[str]) -> tuple[list, list, list]:
    """Sort our hearts into: already cleared by someone, still there, and gone from Immich.

    Asked by asset, not by path, so one in the trash or offline is reached too.
    """
    settled, ours, gone = [], [], []
    for path in paths:
        hearted = immich.is_hearted(ledger[path]["asset"])
        (gone if hearted is None else ours if hearted else settled).append(path)
    return settled, ours, gone


def _take_back(immich: Immich, ledger: dict, paths: list[str]) -> list[str]:
    """Clear these hearts and forget them. One Immich refuses stays in the ledger. Returns the cleared."""
    for path in paths:
        ledger[path]["by"] = SETTING
    _save_ledger(ledger)
    accepted = immich.heart([ledger[path]["asset"] for path in paths], False)
    cleared = [path for path in paths if ledger[path]["asset"] in accepted]
    for path in paths:
        ledger[path]["by"] = OURS
    for path in cleared:
        del ledger[path]
    return cleared


def undo(config: dict) -> tuple[int, int]:
    """Clear every heart this step set. Returns how many, and how many it could not reach.

    What people changed in Immich stays on record, so turning the step on again respects it.
    """
    chosen = settings(config, undo=True)
    if chosen and chosen.write:
        msg = "Set photos.immich.hearts to off or dry_run first, or the next pass sets the hearts again."
        raise SystemExit(msg)
    key = _read_key(chosen.api_key_file) if chosen else None
    if key is None:
        msg = "photos.immich needs url, folder and a key to undo it."
        raise SystemExit(msg)
    ledger = _load_ledger()
    immich = Immich(chosen.url, key)
    settled, ours, _ = _look_up(immich, ledger, [p for p, e in ledger.items() if e["by"] in (OURS, SETTING)])
    cleared = _take_back(immich, ledger, ours)
    for path in settled:
        ledger[path]["by"] = CLEARED
    _save_ledger(ledger)
    return len(cleared), sum(e["by"] in (OURS, SETTING) for e in ledger.values())


def main(args: list[str]) -> None:
    """``python -m src.immich_hearts undo``, with the config the sync uses."""
    if args != ["undo"]:
        msg = "usage: python -m src.immich_hearts undo"
        raise SystemExit(msg)
    cleared, left = undo(read_config(os.environ.get(ENV_CONFIG_FILE_PATH_KEY, DEFAULT_CONFIG_FILE_PATH)))
    print(f"Cleared {cleared} hearts; {left} could not be reached and stay on the list.")  # noqa: T201


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
