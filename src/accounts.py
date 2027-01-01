"""Household accounts: Apple IDs beyond the main one.

Household mode is on when ``accounts:`` has at least one valid entry; the
main account is not listed there. Every account, the main one included,
gets a folder of its own under ``photos/`` and ``drive/``::

    app:
      credentials:
        username: me@example.com
        name: me                          # optional; default: the Apple ID's local part
        folder: Me                        # optional; default: the id
    accounts:
      - id: alex                          # username optional
        folder: Alex                      # optional; default: the id

Without a username the member types their Apple ID on the sign-in
page, and the first successful sign-in pins it to the account
(``<config dir>/accounts/<id>/account.json``). Each account keeps its own
saved session in ``<config dir>/accounts/<id>/session_data``, written by
the sign-in pages (``src.member_signin``) and resumed by the member sync
(``src.member_sync``).

An account's space is ``<photos destination>/<folder>`` and
``<drive destination>/<folder>``. Everything else about the main
account's config applies inside its space (``primary_config``), except
that when it maps libraries with ``library_destinations`` the values are
paths from the photos root, where ``{folder}`` and ``{id}`` stand for its
folder and id: its photos destination stays the root and nothing of its
photos moves. A member
backs up their personal photo library into the root of theirs and their
iCloud Drive into the Drive space (``member_config``). Spaces are single
folder names, so one can never sit inside another and no account's
cleanup can reach another's files. Obsolete-file cleanup is off for
members unless the entry turns it on. Drive is on whenever the main
account syncs Drive, unless the entry says ``drive: false`` (the member's
own page has a switch). An entry may change a few settings::

    accounts:
      - id: alex
        photos:
          folder_format: "%Y/%m/%d"
          all_folder: ""           # dated folders straight under alex/
          adopt: icloudpd          # recognise an icloudpd tree in place
        drive:
          enabled: true
          remove_obsolete: true
"""

import copy
import json
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass

from src import DEFAULT_DRIVE_DESTINATION, DEFAULT_PHOTOS_DESTINATION, config_parser, get_logger
from src.shared_albums import SHARED_ALBUMS_FOLDER

LOGGER = get_logger()

_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_FOLDER_MAX = 64
# Words the household pages use under /household/, so they can't be ids.
_RESERVED_IDS = frozenset({"add", "move"})

# Set on the config an account's passes run with once its files are in
# its own space: names the folder, so the mount marker (which stays at the
# top of ``photos/`` and ``drive/``) and cleanup know where they are.
SPACE_KEY = "_household"
# Set instead, to the folder the files moved into, when the folder setting
# has since changed: the main account's passes wait (``sync``).
HOLD_KEY = "_household_hold"
# Set, to the main account's folder, when its ``library_destinations`` are
# paths from the photos root: its photos destination is then the root itself
# and its libraries sit wherever the paths say.
ROOT_KEY = "_household_root"


@dataclass(frozen=True)
class Account:
    """One household member's Apple ID."""

    id: str
    username: str | None = None
    name: str | None = None
    folder: str = ""

    def __post_init__(self) -> None:
        if not self.folder:
            object.__setattr__(self, "folder", self.id)

    @property
    def label(self) -> str:
        """What pages call this person: the entry's ``name``, else the id in title case."""
        return self.name or self.id.replace("_", " ").title()


def config_dir() -> str:
    """The container's config folder, read at call time like ``web_signals``."""
    return os.environ.get("ICLOUD_DOCKER_CONFIG_DIR", "/config")


