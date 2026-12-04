"""Settling "might be the same photo" by how the two look.

When an album photo and a library photo share a capture second but not a name (or
share a name and a day but not the time, a time zone), they are only a candidate
pair. This module fetches Apple's small JPEG thumbnail of each, about 20 KB, with
no local file reads and no HEIC decoding, and compares a perceptual hash. The
verdict is cached by the pair's ids, so each pair is looked at once.

Pillow is optional. Without it nothing is compared, no verdict is stored, and a
candidate pair counts as different, which errs toward keeping the album copy.
"""

from __future__ import annotations

import io
import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from src import DEFAULT_REQUEST_TIMEOUT_SEC, get_logger

try:
    from PIL import Image
except ImportError:  # Pillow is optional
    Image = None

if TYPE_CHECKING:
    from collections.abc import Iterable

    from src.shared_albums.photo_index import Entry
    from src.shared_albums.state import SharedAlbumsState

LOGGER = get_logger()

# A difference hash of a 9x8 greyscale copy: 8 rows of 8 "is this pixel brighter than the next".
HASH_WIDTH = 9
HASH_HEIGHT = 8
# Two thumbnails of one photo differ by a few bits of those 64; different photos by far more.
MAX_DISTANCE = 4
HASH_BITS = 64
# New pairs looked at per cycle, so a first run over a large library stays bounded.
MAX_NEW_PAIRS = 200


def available() -> bool:
    """Whether Pillow is installed, so a comparison can be made at all."""
    return Image is not None


def dhash(jpeg_bytes: bytes) -> int:
    """The 64-bit difference hash of an image.

    The image is shrunk to 9x8 greyscale, and each of the 64 bits says whether a
    pixel is brighter than the one to its right.

    Raises:
        RuntimeError: Pillow is not installed
        OSError, ValueError: the bytes are not an image Pillow can read
    """
    if Image is None:
        msg = "Pillow is not installed"
        raise RuntimeError(msg)
    with Image.open(io.BytesIO(jpeg_bytes)) as picture:
        small = picture.convert("L").resize((HASH_WIDTH, HASH_HEIGHT), Image.Resampling.LANCZOS)
    pixels = small.tobytes()
    bits = 0
    for row in range(HASH_HEIGHT):
        for column in range(HASH_WIDTH - 1):
            offset = row * HASH_WIDTH + column
            bits = (bits << 1) | int(pixels[offset] > pixels[offset + 1])
    return bits


def distance(first: bytes, second: bytes) -> int | None:
    """How many of the 64 hash bits differ, or None when the two cannot be compared.

    None means "try again later": Pillow is missing, or either is not an image. A
    picture with no detail to hash (flat, so its hash is 0, and every flat picture
    would look like every other) is as different as can be, so it never matches.
    """
    if Image is None:
        return None
    try:
        left, right = dhash(first), dhash(second)
    except OSError, ValueError, Image.DecompressionBombError:
        return None
    if left == 0 or right == 0:
        return HASH_BITS
    return (left ^ right).bit_count()


def looks_same(first: bytes, second: bytes) -> bool:
    """Whether two thumbnails are the same picture: at most ``MAX_DISTANCE`` of 64 bits apart."""
    found = distance(first, second)
    return found is not None and found <= MAX_DISTANCE


def album_thumbnail(service: Any, asset: Any, timeout: int) -> bytes | None:
    """The album photo's thumbnail, from the shared streams session (None when it has none)."""
    url = asset.thumbnail_url
    if not url:
        return None
    response = service.session.get(url, timeout=timeout)
    return response.content if response.ok else None


def library_thumbnail(api: Any, library: str, record_name: str, timeout: int) -> bytes | None:
    """A library photo's thumbnail: look its master record up for the thumbnail URL, then fetch it.

    The photo index keeps the library asset's id, and icloudpy has no lookup of
    an asset by id, so this asks the library's own service for the one record.
    """
    owner = api.photos.libraries[library]
    photos = owner.service
    url = f"{photos._service_endpoint}/records/lookup?{urlencode(photos.params)}"  # noqa: SLF001 - icloudpy has no public lookup
    body = {"records": [{"recordName": record_name}], "desiredKeys": ["resJPEGThumbRes"], "zoneID": owner.zone_id}
    reply = photos.session.post(url, data=json.dumps(body), headers={"Content-type": "text/plain"}, timeout=timeout)
    if not reply.ok:
        return None
    records = reply.json().get("records") or []
    thumbnail = ((records[0].get("fields") or {}).get("resJPEGThumbRes") or {}).get("value") if records else None
    if not thumbnail or not thumbnail.get("downloadURL"):
        return None
    response = photos.session.get(thumbnail["downloadURL"], timeout=timeout)
    return response.content if response.ok else None


def check_pairs(  # noqa: PLR0913 - the two sessions and the bounds are all needed
    unsure: Iterable[tuple[Any, Entry]],
    state: SharedAlbumsState,
    api: Any,
    service: Any,
    timeout: int = DEFAULT_REQUEST_TIMEOUT_SEC,
    limit: int = MAX_NEW_PAIRS,
) -> int:
    """Look at the candidate pairs not looked at before and remember the verdicts.

    A verdict is stored in ``state.pairs`` as ``"<album asset id>|<library asset id>"``,
    True when the two look the same. A pair that could not be fetched or read is not
    stored, so it is tried again next cycle. At most ``limit`` new pairs are tried.

    Args:
        unsure: ``(album asset, library entry)`` pairs from the plan
        state: Holds the verdicts
        api: The iCloud service (library thumbnails come from ``api.photos``)
        service: The shared streams service (album thumbnails use its session)
        timeout: HTTP read timeout in seconds
        limit: The most new pairs to try this cycle

    Returns:
        How many verdicts were stored
    """
    if Image is None:
        return 0
    stored = tried = failed = 0
    for asset, entry in unsure:
        key = f"{asset.id}|{entry.asset_id}"
        if not entry.asset_id or key in state.pairs:
            continue
        if tried >= limit:
            break
        tried += 1
        try:
            album_side = album_thumbnail(service, asset, timeout)
            library_side = library_thumbnail(api, entry.library, entry.asset_id, timeout)
            found = distance(album_side, library_side) if album_side and library_side else None
        except Exception:  # noqa: BLE001 - one unreachable thumbnail must not stop the rest
            found = None
        if found is None:
            failed += 1
            continue
        state.pairs[key] = found <= MAX_DISTANCE
        stored += 1
    if tried:
        LOGGER.info(f"Shared Albums: looked at {tried} unsure photo pairs, {stored} settled, {failed} to try again.")
    return stored
