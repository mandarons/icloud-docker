"""Photo file cleanup utilities module.

This module contains utilities for cleaning up obsolete photo files
that are no longer on the server.
"""

___author___ = "Mandar Patil <mandarons@pm.me>"

import os
from pathlib import Path

from src import DEFAULT_OBSOLETE_DELETE_LIMIT_PERCENT, get_logger

LOGGER = get_logger()


def _real(path: str) -> str:
    """A path with symlinks resolved and the platform's case rule applied."""
    return os.path.normcase(os.path.realpath(path))


def _real_in(path: Path, real_parents: dict[Path, str]) -> str:
    """The real path of a file, resolving each folder once rather than once per file."""
    parent = path.parent
    if parent not in real_parents:
        real_parents[parent] = _real(str(parent))
    return os.path.join(real_parents[parent], os.path.normcase(path.name))


def remove_obsolete_files(
    destination_path: str | None,
    tracked_files: set[str] | None,
    exclude_filenames: set[str] | None = None,
    limit_percent: int = DEFAULT_OBSOLETE_DELETE_LIMIT_PERCENT,
    recycle_bin=None,
    exclude_dirs: set[str] | None = None,
) -> set[str]:
    """Remove local obsolete files that are no longer on server.

    Args:
        destination_path: Path to search for obsolete files
        tracked_files: Set of files that should be kept (files on server)
        exclude_filenames: Set of filenames (basename only) that must never
            be removed even if they are not in ``tracked_files``.  Used to
            protect the mount-marker sentinel file from cleanup.
        recycle_bin: ``RecycleBin`` to move removed files to instead of
            deleting them. The delete limit applies the same either way.
        exclude_dirs: Directories cleanup leaves alone: nothing under them is
            removed or even stat'ed, and their files do not count towards the
            delete limit. Used for ``Shared Albums``, which cleanup must not
            touch however the libraries are laid out, and for a destination
            that holds another library's folder.

    Returns:
        Set of paths that were removed
    """
    removed_paths: set[str] = set()

    if not (destination_path and tracked_files is not None):
        return removed_paths
    if recycle_bin:
        recycle_bin.purge()

    # Decide everything before deleting anything. Cleanup is the only
    # destructive step in a sync, and it infers deletions from the absence
    # of a path in ``tracked_files`` -- so any bug that leaves paths
    # untracked reads as "the server no longer has these" and is acted on
    # at full speed. Counting first makes that recoverable.
    # Compared by real path: a symlinked photos folder, or a destination spelled
    # another way than the excluded folder, must not let cleanup into it.
    skipped = tuple(os.path.join(_real(d), "") for d in exclude_dirs or ())
    real_parents: dict[Path, str] = {}
    candidates = []
    present = 0
    for path in Path(destination_path).rglob("*"):
        # Before ``is_file``: an excluded file costs no stat (its folder resolves once).
        if skipped and _real_in(path, real_parents).startswith(skipped):
            continue
        if not path.is_file():
            continue
        local_file = str(path.absolute())
        if recycle_bin and recycle_bin.contains(local_file):
            continue  # what is in the bin is not part of the library
        present += 1
        if local_file in tracked_files:
            continue
        if exclude_filenames and path.name in exclude_filenames:
            continue
        candidates.append((path, local_file))

    if not candidates:
        return removed_paths

    if limit_percent > 0 and present:
        delete_percent = 100 * len(candidates) / present
        if delete_percent > limit_percent:
            LOGGER.error(
                f"Refusing to remove {len(candidates)} of {present} files "
                f"({delete_percent:.0f}%) under {destination_path} — over the "
                f"{limit_percent}% obsolete-delete limit. A sync does not "
                f"normally make this share of a library obsolete, so this is "
                f"treated as a fault rather than acted on. Check the library "
                f"is fully enumerated and the destination is correct, then "
                f"raise photos.obsolete_delete_limit_percent (0 disables the "
                f"limit) if the deletions are genuinely wanted.",
            )
            return removed_paths

    for path, local_file in candidates:
        try:
            if recycle_bin:
                LOGGER.info(f"Moving {local_file} to the recycle bin ...")
                recycle_bin.discard(local_file, destination_path)
            else:
                LOGGER.info(f"Removing {local_file} ...")
                path.unlink(missing_ok=True)
        except OSError as e:
            # Locked by another program, or not this container's to delete.
            # One such file must not end the pass; it is tried again next
            # sync.
            LOGGER.warning(f"Could not remove {local_file}, leaving it: {e!s}")
            continue
        removed_paths.add(local_file)

    return removed_paths