def slug(text: str) -> str:
    """A short lowercase id from free text; ``me`` when nothing usable is left."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    result = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")[:32].strip("-")
    return result if _ID_PATTERN.match(result) else "me"


def _credentials(config: dict | None) -> dict:
    app = (config or {}).get("app")
    credentials = app.get("credentials") if isinstance(app, dict) else None
    return credentials if isinstance(credentials, dict) else {}


def primary_id(config: dict | None) -> str:
    """The main account's id: its ``name`` setting, else the Apple ID's local part."""
    credentials = _credentials(config)
    username = config_parser.get_username(config=config) if config else None
    return slug(str(credentials.get("name") or "").strip() or str(username or "").partition("@")[0])


def folder_problem(value: object) -> str | None:
    """Why ``value`` can't be a folder name, or None when it can.

    A folder is one path segment, so no account's space can sit inside
    another's.
    """
    text = str(value).strip()
    if not text:
        return "folder is empty"
    if "/" in text or "\\" in text or "\0" in text:
        return "folder must be one name, with no slashes"
    if text.startswith("."):
        return "folder must not start with a dot"
    if len(text) > _FOLDER_MAX:
        return f"folder is longer than {_FOLDER_MAX} characters"
    return None


def primary_folder(config: dict | None) -> str:
    """The main account's folder: its ``folder`` setting, else its id."""
    value = _credentials(config).get("folder")
    if value in (None, ""):
        return primary_id(config)
    problem = folder_problem(value)
    if problem:
        LOGGER.warning(f"app.credentials.folder: {problem}; using {primary_id(config)}")
        return primary_id(config)
    return str(value).strip()


def _mapping(config: dict | None) -> dict:
    photos = (config or {}).get("photos")
    mapping = photos.get("library_destinations") if isinstance(photos, dict) else None
    return mapping if isinstance(mapping, dict) else {}


def _expand(value: object, folder: str, account_id: str) -> str | None:
    """A ``library_destinations`` value as a path from the photos root, or None if it can't be one.

    ``{folder}`` and ``{id}`` stand for the main account's. Empty or ``.``
    means the main account's folder. Absolute, or reaching above the root, is refused.
    """
    text = str(value).strip()
    if text in ("", os.curdir):
        # The root, as an install that predates household mode wrote it: its tree moves into the folder.
        return folder
    text = text.replace("{folder}", folder).replace("{id}", account_id)
    path = os.path.normpath(text)
    if path in ("", os.curdir, os.pardir) or os.path.isabs(path) or path.startswith(os.pardir + os.sep):
        return None
    return path


def library_paths(config: dict | None, log: bool = False) -> dict[str, str]:
    """Where the main account keeps each library it maps, as paths from the photos root.

    A value that can't be a path (``_expand``) puts that library in
    ``<folder>/<library>`` instead; ``log`` says so, once, where the
    config is applied.
    """
    folder, account_id = primary_folder(config), primary_id(config)
    paths = {}
    for library, value in _mapping(config).items():
        path = _expand(value, folder, account_id)
        if path is None:
            path = os.path.join(folder, str(library))
            if log:
                LOGGER.error(
                    f"photos.library_destinations.{library}: {value!r} is empty, absolute or reaches above "
                    f"the photos folder. Paths start at the photos folder. Using {path}.",
                )
        paths[str(library)] = path
    return paths


def outside_folders(config: dict | None) -> set[str]:
    """Top-level photo folders the main account's mapped libraries use, and Shared Albums when on.

    The move keeps them where they are, and no member can take one as
    their folder.
    """
    folders = {path.split(os.sep)[0] for path in library_paths(config).values()}
    if config_parser.get_photos_shared_albums(config=config) is not None:
        folders.add(SHARED_ALBUMS_FOLDER)
    return folders


def _same_folder(a: str, b: str) -> bool:
    return unicodedata.normalize("NFC", a).casefold() == unicodedata.normalize("NFC", b).casefold()


def _resolve(config: dict | None) -> tuple[list[Account], dict[str, str]]:
    """Valid entries of ``accounts:``, and the ones held back by a clash.

    The second dict maps an id to what to change, for entries that are
    fine on their own but cannot share the photos and drive folders.
    """
    raw = (config or {}).get("accounts") or []
    if not isinstance(raw, list):
        LOGGER.warning("accounts: must be a list; ignoring it")
        return [], {}
    if not raw:
        # A single-account config never reads anything else here.
        return [], {}
    main = (config_parser.get_username(config=config) or "").lower()
    main_id = primary_id(config)
    main_folder = primary_folder(config)
    accounts: list[Account] = []
    blocked: dict[str, str] = {}
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            LOGGER.warning(f"accounts[{index}]: expected id and username; skipping")
            continue
        account_id = str(entry.get("id") or "").strip()
        username = str(entry.get("username") or "").strip()
        if not _ID_PATTERN.match(account_id):
            LOGGER.warning(f"accounts[{index}]: id must be lowercase letters, digits, - or _; skipping")
            continue
        if account_id in _RESERVED_IDS:
            LOGGER.warning(f"accounts[{index}]: {account_id} is a name the pages use; choose another id; skipping")
            continue
        if account_id in seen:
            LOGGER.warning(f"accounts[{index}]: id {account_id} is used twice; skipping the second")
            continue
        username = username or pinned_username(account_id) or ""
        if username and "@" not in username:
            LOGGER.warning(f"accounts[{index}] ({account_id}): username must be an Apple ID; skipping")
            continue
        if username and username.lower() == main:
            LOGGER.warning(f"accounts[{index}] ({account_id}): that is the main Apple ID; skipping")
            continue
        seen.add(account_id)
        problem = _clash(config, entry, account_id, main_id, main_folder, accounts)
        if problem:
            LOGGER.warning(f"accounts[{index}] ({account_id}): {problem}; skipping")
            blocked[account_id] = problem
            continue
        name = str(entry.get("name") or "").strip()[:40] or None
        folder = str(entry.get("folder") or "").strip() or account_id
        accounts.append(Account(id=account_id, username=username or None, name=name, folder=folder))
    return accounts, blocked


