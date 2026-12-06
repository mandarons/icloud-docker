"""Move the main account's files into its own folder, once.

In household mode every account has a folder of its own under ``photos/``
and ``drive/`` (``src.accounts``). An install that was already syncing has
the main account's files at the top of those folders, so when the first
member is added they have to move into ``photos/<folder>`` and
``drive/<folder>``. Nothing is downloaded or deleted: it is a rename of
each top-level entry, on the same disk.

The move is offered on a review page and started by the person who runs
the install (``request``); the main sync loop carries it out at the start
of its next cycle, before any pass, so nothing is syncing while files
move (``run``). Until it is done the main account syncs exactly as it
always has and members wait.

State, all in the config folder: ``household.json`` (the done marker,
``accounts.move_done``), ``.household-move`` (a request to move) and
``household-move.json`` (a move that started: its folder, and the error
it stopped on, if any). A rename either happened or it didn't, so after
an error the same request resumes where it stopped.
"""

import json
import os
import time

from src import accounts, config_parser, get_logger

LOGGER = get_logger()

# Names other software keeps at the top of a share: Synology's ``@eaDir``
# and ``#recycle``, and hidden files such as a photo app's or a backup
# tool's own markers. They belong to the share, not the main account, and
# that software looks for them where they are.
_SYSTEM_PREFIXES = ("@", "#", ".")


def request_path() -> str:
    """The file whose presence asks the main loop to move the files."""
    return os.path.join(accounts.config_dir(), ".household-move")


def _progress_path() -> str:
    return os.path.join(accounts.config_dir(), "household-move.json")


def _roots(config: dict) -> dict[str, str]:
    """The top of each service's folder (``photos``, ``drive``) the config syncs."""
    root = config_parser.get_root_destination_path(config=config)
    roots = {}
    if "photos" in config:
        roots["photos"] = os.path.join(root, config_parser.get_photos_destination_path(config=config))
    if "drive" in config:
        roots["drive"] = os.path.join(root, config_parser.get_drive_destination_path(config=config))
    return roots


def _kept(config: dict) -> set[str]:
    """Names that stay where they are: every account's folder, the first name of
    each path the main account maps a library to (``Shared``), and the mount marker."""
    names = {accounts.primary_folder(config)} | {a.folder for a in accounts.get_accounts(config)}
    names |= accounts.outside_folders(config)
    return {n.casefold() for n in names} | {config_parser.get_mount_marker_filename(config=config).casefold()}


def _movable(path: str, kept: set[str]) -> list[os.DirEntry]:
    try:
        entries = list(os.scandir(path))
    except OSError:
        return []
    return [e for e in entries if e.name.casefold() not in kept and not e.name.startswith(_SYSTEM_PREFIXES)]


def plan(config: dict) -> list[dict]:
    """What would move, per service: the top-level folders and files, counted.

    A listing of each top folder, nothing deeper; empty when there is
    nothing to move.
    """
    kept = _kept(config)
    base = config_parser.get_root_destination_path(config=config)
    folder = accounts.primary_folder(config)
    result = []
    for service, path in _roots(config).items():
        entries = _movable(path, kept)
        if entries:
            source = os.path.relpath(path, base)
            result.append(
                {
                    "service": service,
                    "from": source,
                    "to": os.path.join(source, folder),
                    "folders": sum(e.is_dir(follow_symlinks=False) for e in entries),
                    "files": sum(not e.is_dir(follow_symlinks=False) for e in entries),
                },
            )
    return result


def _read_progress() -> dict:
    try:
        with open(_progress_path(), encoding="utf-8") as f:
            data = json.load(f)
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(temp, path)


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def _write_marker(folder: str) -> None:
    _write_json(accounts.move_marker_path(), {"moved": True, "folder": folder, "at": int(time.time())})
    _remove(request_path())
    _remove(_progress_path())


def unavailable(config: dict) -> str | None:
    """Why the folders can't be trusted right now, or None when they can.

    A folder that exists has to be readable, and hold the mount marker
    where one is required. An unmounted or late volume looks exactly like
    an empty one, and an empty one would be taken for "nothing to move".
    A folder not made yet is empty: a fresh install hasn't created it.
    """
    marker = config_parser.get_mount_marker_filename(config=config)
    base = config_parser.get_root_destination_path(config=config)
    required = {
        "photos": config_parser.get_photos_require_mount_marker(config=config),
        "drive": config_parser.get_drive_require_mount_marker(config=config),
    }
    for service, path in _roots(config).items():
        name = os.path.relpath(path, base)
        try:
            with os.scandir(path):
                pass
        except FileNotFoundError:
            # Not made yet, as on a fresh install: empty, unless a mount marker is required.
            if required[service]:
                return f"{name} doesn't exist yet, and its mount marker is required"
            continue
        except OSError:
            return f"{name} can't be read"
        if required[service] and not os.path.isfile(os.path.join(path, marker)):
            return f"{name} has no {marker} file, so it may not be mounted. Create it once the folder is mounted"
    return None


