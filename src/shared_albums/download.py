"""Downloading the files a plan asks for.

Each file goes through the photo pass's own download-and-verify: it is written
to a ``.part`` file beside its target, its size is checked against what Apple
declares, and only then is it moved into place. A failed transfer leaves no
file under the real name. Nothing here deletes anything.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from src import DEFAULT_REQUEST_TIMEOUT_SEC, get_logger
from src.photo_file_utils import download_photo_from_server
from src.photo_path_utils import normalize_file_path

if TYPE_CHECKING:
    from src.shared_albums.plan import Download, Plan

LOGGER = get_logger()


@dataclass
class DownloadResult:
    """How a download run went.

    Attributes:
        ok: Files written
        failed: Downloads that did not produce a file
        reasons: Why, by the failed download's ``rel_path``
    """

    ok: int = 0
    failed: list[Download] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)


class _Source:
    """A shared asset in the shape the photo pass's downloader expects.

    The downloader stamps the file with ``added_date``; a shared album photo
    wants its capture time instead (or the date it was added, when Apple sent
    none), and ``added_date`` can be missing on the asset itself.
    """

    def __init__(self, asset: Any, mtime: datetime | None):
        """Wrap ``asset``; ``mtime`` is what the written file is stamped with."""
        self._asset = asset
        self.id = asset.id
        self.added_date = mtime or datetime.now(UTC)

    @property
    def versions(self) -> dict[str, Any]:
        """The asset's renditions."""
        return self._asset.versions

    def download(self, version: str = "original", **kwargs: Any) -> Any:
        """Start streaming a rendition."""
        return self._asset.download(version, **kwargs)


def _fetch(item: Download, root: str, timeout: int) -> tuple[bool, str | None]:
    """Download one file; any error is a failed download, never an exception.

    Returns:
        Whether the file was written, and a short reason when it was not
    """
    path = normalize_file_path(os.path.join(root, item.rel_path))
    failure: dict[str, Any] = {}
    try:
        if item.version not in item.asset.versions:
            return False, "not offered by Apple"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        done = bool(
            download_photo_from_server(
                _Source(item.asset, item.mtime), item.version, path, timeout=timeout, failure=failure,
            ),
        )
    except Exception as e:  # noqa: BLE001 - one bad file must not stop the rest
        LOGGER.warning(f"A Shared Album file could not be downloaded: {type(e).__name__}")
        return False, "download_error"
    return done, None if done else failure.get("reason", "download_error")


def download(plan: Plan, root: str, max_threads: int = 1, timeout: int = DEFAULT_REQUEST_TIMEOUT_SEC) -> DownloadResult:
    """Fetch every file in the plan.

    Args:
        plan: The plan from ``plan.plan``
        root: The photos destination; paths in the plan are relative to it
        max_threads: How many files to fetch at once
        timeout: HTTP read timeout in seconds

    Returns:
        How many files were written and which downloads failed
    """
    result = DownloadResult()
    if not plan.downloads:
        return result
    if max_threads > 1:
        with ThreadPoolExecutor(max_workers=max_threads) as pool:
            outcomes = list(pool.map(lambda item: _fetch(item, root, timeout), plan.downloads))
    else:
        outcomes = [_fetch(item, root, timeout) for item in plan.downloads]
    for item, (ok, reason) in zip(plan.downloads, outcomes, strict=True):
        if ok:
            result.ok += 1
        else:
            result.failed.append(item)
            result.reasons[item.rel_path] = reason or "download_error"
    LOGGER.info(f"Shared Albums: {result.ok} files downloaded, {len(result.failed)} failed.")
    return result