def _clash(
    config: dict | None,
    entry: dict,
    account_id: str,
    main_id: str,
    main_folder: str,
    members: list[Account],
) -> str | None:
    """What to change when this entry's id or folder is already someone's, else None."""
    if account_id == main_id:
        return "its id is also the main account's. Change id on this entry, or set app.credentials.name"
    folder = str(entry.get("folder") or "").strip() or account_id
    problem = folder_problem(folder)
    if problem:
        return f"{problem}. Change folder on this entry"
    if _same_folder(folder, main_folder):
        return f"its folder {folder} is the main account's. Set folder on this entry"
    if any(_same_folder(folder, name) for name in outside_folders(config)):
        return f"its folder {folder} is where the main account keeps a library. Set folder on this entry"
    for other in members:
        if _same_folder(folder, other.folder):
            return f"its folder {folder} is already {other.id}'s. Set folder on this entry"
    return None


def get_accounts(config: dict | None) -> list[Account]:
    """Valid entries of ``accounts:``, in config order.

    An entry is skipped, with a warning, when its id isn't a short
    lowercase slug, repeats an earlier id, has no username, names the
    main Apple ID (that account already has its session), or its id or
    folder is already another account's (``get_blocked`` says which).
    """
    return _resolve(config)[0]


def get_blocked(config: dict | None) -> dict[str, str]:
    """Entries held back by an id or folder clash: id -> what to change."""
    return _resolve(config)[1]


def household_mode(config: dict | None) -> bool:
    """Whether any account beyond the main one is configured."""
    return bool(get_accounts(config))


def get_account(config: dict | None, account_id: str) -> Account | None:
    """The configured account with this id, or None."""
    return next((a for a in get_accounts(config) if a.id == account_id), None)


def account_directory(account_id: str) -> str:
    """Everything kept for one account: its pinned Apple ID and session."""
    return os.path.join(config_dir(), "accounts", account_id)


def cookie_directory(account_id: str) -> str:
    """Where this account's saved session lives."""
    return os.path.join(account_directory(account_id), "session_data")


def _pin_path(account_id: str) -> str:
    return os.path.join(account_directory(account_id), "account.json")


def pinned_username(account_id: str) -> str | None:
    """The Apple ID the account's first sign-in used, if any."""
    try:
        with open(_pin_path(account_id), encoding="utf-8") as f:
            value = json.load(f).get("username")
    except OSError, ValueError, AttributeError:
        return None
    return value if isinstance(value, str) and value else None


def pin_username(account_id: str, username: str) -> None:
    """Remember which Apple ID this account is, so later links reuse it."""
    os.makedirs(account_directory(account_id), mode=0o700, exist_ok=True)
    temp = _pin_path(account_id) + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump({"username": username}, f)
    os.replace(temp, _pin_path(account_id))


def forget(account_id: str) -> None:
    """Drop the account's pinned Apple ID and saved session.

    The next sign-in asks for an Apple ID again. Photos already
    backed up are not touched; they live under the backup folders.
    """
    shutil.rmtree(account_directory(account_id), ignore_errors=True)


def session_saved(account_id: str) -> bool:
    """True when a sign-in has left a session for this account.

    Says nothing about whether Apple still accepts it; only a sign-in can.
    """
    directory = cookie_directory(account_id)
    try:
        return any(entry.is_file() for entry in os.scandir(directory))
    except OSError:
        return False