def state(config: dict | None) -> str:
    """Where the move stands, for the member passes and the pages.

    ``off`` (no members), ``done``, ``renamed`` (the main account's folder
    setting no longer matches the folder it moved into), ``needed`` (the
    review page offers it), ``requested`` (waiting for the main loop) or
    ``error`` (stopped; see ``last_error``) or ``unavailable`` (a folder
    can't be read or has no mount marker; see ``unavailable``). A fresh
    install with nothing to move is done at once, which writes the
    marker, but never while a folder is unavailable.
    """
    if not config or not accounts.household_mode(config):
        return "off"
    folder = accounts.primary_folder(config)
    if accounts.move_done(folder):
        return "done"
    if accounts.moved_folder() is not None:
        return "renamed"
    if not plan(config):
        if unavailable(config):
            return "unavailable"
        _write_marker(folder)
        return "done"
    if _read_progress().get("error"):
        return "error"
    return "requested" if os.path.exists(request_path()) else "needed"


def renamed_message(config: dict) -> str | None:
    """What to do when the folder setting changed after the files moved, or None."""
    old = accounts.moved_folder()
    if old is None or accounts.move_done(accounts.primary_folder(config)):
        return None
    destination = (
        config_parser.get_photos_destination_path(config=config)
        if "photos" in config
        else config_parser.get_drive_destination_path(config=config)
    )
    new = accounts.primary_folder(config)
    return f"Rename {destination}/{old} to {destination}/{new} by hand, or set folder back to {old}"


def last_error() -> str | None:
    """Why the last move stopped, or None."""
    error = _read_progress().get("error")
    return error if isinstance(error, str) and error else None


def request() -> None:
    """Ask the main loop to move the files at the start of its next cycle.

    After a stop this is the retry: it forgets the error and resumes.
    """
    progress = _read_progress()
    if progress.pop("error", None) is not None:
        _write_json(_progress_path(), progress)
    _write_json(request_path(), {"at": int(time.time())})


def _stop(folder: str, message: str) -> None:
    LOGGER.error(f"Household move stopped: {message}")
    _write_json(_progress_path(), {"folder": folder, "error": message, "at": int(time.time())})
    _remove(request_path())


def _check_target(service: str, path: str, target: str, entries: list[os.DirEntry], resuming: bool) -> str | None:
    """Why the move can't start in this folder, or None."""
    if os.path.lexists(target) and not os.path.isdir(target):
        return f"{service} has a file named {os.path.basename(target)}. Set folder to another name"
    if not resuming and os.path.isdir(target) and any(os.scandir(target)):
        return (
            f"{os.path.relpath(target, os.path.dirname(path))} already has files in it. "
            "Set folder to a name that isn't used, or empty it"
        )
    for entry in entries:
        if os.path.lexists(os.path.join(target, entry.name)):
            return f"{entry.name} is in both {os.path.basename(path)} and {os.path.basename(target)}"
    return None


def run(config: dict | None) -> None:
    """The main loop's hook, at the start of a cycle and before any pass.

    Carries out a requested move. Otherwise it does nothing, but for
    writing the done marker on an install with nothing to move, and
    dropping a request that no longer applies.
    """
    current = state(config)
    if current != "requested":
        if current in ("off", "done", "renamed"):
            _remove(request_path())
        return
    problem = unavailable(config)
    if problem:
        LOGGER.warning(f"Household move waits: {problem}.")
        return
    folder = accounts.primary_folder(config)
    kept = _kept(config)
    # The main account's own folder may already hold a library it maps there.
    resuming = _read_progress().get("folder") == folder or folder.casefold() in {
        name.casefold() for name in accounts.outside_folders(config)
    }
    work = []
    for service, path in _roots(config).items():
        entries = _movable(path, kept)
        target = os.path.join(path, folder)
        problem = _check_target(service, path, target, entries, resuming)
        if problem:
            _stop(folder, problem)
            return
        if entries:
            work.append((target, entries))
    _write_json(_progress_path(), {"folder": folder, "at": int(time.time())})
    moved = 0
    for target, entries in work:
        name = os.path.basename(target)
        try:
            os.makedirs(target, exist_ok=True)
            for entry in entries:
                name = entry.name
                os.rename(entry.path, os.path.join(target, name))
                moved += 1
        except OSError as e:
            _stop(folder, f"couldn't move {name}: {e.strerror or e}")
            return
    _write_marker(folder)
    LOGGER.info(f"Household move done: {moved} top-level entries moved into {folder}.")
