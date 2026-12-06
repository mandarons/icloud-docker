"""Shared Albums backup: one household copy of every shared album, with manifests."""

import os
import tempfile
from dataclasses import dataclass

# The folder under the photos destination that holds the albums and their manifests.
# Obsolete-file cleanup never enters it, whatever the library layout.
SHARED_ALBUMS_FOLDER = "Shared Albums"


@dataclass(frozen=True)
class SharedAlbumsConfig:
    """The ``photos.shared_albums`` setting once it is on.

    Attributes:
        exclude: Album names that are not backed up.
    """

    exclude: frozenset[str] = frozenset()


def state_file_path(filename: str) -> str:
    """Path of a Shared Albums state file, beside the other state files.

    These live in the config directory next to ``.last-sync-state.json``, so
    they persist across container recreations.

    Args:
        filename: File name, for example ``photo-index.json``

    Returns:
        Absolute path inside the config directory
    """
    from src.web_signals import _config_dir

    return os.path.join(_config_dir(), filename)


def atomic_write(path: str, payload: bytes) -> None:
    """Replace ``path`` with ``payload`` so a crash leaves the old file or the new one.

    The bytes are written to a temp file in the same folder and fsynced before
    the rename, and the folder is fsynced after it (best effort, since not every
    platform can), so a power cut cannot leave an empty file under the real name.

    Why the fsyncs: this runs on a NAS, where a power loss or a hard reboot is
    ordinary. A rename alone can reach the disk before the file's bytes do, which
    leaves a zero-length state file or manifest under the real name; the state
    holds which files this feature wrote (the only ones it may ever remove), so a
    torn write must never be possible.

    Args:
        path: File to write
        payload: Its new content
    """
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=folder, prefix=".shared-albums-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
    except BaseException:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise
    try:
        dir_fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def set_aside(path: str) -> bool:
    """Move an unreadable file to ``<path>.corrupt`` so nothing overwrites what is in it.

    When that name is taken by an earlier set-aside, ``.corrupt.1``, ``.corrupt.2`` and so on
    are tried, so no earlier copy is ever replaced.

    Returns:
        Whether the file was moved
    """
    target = f"{path}.corrupt"
    number = 0
    while os.path.lexists(target):
        number += 1
        target = f"{path}.corrupt.{number}"
    try:
        os.replace(path, target)
    except OSError:
        return False
    return True