# Photo settings a member entry may change. The rest are shared with the
# primary, and some of them (file name style, sizes) are process-wide
# switches that two passes running at once must agree on.
MEMBER_PHOTO_KEYS = frozenset(
    {
        "folder_format",
        "folder_timezone",
        "all_folder",
        "adopt",
        "remove_obsolete",
        "obsolete_delete_limit_percent",
    },
)


# Drive settings a member entry may change. Filters and the ignore list
# are not inherited either: they name the main account's own folders.
MEMBER_DRIVE_KEYS = frozenset({"enabled", "remove_obsolete"})


def _entry(config: dict | None, account_id: str) -> dict:
    for entry in (config or {}).get("accounts") or []:
        if isinstance(entry, dict) and str(entry.get("id") or "").strip() == account_id:
            return entry
    return {}


def member_config(config: dict, account: Account) -> dict:
    """The config a member's passes run with.

    The shared config with the member's Apple ID; the personal library
    fills ``<photos destination>/<folder>`` (``member_sync`` adds a
    Shared Library the member owns, in a subfolder), cleanup off, then the
    entry's allowed photo settings on top; Drive as ``member_drive`` says.
    A plain dict every ``config_parser`` getter accepts.
    """
    effective = copy.deepcopy(config)
    drive = member_drive(config, account)
    if drive is None:
        effective.pop("drive", None)
    else:
        effective["drive"] = drive
    effective.pop("accounts", None)
    app = effective.setdefault("app", {})
    credentials = app.get("credentials")
    app["credentials"] = dict(credentials) if isinstance(credentials, dict) else {}
    app["credentials"]["username"] = account.username
    photos = effective.get("photos")
    photos = dict(photos) if isinstance(photos, dict) else {}
    filters = photos.get("filters")
    filters = dict(filters) if isinstance(filters, dict) else {}
    filters["libraries"] = ["PrimarySync"]
    filters.pop("albums", None)
    photos["filters"] = filters
    photos["all_albums"] = False
    photos.pop("library_destinations", None)
    photos.pop("immich", None)  # the main account's step
    # The main account's step. With it on, a member's pass would write the
    # photo index over the one that step reads.
    photos.pop("shared_albums", None)
    photos["destination"] = os.path.join(_destination(photos, DEFAULT_PHOTOS_DESTINATION), account.folder)
    photos["remove_obsolete"] = False
    overrides = _entry(config, account.id).get("photos")
    for key, value in (overrides if isinstance(overrides, dict) else {}).items():
        if key in MEMBER_PHOTO_KEYS:
            photos[key] = copy.deepcopy(value)
        else:
            LOGGER.warning(f"accounts ({account.id}): photos.{key} is shared with the main account; ignoring it")
    effective["photos"] = photos
    effective[SPACE_KEY] = account.folder
    return effective


def _destination(section: object, default: str) -> str:
    """A ``photos`` or ``drive`` section's destination, or the default."""
    value = section.get("destination") if isinstance(section, dict) else None
    return str(value or default)


def move_marker_path() -> str:
    """The file whose presence says the main account's files are in its own folder."""
    return os.path.join(config_dir(), "household.json")


def moved_folder() -> str | None:
    """The folder the main account's files moved into, if they have."""
    try:
        with open(move_marker_path(), encoding="utf-8") as f:
            data = json.load(f)
    except OSError, ValueError:
        return None
    value = data.get("folder") if isinstance(data, dict) and data.get("moved") is True else None
    return value if isinstance(value, str) else None


def move_done(folder: str) -> bool:
    """Whether the main account's files have moved into ``folder``.

    Until they have, the main account keeps syncing where it always has
    and members wait (``household_move``).
    """
    try:
        with open(move_marker_path(), encoding="utf-8") as f:
            data = json.load(f)
    except OSError, ValueError:
        return False
    return isinstance(data, dict) and data.get("moved") is True and data.get("folder") == folder


def primary_config(config: dict | None) -> dict | None:
    """The config the main account's passes run with.

    The config itself unless household mode is on and the move into the
    main account's folder is done; then a copy whose photo and Drive
    destinations end in that folder. Everything else the config says
    applies inside it. A config without ``accounts:`` is returned as is.
    """
    if not config or not household_mode(config):
        return config
    folder = primary_folder(config)
    if not move_done(folder):
        old = moved_folder()
        if old is not None:
            return {**config, HOLD_KEY: old}
        # Until the move is done the main account syncs exactly as it always has.
        return config
    mapped = bool(_mapping(config))
    effective = copy.deepcopy(config)
    if mapped:
        # Paths from the photos root: its files are already where they say,
        # so the photos destination stays the root.
        effective["photos"]["library_destinations"] = library_paths(config, log=True)
        effective[ROOT_KEY] = folder
    sections = (("drive", DEFAULT_DRIVE_DESTINATION),)
    if not mapped:
        sections = (("photos", DEFAULT_PHOTOS_DESTINATION), *sections)
    for section, default in sections:
        if section in effective:
            value = effective[section]
            value = dict(value) if isinstance(value, dict) else {}
            value["destination"] = os.path.join(_destination(value, default), folder)
            effective[section] = value
    effective[SPACE_KEY] = folder
    return effective


def marker_dir(config: dict, destination: str, service: str) -> str:
    """Where the ``.mounted`` marker for a destination lives.

    At the top of ``photos/`` or ``drive/``: the mount is that folder,
    not an account's space inside it. Photos for a main account that maps
    its libraries from the root have no space: the destination is the top.
    """
    if not config.get(SPACE_KEY) or (service == "photos" and config.get(ROOT_KEY)):
        return destination
    return os.path.dirname(destination)


def _drive_entry(config: dict | None, account_id: str) -> dict:
    value = _entry(config, account_id).get("drive")
    if value is False:
        return {"enabled": False}
    return value if isinstance(value, dict) else {}


def drive_enabled(config: dict | None, account: Account) -> bool:
    """Whether this member's Drive is backed up: on unless switched off."""
    if not isinstance((config or {}).get("drive"), dict):
        return False
    return _drive_entry(config, account.id).get("enabled", True) is not False


def member_drive(config: dict, account: Account) -> dict | None:
    """A member's ``drive:`` section, or None when their Drive is off.

    The main account's section without its filters and ignore list, into
    ``<drive destination>/<folder>``, cleanup off, then the entry's
    allowed Drive settings on top.
    """
    if not drive_enabled(config, account):
        return None
    drive = {k: copy.deepcopy(v) for k, v in config["drive"].items() if k not in ("filters", "ignore")}
    drive["destination"] = os.path.join(_destination(drive, DEFAULT_DRIVE_DESTINATION), account.folder)
    drive["remove_obsolete"] = False
    for key, value in _drive_entry(config, account.id).items():
        if key in MEMBER_DRIVE_KEYS:
            if key != "enabled":
                drive[key] = copy.deepcopy(value)
        else:
            LOGGER.warning(f"accounts ({account.id}): drive.{key} is shared with the main account; ignoring it")
    return drive


def _is_shared(library: str) -> bool:
    return library == "SharedLibrary" or library.startswith("SharedSync-")


def shared_library_folder(config: dict | None) -> str | None:
    """Where the main account's backup keeps the Shared Library, or None.

    Members skip the Shared Library (``member_config``): everyone in it
    sees the same photos, and the main account already backs them up. The
    household page says where. None when the main account doesn't sync
    it either. A trailing zone name (``SharedSync-<id>``) is left off.
    """
    photos = (config or {}).get("photos")
    if not isinstance(photos, dict):
        return None
    filters = photos.get("filters") if isinstance(photos.get("filters"), dict) else {}
    libraries = filters.get("libraries")
    if isinstance(libraries, list) and not any(_is_shared(str(name)) for name in libraries):
        return None
    destination = str(photos.get("destination") or "photos").strip("/")
    mapping = photos.get("library_destinations") if isinstance(photos.get("library_destinations"), dict) else {}
    subdir = next((str(folder) for name, folder in mapping.items() if _is_shared(str(name))), None)
    if subdir is None:
        # With paths from the photos root, a library the mapping doesn't name is kept in the main folder.
        subdir = str(config.get(ROOT_KEY) or "")
    subdir = subdir.strip("/")
    if os.path.basename(subdir).startswith("SharedSync-"):
        subdir = os.path.dirname(subdir)
    return os.path.normpath(f"{destination}/{subdir}") if subdir else destination
