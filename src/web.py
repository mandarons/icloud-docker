"""Web UI for icloud-docker.

Goal — give the user a single page they can hit from any device to:
  1) (primary) authenticate / re-authenticate Apple ID + 2FA;
  2) (secondary) confirm config paths, mount markers, and last-sync status;
  3) (tertiary) tail the recent log lines.

The web server runs in a daemon thread spawned from ``main.py`` alongside
the existing ``sync.sync()`` loop. The two share state through the
filesystem (keyring, session cookies, log file). No new persistence layer.

Designed for **LAN- or proxy-trusted** exposure. There is no built-in
login on this UI — put Cloudflare Access / Authelia / Tailscale in front
when exposing publicly. Opt-out via ``app.web_ui.enabled: false`` in
``config.yaml``.
"""

__author__ = "Mandar Patil (mandarons@pm.me)"

import base64
import hmac
import json
import os
import re
import secrets
import shutil
import struct
import tempfile
import threading
import time
from typing import Any

from flask import Flask, g, has_request_context, jsonify, redirect, render_template, request, url_for
from werkzeug.serving import make_server

from src import (
    CHINA_HOME_ENDPOINT,
    CHINA_SETUP_ENDPOINT,
    DEFAULT_CONFIG_FILE_PATH,
    DEFAULT_COOKIE_DIRECTORY,
    ENV_CONFIG_FILE_PATH_KEY,
    ENV_ICLOUD_PASSWORD_KEY,
    accounts,
    config_parser,
    dashboard_view,
    get_logger,
    household_move,
    read_config,
    settings_view,
    web_signals,
)
from src.config_utils import get_config_value_or_none

LOGGER = get_logger()

# Module-level holder for the live icloudpy session created during
# POST /auth/password, so POST /auth/code can call validate_2fa_code on
# the SAME session. Cleared after a successful trust_session or via
# POST /auth/reset.
_PENDING_AUTH: dict[str, Any] = {}
_AUTH_LOCK = threading.Lock()

# Drop stale pending auth after this many seconds. The half-finished
# sign-in in ``_PENDING_AUTH["api"]`` holds the submitted Apple ID password
# in process memory while waiting for the user's code or key; without an
# expiry it would linger indefinitely if the user closed the browser tab
# mid-flow. 10 min is generous for typing a code. The password is never
# written anywhere.
_PENDING_AUTH_TTL_SECONDS = 600

# Apple IDs whose last web sign-in used a password other than the stored
# one, so the stored copy is probably out of date. The dashboard offers to
# remove it; nothing removes it unasked. Each maps to a keyed fingerprint
# of the stored password it was compared with, so the notice goes away by
# itself once that password is replaced or removed some other way (the
# `icloud` command runs in another process). Memory only: after a restart
# the plain stored-password notice is still shown.
_OUTDATED_PASSWORD: dict[str, bytes] = {}
_FINGERPRINT_KEY = secrets.token_bytes(32)


def _fingerprint(password: str) -> bytes:
    return hmac.new(_FINGERPRINT_KEY, password.encode("utf-8"), "sha256").digest()


def _stale_stored_fingerprint(username: str, password: str | None) -> bytes | None:
    """Fingerprint of the stored password if one is stored (not from the
    environment) and differs from ``password``; otherwise None."""
    if not password or os.environ.get(ENV_ICLOUD_PASSWORD_KEY):
        return None
    try:
        stored = _stored_password(username)
    except Exception as e:  # advisory only; never fail a sign-in over it
        LOGGER.debug(f"Web UI keyring probe raised: {e!s}")
        return None
    if stored is None or stored == password:
        return None
    return _fingerprint(stored)


def _note_sign_in(username: str | None, *, stale_stored: bytes | None) -> None:
    """Remember whether a completed sign-in showed the stored password is out of date."""
    if not username:
        return
    with _AUTH_LOCK:
        if stale_stored is not None:
            _OUTDATED_PASSWORD[username] = stale_stored
        else:
            _OUTDATED_PASSWORD.pop(username, None)


def _stored_password_outdated(username: str | None) -> bool:
    """True while the stored password is still the one a sign-in showed is stale.

    Reads the keyring only for an Apple ID that was flagged."""
    if not username:
        return False
    with _AUTH_LOCK:
        flagged = _OUTDATED_PASSWORD.get(username)
    if flagged is None or os.environ.get(ENV_ICLOUD_PASSWORD_KEY):
        return False
    try:
        stored = _stored_password(username)
    except Exception as e:  # advisory only; never break a render
        LOGGER.debug(f"Web UI keyring probe raised: {e!s}")
        return False
    return stored is not None and hmac.compare_digest(_fingerprint(stored), flagged)


def _wake_sync_loop() -> None:
    """Cut short the auth-retry wait after a re-auth succeeds.

    Without this the loop serves out the rest of an interval that began
    before the problem was solved -- the user completes the sign-in and
    the dashboard keeps reporting the sync as stopped for up to
    ``retry_login_interval``.

    It also clears the loop's "blocked" flag: the caller redirects to the
    dashboard at once, seconds before the loop wakes and clears it itself,
    so the page the user lands on would still say the sync is stopped. If
    the loop then fails again it records the block afresh.

    Best-effort: a missed nudge costs a delay, never correctness.
    """
    try:
        web_signals.record_reauth_completed()
        web_signals.record_auth_blocked(blocked=False)
    except Exception as e:  # noqa: BLE001 - never fail a successful sign-in
        LOGGER.debug(f"could not signal the completed re-auth: {e!s}")


def _pending_auth_is_stale() -> bool:
    """True when the in-memory password is older than the TTL.

    Caller must hold ``_AUTH_LOCK``. Returns False for an empty dict
    (nothing to expire) and for entries that pre-date stashed_at
    bookkeeping (defensive — we never penalise a fresh stash).
    """
    if not _PENDING_AUTH:
        return False
    stashed_at = _PENDING_AUTH.get("stashed_at")
    if stashed_at is None:
        return False
    return (time.monotonic() - stashed_at) > _PENDING_AUTH_TTL_SECONDS


def _clear_pending_auth_unlocked() -> None:
    """Forget the pending auth, and a security-key ceremony's private cookie
    jar with it -- it holds that ceremony's Apple session cookies, and an
    abandoned ceremony would otherwise leave them in the temp dir until the
    container restarts. Caller holds the lock."""
    _discard_ceremony_dir(_PENDING_AUTH.get("cookie_dir"))
    _PENDING_AUTH.clear()


def _expire_stale_pending_auth_unlocked() -> None:
    """If the pending auth is older than the TTL, wipe it. Caller holds the lock."""
    if _pending_auth_is_stale():
        LOGGER.info("Web UI: expiring stale _PENDING_AUTH past TTL.")
        _clear_pending_auth_unlocked()


# CSRF defence. Threat model: even with the default host pinned to
# 127.0.0.1, a user who opts into LAN exposure (host: 0.0.0.0) AND lacks
# a proper auth proxy in front would otherwise be vulnerable to a
# same-network attacker who tricks them into loading a page that posts
# to ``/auth/refresh-trust`` or ``/api/sync``. Double-submit cookie
# pattern: per-process random token, set as a SameSite=Strict cookie,
# required on every state-changing POST as either a form field
# ``csrf_token`` or an ``X-CSRF-Token`` header. SameSite=Strict alone
# already blocks the cross-site cookie send in modern browsers; the
# server-side compare is belt-and-braces for older clients.
_CSRF_TOKEN = secrets.token_urlsafe(32)
_CSRF_COOKIE_NAME = "csrf_token"


def _get_csrf_token() -> str:
    """Expose the token to templates (so forms can embed it) and to
    tests (so they can post it). Process-lifetime, regenerated on
    restart -- enough for a single-user operator console."""
    return _CSRF_TOKEN


def _require_csrf() -> tuple[Any, int] | None:
    """Validate CSRF token on the current request. Returns ``None``
    when the request is allowed, or a ``(response, status)`` tuple
    when it should be rejected. Use at the top of every state-
    changing endpoint:

        rejection = _require_csrf()
        if rejection is not None:
            return rejection

    **Calling from a script / monitor.** Every state-changing endpoint
    needs BOTH the CSRF cookie and a matching token, so a bare
    ``curl -X POST /api/sync -d service=drive`` gets a 403. The cookie
    is only set by a prior page load, so fetch it first and echo it
    back in the ``X-CSRF-Token`` header::

        curl -c jar -s http://127.0.0.1:8080/ >/dev/null
        TOKEN=$(awk '/csrf_token/ {print $7}' jar)
        curl -b jar -H "X-CSRF-Token: $TOKEN" \
             -X POST http://127.0.0.1:8080/api/sync -d service=drive

    The 403 bodies name which leg failed ("CSRF cookie missing or
    stale" vs "CSRF token mismatch") so the fix is obvious.
    """
    cookie = request.cookies.get(_CSRF_COOKIE_NAME)
    submitted = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    # The cookie must match this process's token AND the submitted value
    # must match the cookie. Browsers won't include a SameSite=Strict
    # cookie on a cross-site POST, so the cookie absence alone is the
    # primary signal; the form/header echo is the belt-and-braces leg.
    if not cookie or not hmac.compare_digest(cookie, _CSRF_TOKEN):
        return jsonify({"error": "CSRF cookie missing or stale"}), 403
    if not submitted or not hmac.compare_digest(submitted, cookie):
        return jsonify({"error": "CSRF token mismatch"}), 403
    return None


def _current_config_path() -> str:
    """Resolve the active config path the same way sync.py does."""
    return os.environ.get(ENV_CONFIG_FILE_PATH_KEY, DEFAULT_CONFIG_FILE_PATH)


def _load_current_config() -> dict | None:
    """Re-read config.yaml fresh on every request so edits show up live.

    Defensive: mandarons' ``read_config`` reaches into
    ``config["app"]["credentials"]["username"]`` unconditionally and
    crashes if the credentials block is missing. Catch that so a partial
    config (e.g. fresh install with only ``app.logger`` set) still lets
    the web UI render the setup-needed state instead of 500-ing.
    """
    path = _current_config_path()
    if not os.path.isfile(path):
        return None
    try:
        config = read_config(config_path=path)
        if has_request_context():
            # The header's "Account"/"Accounts" label, counted from the read
            # this request already makes rather than a second one.
            g.apple_ids = 1 + len(accounts.get_accounts(config))
        return config
    except Exception as e:
        # Broad on purpose: ``/api/health`` exists for external monitors
        # and must be robust against any config-loading failure (YAML
        # parse errors, permission denied, missing credentials block,
        # ruamel internals raising). A 500 on /api/health blinds the
        # monitor; rendering a "config error" state lets the user fix
        # it via the UI.
        LOGGER.warning(f"Web UI: read_config failed: {e!s}")
        return None


def _get_marker_filename(config: dict) -> str:
    """Marker filename from ``app.mount_marker_filename`` (default ``.mounted``)."""
    return config_parser.get_mount_marker_filename(config=config)


def _get_require_mount_marker(config: dict, service: str) -> bool:
    """``{drive,photos}.require_mount_marker`` for the given service."""
    getter = getattr(config_parser, f"get_{service}_require_mount_marker")
    return bool(getter(config=config))


def _get_library_destinations(config: dict) -> dict[str, str]:
    """``photos.library_destinations`` mapping (empty dict when unset)."""
    return config_parser.get_photos_library_destinations(config=config) or {}


def _get_configured_libraries(config: dict) -> list[str]:
    """Libraries the operator named: ``photos.filters.libraries``, then any
    ``photos.library_destinations`` keys, in config order.

    Read directly rather than through ``get_photos_libraries_filter``, which
    logs "downloading all libraries" whenever the filter is unset -- once per
    dashboard load.
    """
    named = get_config_value_or_none(config=config, config_path=["photos", "filters", "libraries"]) or []
    if isinstance(named, str):
        # ``libraries: PrimarySync`` rather than a list -- iterating the
        # string would list one library per character.
        named = [named]
    named = [n for n in named if isinstance(n, str)]
    return list(dict.fromkeys(named + list(_get_library_destinations(config=config))))


def _immich_hearts_status(config: dict, service: str, state: dict) -> dict | None:
    """The Photos card's Immich hearts record: shown only while hearts are on, or being tried out."""
    immich = get_config_value_or_none(config=config, config_path=["photos", "immich"])
    mode = immich.get("hearts") if isinstance(immich, dict) else None
    return state.get("immich_hearts") if service == "photos" and mode in (True, "on", "dry_run") else None


def _shared_albums_status(config: dict, service: str, state: dict) -> dict | None:
    """The Photos card's Shared Albums record: shown only while the feature is on, "first run" until it reports.

    Reads the raw setting so a bad value is not warned about on every page load.
    """
    if service != "photos" or not get_config_value_or_none(config=config, config_path=["photos", "shared_albums"]):
        return None
    return state.get("shared_albums") or {"first_run": True}


def _build_service(config: dict, service: str, marker_filename: str) -> dict[str, Any]:
    """Compose a single service entry (Photos or Drive) for /api/status."""
    if service == "photos":
        # Read-only on purpose: ``prepare_*_destination`` calls
        # ``join_and_ensure_path`` (mkdir), so a plain ``GET /api/status``
        # would write to disk -- and 500 the whole dashboard on a
        # read-only destination mount. Composing the non-mutating getters
        # lets a read-only or absent destination degrade to
        # ``destination_exists: false`` instead.
        destination = os.path.join(
            config_parser.get_root_destination_path(config=config),
            config_parser.get_photos_destination_path(config=config),
        )
        interval = config_parser.get_photos_sync_interval(
            config=config,
            log_messages=False,
        )
        name = "Photos"
        library_destinations = _get_library_destinations(config=config)
    else:
        destination = os.path.join(
            config_parser.get_root_destination_path(config=config),
            config_parser.get_drive_destination_path(config=config),
        )
        interval = config_parser.get_drive_sync_interval(
            config=config,
            log_messages=False,
        )
        name = "Drive"
        library_destinations = {}

    marker_path = os.path.join(accounts.marker_dir(config, destination, service), marker_filename)
    state = web_signals.get_sync_state(service=service)
    stats = None
    if state:
        completed_at = state.get("completed_at")
        stats = {
            "completed_at": completed_at,
            "last_sync_relative": (web_signals.format_relative_time(completed_at) if completed_at else None),
            "files_downloaded": state.get("files_downloaded"),
            "files_skipped": state.get("files_skipped"),
            "files_removed": state.get("files_removed"),
            # Named for what it is: the last COMPLETED cycle's
            # downloaded+skipped total. The state record overwrites per
            # cycle rather than accumulating, so this is not a running
            # count of files on disk.
            "last_cycle_total": (
                (state.get("files_downloaded") or 0) + (state.get("files_skipped") or 0)
                if (state.get("files_downloaded") is not None or state.get("files_skipped") is not None)
                else None
            ),
            "errors": state.get("errors", 0),
            "duration_seconds": state.get("duration_seconds"),
        }
    return {
        "name": name,
        "destination": destination,
        "destination_exists": os.path.isdir(destination),
        "sync_interval_s": interval,
        "require_mount_marker": _get_require_mount_marker(
            config=config,
            service=service,
        ),
        "marker_present": os.path.isfile(marker_path),
        "marker_path": marker_path,
        "library_destinations": library_destinations,
        "libraries": (
            _build_libraries(_get_configured_libraries(config=config), library_destinations)
            if service == "photos"
            else []
        ),
        "stats": stats,
        "immich_hearts": _immich_hearts_status(config, service, state),
        # Written by the Shared Albums step into the same record, so no extra read.
        # Until the step first finishes, a switched-on feature says its first
        # run is the slow one.
        "shared_albums": _shared_albums_status(config, service, state),
        "syncing_since_relative": (
            web_signals.format_relative_time(state["running_since"]) if state.get("running_since") else None
        ),
        "force_sync_pending": service in web_signals.pending_force_syncs(),
    }


def _logger_filename(config: dict | None) -> str:
    """Resolve where ``sync.py`` is writing log lines. Best-effort.

    Reads ``app.logger.filename`` directly off the config dict to avoid
    introducing a new ``config_parser`` helper just for this — keeps the
    upstream PR diff small.
    """
    if not config:
        return ""
    try:
        return config.get("app", {}).get("logger", {}).get("filename", "") or ""
    except AttributeError:
        return ""


def _tail_log_file(path: str, lines: int = 200) -> list[str]:
    """Return the last ``lines`` lines of ``path``.

    Best-effort: missing path, unreadable file, or decode failure all
    return an empty list. Reads from the end in 8 KiB blocks so the cost
    is bounded by ``lines * average_line_length`` rather than file size.
    """
    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            block = 8192
            data = b""
            while size > 0 and data.count(b"\n") <= lines:
                read_size = min(block, size)
                size -= read_size
                f.seek(size)
                data = f.read(read_size) + data
        return data.decode("utf-8", errors="replace").splitlines()[-lines:]
    except OSError as e:
        LOGGER.warning(f"Web UI could not tail log {path}: {e!s}")
        return []


def _build_status(config: dict | None) -> dict[str, Any]:
    """Compose the payload returned by /api/status (and consumed by the
    dashboard template)."""
    if not config:
        return {
            "config_loaded": False,
            "config_path": _current_config_path(),
            "username": None,
            "services": [],
        }

    # Household mode: where the main account's files are once they have moved.
    household_config = config
    config = accounts.primary_config(household_config)
    marker_filename = _get_marker_filename(config=config)
    services = []
    if "photos" in config:
        services.append(
            _build_service(
                config=config,
                service="photos",
                marker_filename=marker_filename,
            ),
        )
    if "drive" in config:
        services.append(
            _build_service(
                config=config,
                service="drive",
                marker_filename=marker_filename,
            ),
        )

    username = config_parser.get_username(config=config)
    trust = web_signals.get_trust_state()
    trust_expires_at = trust.get("expires_at")
    trust_days_remaining: int | None = None
    if trust_expires_at:
        try:
            import datetime

            exp = datetime.datetime.fromisoformat(trust_expires_at)
            now = datetime.datetime.now(tz=exp.tzinfo) if exp.tzinfo else datetime.datetime.now()
            trust_days_remaining = (exp - now).days
        except (
            ValueError,
            TypeError,
        ):  # pragma: no cover -- defensive against malformed iso
            trust_days_remaining = None
    return {
        "config_loaded": True,
        "config_path": _current_config_path(),
        "username": username,
        "region": config_parser.get_region(config=config),
        "marker_filename": marker_filename,
        "services": services,
        "auth_state": _detect_auth_state(username=username),
        # Which mode the container is in, and why the loop says it is stuck.
        # Without these the pill tells a password-free install that its
        # keyring is populated and blames every stoppage on a second factor.
        "password_stored": _password_is_stored(username) if username else False,
        # Deleting the keyring entry does not stick while this is set: the
        # sync loop writes it back every cycle.
        "password_from_env": bool(os.environ.get(ENV_ICLOUD_PASSWORD_KEY)),
        "stored_password_outdated": _stored_password_outdated(username),
        "auth_blocked_reason": web_signals.get_auth_blocked().get("reason"),
        "auth_method": web_signals.get_auth_method(username) if username else None,
        "force_sync_pending": web_signals.pending_force_syncs(),
        "trust_expires_at": trust_expires_at,
        "trust_days_remaining": trust_days_remaining,
        # Other Apple IDs in the household, and whether each has signed in.
        # A directory listing per account; no network.
        "household": _household_rows(household_config),
        "household_move": _move_view(household_config),
    }


def _household_rows(config: dict) -> list[dict[str, Any]]:
    """The members, then entries held back because an id or folder is taken."""
    move = household_move.state(config)
    rows = [
        {
            "id": a.id,
            "name": a.label,
            "username": a.username,
            "session_saved": accounts.session_saved(a.id),
            "backup": _member_backup(a.id, config),
            "move": move if move in ("needed", "error") else None,
        }
        for a in accounts.get_accounts(config)
    ]
    rows += [
        {
            "id": account_id,
            "name": account_id.replace("_", " ").title(),
            "username": None,
            "blocked": f"{text[:1].upper()}{text[1:]}.",
        }
        for account_id, text in accounts.get_blocked(config).items()
    ]
    return rows


def _move_view(config: dict) -> dict[str, Any] | None:
    """The move of the main account's files, while it is still to do; else None."""
    state = household_move.state(config)
    if state in ("off", "done"):
        return None
    return {
        "state": state,
        "folder": accounts.primary_folder(config),
        "error": household_move.last_error(),
        "reason": household_move.unavailable(config) if state == "unavailable" else None,
        "hold": household_move.renamed_message(config) if state == "renamed" else None,
    }


_MEMBER_LABELS = {
    "needs_sign_in": "needs sign-in",
    "checking": "checking the folder",
    "review": "report ready",
    "syncing": "backing up now",
    "ok": "backed up",
    "blocked": "not syncing",
    "error": "last pass failed",
}


def _time_left(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "less than a minute left"
    if minutes < 90:
        return f"about {minutes} min left"
    return f"about {round(minutes / 60)} h left"


def _member_progress(status: str, member: dict, photos: dict, drive: dict) -> str | None:
    """How far a long check or backup has got, and whether stopping it is safe.

    From fields the passes already write; nothing is listed or fetched.
    """
    if status == "checking":
        checked, total = member.get("checked"), member.get("total")
        parts = []
        if isinstance(checked, int) and checked > 0:
            parts.append(f"{checked:,} of {total:,} photos checked" if isinstance(total, int) else f"{checked:,} photos checked")
            elapsed = time.time() - float(member.get("status_at") or time.time())
            if isinstance(total, int) and total > checked and elapsed >= 60:
                parts.append(_time_left((total - checked) * elapsed / checked))
        line = " · ".join(parts)
        return (line + ". " if line else "") + "Nothing changes while it checks, so stopping is safe."
    if status == "syncing":
        since = photos.get("running_since") or drive.get("running_since")
        started = f"Started {web_signals.format_relative_time(since).replace('Just now', 'just now')}. " if since else ""
        return started + "Stopping is safe: the next backup picks up where this one left off."
    return None


def _member_backup(account_id: str, config: dict | None = None) -> dict[str, Any]:
    """A member's backup, from their own state file. Small reads, no network."""
    with web_signals.as_account(account_id):
        member = web_signals.get_member()
        photos = web_signals.get_sync_state("photos")
        drive = web_signals.get_sync_state("drive")
    status = member.get("status") or "waiting"
    if photos.get("running_since") or drive.get("running_since"):
        status = "syncing"
    completed = photos.get("completed_at")
    drive_done = drive.get("completed_at")
    account = accounts.get_account(config, account_id) if config else None
    return {
        "status": status,
        "label": _MEMBER_LABELS.get(status, "waiting for the first pass"),
        "detail": member.get("detail"),
        "progress": _member_progress(status, member, photos, drive),
        "report": member.get("report") if isinstance(member.get("report"), dict) else None,
        "approved": bool(member.get("approved")),
        "last_sync_relative": web_signals.format_relative_time(completed) if completed else None,
        "files_downloaded": photos.get("files_downloaded"),
        "adopted": member.get("adopted"),
        "shared": _member_shared_library(config, account, member),
        "drive": {
            # None when the config wasn't read: the switch is then not shown.
            "on": accounts.drive_enabled(config, account) if account else None,
            "available": bool(config and isinstance(config.get("drive"), dict)),
            "running": bool(drive.get("running_since")),
            "last_sync_relative": web_signals.format_relative_time(drive_done) if drive_done else None,
            "files_downloaded": drive.get("files_downloaded"),
            "files_skipped": drive.get("files_skipped"),
        },
    }


def _member_shared_library(
    config: dict | None,
    account: accounts.Account | None,
    member: dict[str, Any],
) -> dict[str, Any] | None:
    """The member's Shared Library and the backup that holds it, or None.

    A Shared Library is backed up by one account only. When that is
    another account, its backup of the library is shown here as the
    member's own: where the files are and when they were last backed up.
    Small reads of the owner's state file, no network.
    """
    if config is None or account is None:
        return None
    if member.get("shared_library"):
        owner = account
        by = None
    elif member.get("shared_by"):
        owner_id = member.get("shared_owner")
        owner = accounts.get_account(config, owner_id) if owner_id else None
        if owner_id and owner is None:
            return None  # that account was removed; the next pass decides again
        by = member["shared_by"]
    else:
        return None
    if owner is None:
        state = web_signals.get_library_states()
        folder = accounts.shared_library_folder(accounts.primary_config(config))
    else:
        with web_signals.as_account(owner.id):
            state = web_signals.get_library_states()
            relative = member.get("shared_library") if owner is account else web_signals.get_member().get("shared_library")
        destination = accounts.member_config(config, owner)["photos"]["destination"]
        folder = os.path.join(destination, relative) if relative else None
    library = state.get(member.get("shared_zone") or "", {})
    completed = library.get("completed_at")
    return {
        "by": by,
        "folder": folder,
        "running": library.get("state") == "syncing",
        "failed": library.get("state") == "failed",
        "last_sync_relative": web_signals.format_relative_time(completed).replace("Just now", "just now")
        if completed
        else None,
    }


def _build_libraries(configured: list[str], library_destinations: dict[str, str]) -> list[dict[str, Any]]:
    """One row per photo library: where it goes and how it last went.

    Only libraries this container actually syncs are listed: the ones the
    operator named in config, plus any that have completed a sync or are
    syncing right now. An account can carry libraries that never serve
    anything -- there is nothing to do with them, so they are left out
    rather than shown as a permanent failure. The log still records every
    attempt, and naming a library in config always lists it.

    Configured libraries come first, in config order.
    """
    states = web_signals.get_library_states()
    rows = []
    active = sorted(
        n
        for n, entry in states.items()
        if n not in configured and (entry.get("completed_at") or entry.get("state") == "syncing")
    )
    for name in configured + active:
        entry = states.get(name, {})
        completed_at = entry.get("completed_at")
        rows.append(
            {
                "name": name,
                "subdir": library_destinations.get(name),
                "state": entry.get("state"),
                "error": entry.get("error"),
                "indexing": entry.get("indexing"),
                "completed_relative": (
                    web_signals.format_relative_time(completed_at) if completed_at else None
                ),
            },
        )
    return rows


def _password_is_stored(username: str) -> bool:
    """True when a password is cached for this Apple ID."""
    try:
        from icloudpy import utils as icloudpy_utils

        return bool(icloudpy_utils.password_exists_in_keyring(username))
    except Exception as e:  # pragma: no cover - advisory, never breaks a render
        LOGGER.debug(f"Web UI keyring probe raised: {e!s}")
        return False


def _saved_session_exists(username: str) -> bool:
    r"""True when this Apple ID has a session file carrying a session token.

    icloudpy names the file after the apple id with every non-``\w``
    character dropped, plus ``.session`` (``ICloudPyService.session_path``),
    and resumes from its ``session_token``. A file for *some other* account,
    or one without that key, is not a credential this container can use --
    and in a password-free setup it is the only credential there is.
    """
    sanitised = "".join(c for c in username if re.match(r"\w", c))
    try:
        with open(
            os.path.join(DEFAULT_COOKIE_DIRECTORY, f"{sanitised}.session"),
            encoding="utf-8",
        ) as handle:
            return bool(json.load(handle).get("session_token"))
    except (OSError, ValueError):
        return False


def _detect_auth_state(username: str | None) -> str:
    """Best-effort check of whether the sync loop can actually authenticate.

    Returns one of:
      - ``not_configured`` — no ``app.credentials.username`` in config.
      - ``setup_needed`` — username set, but neither a cached keyring
        password nor a saved session. The container's first 2FA flow
        hasn't been completed.
      - ``ready`` — username set, plus either a keyring entry or a saved
        session. Sync loop can resume the session on the next retry.
      - ``reauth_needed`` — a credential is present but the sync loop has
        reported that it cannot authenticate with it.

    Distinct from a *live* iCloud session check (which would require
    hitting Apple). This is the cheap on-disk signal behind the pill the
    dashboard shows before the sync loop has reported anything.
    """
    if not username:
        return "not_configured"
    try:
        from icloudpy import utils as icloudpy_utils

        if icloudpy_utils.password_exists_in_keyring(username):
            # Ask the sync loop before claiming health: every on-disk
            # signal still looks correct while an account is stuck on a
            # second factor, so "keyring populated" alone would render a
            # green dashboard over a sync that has not run for weeks.
            if web_signals.get_auth_blocked().get("blocked"):
                return "reauth_needed"
            return "ready"
        # An empty keyring is a supported configuration, not an unfinished
        # setup: the sync loop runs off the saved session alone when no
        # password is stored. Judge such a container on its session, or the
        # dashboard would tell a deliberately password-free operator to go
        # and finish a setup that is already finished.
        if _saved_session_exists(username):
            if web_signals.get_auth_blocked().get("blocked"):
                return "reauth_needed"
            return "ready"
    except Exception as e:
        LOGGER.debug(f"Web UI auth-state check raised: {e!s}")
    return "setup_needed"


def create_app(testing: bool = False) -> Flask:
    """Construct the Flask app.

    Splitting this out keeps ``tests/`` able to build the app under
    ``TESTING=True`` without spawning a thread.
    """
    from werkzeug.middleware.proxy_fix import ProxyFix

    # No ``static_folder``: templates are single-file with inline CSS and
    # nothing ships under src/static, so wiring it would only add a 404
    # route for /static/*.
    template_dir = os.path.join(os.path.dirname(__file__), "templates")
    app = Flask(__name__, template_folder=template_dir)
    app.config["TESTING"] = testing

    # Trust X-Forwarded-* from a single reverse-proxy hop (Cloudflare Tunnel,
    # Authelia / Traefik). Lets ``url_for`` produce ``https://`` URLs and
    # prevents Flask from mis-detecting the scheme when behind a TLS-
    # terminating proxy. One hop is correct here — Cloudflare → backend.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

    # Household members sign in on pages served here, in a browser at the
    # dashboard; the pages lead back to it.
    from src import member_signin

    config = _load_current_config()
    public = (config_parser.get_web_ui_public_url(config=config) or "") if config else ""
    member_signin.configure_session(app, secure_cookie=public.startswith("https://"))
    app.register_blueprint(member_signin.blueprint)

    @app.after_request
    def _no_cache(response):
        """Defense against intermediaries (browser back/forward cache,
        Cloudflare's auto-minify, mobile carrier proxies) serving stale
        dashboard or auth payloads. The dashboard is always live data —
        a cached snapshot would hide a missing mount marker or an
        expired session."""
        response.headers["Cache-Control"] = "private, no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        # CSRF defence: set the SameSite=Strict token cookie on every
        # response so forms rendered server-side can read it (via the
        # template) and same-site fetches automatically include it.
        # ``secure=False`` because the default deployment is loopback
        # over plain HTTP; users behind a TLS proxy benefit from the
        # proxy's transport security, and SameSite=Strict is the load-
        # bearing protection here regardless of TLS.
        response.set_cookie(
            _CSRF_COOKIE_NAME,
            _CSRF_TOKEN,
            samesite="Strict",
            httponly=False,
            secure=False,
            path="/",
        )
        return response

    @app.route("/")
    def dashboard():
        """Render the HTML dashboard — Apple-leaning design."""
        config = _load_current_config()
        status_payload = _build_status(config=config)
        log_path = _logger_filename(config=config)
        log_lines = _tail_log_file(path=log_path, lines=200)
        everyone = dashboard_view.people(status_payload)
        return render_template(
            "dashboard.html",
            status=status_payload,
            people=everyone,
            headline=dashboard_view.headline(everyone),
            refreshing=dashboard_view.refreshing(status_payload, everyone),
            log_summary=dashboard_view.log_summary(log_lines),
            log_lines=log_lines,
            log_path=log_path,
            active_nav="dashboard",
            version=os.environ.get("APP_VERSION", ""),
            csrf_token=_get_csrf_token(),
        )

    @app.route("/api/health")
    def health():
        """Tiny endpoint for external monitors.

        - 200 ``{"state": "ok"}`` when the config file is readable and the
          sync loop can sign in.
        - 503 ``{"state": "config_missing"}`` when the config isn't readable.
        - 503 ``{"state": "needs_sign_in"}`` when the sync loop has stopped
          because Apple no longer accepts its sign-in. A monitor should page
          on this: nothing syncs until someone signs in again. The dashboard
          itself stays up; only this answer changes.
        """
        if not os.path.isfile(_current_config_path()):
            return jsonify({"state": "config_missing"}), 503
        if web_signals.get_auth_blocked().get("blocked"):
            return jsonify({"state": "needs_sign_in"}), 503
        return jsonify({"state": "ok"})

    @app.route("/api/status")
    def status():
        """Live status payload for the dashboard + external consumers."""
        config = _load_current_config()
        payload = _build_status(config=config)
        if not payload["config_loaded"]:
            return jsonify(payload), 503
        return jsonify(payload)

    @app.route("/api/logs")
    def logs():
        """Last 200 lines of the configured log file. Best-effort: missing
        or unreadable returns an empty list (never 500 — the dashboard
        relies on this being reachable to render the rest of the page)."""
        config = _load_current_config()
        return jsonify(
            {"lines": _tail_log_file(path=_logger_filename(config=config), lines=200)},
        )

    @app.route("/auth", methods=["GET"])
    def auth_form():
        """Auth form. Renders the password field by default; renders the
        6-digit code field instead when ``_PENDING_AUTH`` indicates that
        the password step already succeeded and 2FA is pending."""
        return _render_auth(message=None, message_kind=None)

    @app.route("/auth/password", methods=["POST"])
    def auth_password():
        """Step 1: sign in with the password, trigger 2FA push if needed.

        The password is not saved.

        On success of either path: redirects — to /auth (now showing the
        code form) if 2FA is pending, or back to / if the cached session
        was still trusted.

        Exceptions are caught and rendered as an error pill on /auth so
        the user sees what Apple said.
        """
        rejection = _require_csrf()
        if rejection is not None:
            return rejection

        password = request.form.get("password", "")
        if not password:
            return (
                _render_auth(message="Password is required.", message_kind="err"),
                400,
            )

        config = _load_current_config()
        username = None
        if config:
            try:
                username = config_parser.get_username(config=config)
            except (KeyError, AttributeError, TypeError):  # pragma: no cover
                # Defensive: get_username walks app.credentials.username;
                # partial configs (no credentials block) raise. Treat as
                # missing. Rare in practice — coverage-pragma'd because
                # mocking get_username globally breaks _render_auth.
                username = None
        if not username:
            return (
                _render_auth(
                    message="No app.credentials.username in config.yaml — set it and reload.",
                    message_kind="err",
                ),
                400,
            )

        try:
            api = _create_icloud_service(
                username=username,
                password=password,
                cookie_directory=DEFAULT_COOKIE_DIRECTORY,
                config=config,
            )
        except Exception as e:
            LOGGER.exception("Web UI auth failed during ICloudPyService instantiation")
            return (
                _render_auth(
                    message=f"Authentication failed: {e!s}",
                    message_kind="err",
                ),
                400,
            )

        stale_stored = _stale_stored_fingerprint(username, password)
        if api.requires_2fa:
            # PR 1 / fix/ios-26.4-auth dependency — best-effort. Catches all
            # exceptions so a missing-method or push-trigger failure doesn't
            # block the user from typing in a code they got via SMS.
            try:
                trigger = getattr(api, "trigger_2fa_push_notification", None)
                if callable(trigger):
                    trigger()
            except Exception as e:
                LOGGER.warning(f"Web UI 2FA push trigger failed (non-fatal): {e!s}")
            with _AUTH_LOCK:
                _expire_stale_pending_auth_unlocked()
                _PENDING_AUTH["api"] = api
                _PENDING_AUTH["username"] = username
                _PENDING_AUTH["stale_stored"] = stale_stored
                _PENDING_AUTH["stashed_at"] = time.monotonic()
            return redirect(url_for("auth_form"))

        _note_sign_in(username, stale_stored=stale_stored)
        # No 2FA needed — the sign-in refreshed the saved session, which
        # is all the sync loop needs. The password is not saved: the form
        # promises that, and ENV_ICLOUD_PASSWORD or the `icloud` command's
        # "Save password in keyring?" are the ways to opt in to storing one.
        _wake_sync_loop()
        return redirect(url_for("dashboard"))

    @app.route("/auth/code", methods=["POST"])
    def auth_code():
        """Step 2: validate the 6-digit code on the in-flight session,
        trust the browser, clear pending, redirect.

        - 400 if the code field is empty or no pending auth exists.
        - 400 + 'Code rejected' if Apple says no — pending kept so the
          user can retry without re-entering the password.
        - On success: validate_2fa_code -> trust_session (failures here
          are logged but non-fatal — the code already worked) ->
          clear pending -> redirect to /. The password is never saved.
        """
        rejection = _require_csrf()
        if rejection is not None:
            return rejection

        code = request.form.get("code", "").strip()
        if not code:
            return (
                _render_auth(message="Enter the 6-digit code.", message_kind="err"),
                400,
            )

        with _AUTH_LOCK:
            _expire_stale_pending_auth_unlocked()
            api = _PENDING_AUTH.get("api")
            username = _PENDING_AUTH.get("username")
            stale_stored = _PENDING_AUTH.get("stale_stored")
        if api is None:
            return (
                _render_auth(
                    message="No pending auth — submit your password first.",
                    message_kind="err",
                ),
                400,
            )

        # All exit paths from here clear ``_PENDING_AUTH`` -- including
        # failed validate_2fa_code, rejected codes, and trust_session
        # failures. Without the ``finally`` the previous code only cleared
        # on the success path, leaving the password sitting in process
        # memory if Apple raised. On rejection the user retries via
        # /auth/refresh-trust or by re-entering the password; we'd rather
        # they take that path than leave a stale credential in memory.
        try:
            try:
                accepted = api.validate_2fa_code(code)
            except Exception as e:
                LOGGER.exception("Web UI: validate_2fa_code raised")
                return (
                    _render_auth(
                        message=f"2FA validation error: {e!s}",
                        message_kind="err",
                    ),
                    400,
                )

            if not accepted:
                return (
                    _render_auth(
                        message="Code rejected by Apple. Try again — make sure you copy the latest code.",
                        message_kind="err",
                    ),
                    400,
                )

            # Code worked. Best-effort trust so the next session resume skips
            # 2FA; if that fails (e.g. cookie store write error) just log it
            # — the user's auth still succeeded for this session.
            try:
                api.trust_session()
            except Exception as e:
                LOGGER.warning(f"Web UI trust_session failed (non-fatal): {e!s}")

            # The trusted session is what the sync loop resumes; the password
            # is not saved (see auth_password).
            _note_sign_in(username, stale_stored=stale_stored)
            _wake_sync_loop()
            return redirect(url_for("dashboard"))
        finally:
            with _AUTH_LOCK:
                _clear_pending_auth_unlocked()

    @app.route("/auth/security-key", methods=["GET"])
    def auth_security_key():
        """Start a security-key (FIDO2/WebAuthn) re-auth ceremony.

        Apple disables every other second factor once security keys are
        enrolled, so the 6-digit paths (``/auth/code``, the Telegram
        listener) can never complete for such an account -- Apple answers
        every factor endpoint with an ``fsaChallenge`` instead of pushing
        a code.

        The assertion cannot be produced by this page: WebAuthn requires
        ``rpId`` to be a registrable suffix of the page origin, and
        Apple's ``rpId`` is ``apple.com``. Browsers additionally blocklist
        FIDO devices from WebHID/WebUSB precisely to stop a page doing raw
        CTAP against another origin. So the signing step runs natively on
        whatever machine holds the key, and only the signed assertion
        comes back here.

        This handler authenticates with the keyring password, reads
        Apple's challenge, stashes the live session under ``_PENDING_AUTH``
        (same slot ``/auth/code`` uses) and renders the blob the operator
        feeds to the signer.
        """
        # A plain page load must never contact Apple. Each sign-in attempt
        # counts against a rate limit that answers 409 on /signin/init once
        # tripped, and a reload -- or a browser prefetch -- would otherwise
        # spend one. The challenge is only fetched when the operator asks
        # for it, and a pending one is re-rendered rather than replaced so
        # a command already copied stays valid.
        with _AUTH_LOCK:
            _expire_stale_pending_auth_unlocked()
            pending_challenge = _PENDING_AUTH.get("fsa_challenge")
        if pending_challenge:
            LOGGER.info("Web UI security-key: re-rendering the pending challenge.")
            return _render_auth(security_key_blob=_pack_challenge(pending_challenge))
        return redirect(url_for("auth_form"))

    @app.route("/auth/security-key/start", methods=["POST"])
    def auth_security_key_start():
        """Ask Apple for a challenge. This is the only path that signs in."""
        rejection = _require_csrf()
        if rejection is not None:
            return rejection

        # Pressing the button twice must not spend a second sign-in.
        with _AUTH_LOCK:
            _expire_stale_pending_auth_unlocked()
            pending_challenge = _PENDING_AUTH.get("fsa_challenge")
        if pending_challenge:
            LOGGER.info("Web UI security-key: reusing the pending challenge.")
            return _render_auth(security_key_blob=_pack_challenge(pending_challenge))


        config = _load_current_config()
        username = None
        if config:
            try:
                username = config_parser.get_username(config=config)
            except (KeyError, AttributeError, TypeError):
                username = None
        if not username:
            return (
                _render_auth(
                    message="No app.credentials.username in config.yaml — set it first.",
                    message_kind="err",
                ),
                400,
            )

        # The password typed on this page, used for this sign-in only. A
        # stored one is the fallback for containers that opted in to
        # storing it (ENV_ICLOUD_PASSWORD or the `icloud` command).
        typed = request.form.get("password") or None
        password = typed
        if password is None:
            try:
                password = _stored_password(username)
            except Exception as e:
                LOGGER.exception("Web UI security-key: keyring lookup raised")
                return (
                    _render_auth(message=f"Keyring lookup failed: {e!s}", message_kind="err"),
                    500,
                )
        if not password:
            return (
                _render_auth(
                    message="Enter your Apple ID password to start the security-key sign-in.",
                    message_kind="warn",
                ),
                400,
            )

        try:
            ceremony_dir = _ceremony_cookie_dir()
            api = _create_icloud_service(
                username=username,
                password=password,
                cookie_directory=ceremony_dir,
                config=config,
            )
        except Exception as e:
            _discard_ceremony_dir(locals().get("ceremony_dir"))
            LOGGER.exception("Web UI security-key: ICloudPyService raised")
            if _is_signin_throttled(e):
                return (
                    _render_auth(
                        message=(
                            "Apple is rate-limiting sign-ins for this account "
                            "and will not issue a challenge yet. Nothing is "
                            "wrong with your key — wait a while before trying "
                            "again, as each attempt extends the limit."
                        ),
                        message_kind="warn",
                    ),
                    429,
                )
            return (
                _render_auth(
                    message=f"Sign-in failed: {e!s}",
                    message_kind="err",
                ),
                400,
            )

        stale_stored = _stale_stored_fingerprint(username, typed)
        if not api.requires_2fa:
            _note_sign_in(username, stale_stored=stale_stored)
            _wake_sync_loop()
            return redirect(url_for("dashboard"))

        fsa = api.security_key_challenge
        if not fsa:
            return (
                _render_auth(
                    message=(
                        "Apple did not offer a security-key challenge. This "
                        "account may still use 6-digit codes — use the form below."
                    ),
                    message_kind="warn",
                ),
                400,
            )

        with _AUTH_LOCK:
            _expire_stale_pending_auth_unlocked()
            _PENDING_AUTH["api"] = api
            _PENDING_AUTH["username"] = username
            _PENDING_AUTH["stale_stored"] = stale_stored
            _PENDING_AUTH["stashed_at"] = time.monotonic()
            # Keep Apple's challenge string verbatim. It is echoed back in
            # the assertion and Apple compares it byte-for-byte, so a
            # re-encode differing only in base64 padding is rejected with a
            # 409 -- the signer's encoding must never be trusted here.
            stashed = dict(fsa)
            _PENDING_AUTH["fsa_challenge"] = stashed
            _PENDING_AUTH["cookie_dir"] = ceremony_dir

        _record_auth_method(username, "security_key")
        # Render exactly what was stashed. Handing over a different
        # challenge than the one being waited on costs a physical touch to
        # discover, so the two are deliberately the same object.
        return _render_auth(security_key_blob=_pack_challenge(stashed))

    @app.route("/auth/security-key", methods=["POST"])
    def auth_security_key_submit():
        """Finish the ceremony: submit the signed assertion to Apple.

        The assertion is bound to the ``scnt``/``X-Apple-ID-Session-Id``
        of the session stashed by the GET handler, so it must be
        submitted with that same session -- which is why the signer
        never needs the password and never talks to Apple itself.
        """
        rejection = _require_csrf()
        if rejection is not None:
            return rejection

        raw = request.form.get("assertion", "").strip()
        if not raw:
            return (
                _render_auth(message="Paste the signer output.", message_kind="err"),
                400,
            )
        try:
            decoded = json.loads(base64.b64decode(raw))
        except Exception:
            return (
                _render_auth(
                    message="That does not look like signer output — copy the whole line.",
                    message_kind="err",
                ),
                400,
            )

        # The signer emits one assertion per candidate origin, because the
        # origin is fixed inside clientData at signing time and Apple rejects
        # a wrong one with the same opaque 409 it uses for everything else.
        signatures = decoded if isinstance(decoded, list) else [decoded]
        # Valid base64 JSON that is not signer output (``[]``, ``["x"]``)
        # must get the same answer as garbage, not a traceback.
        if not signatures or not all(isinstance(sig, dict) for sig in signatures):
            return (
                _render_auth(
                    message="That does not look like signer output — copy the whole line.",
                    message_kind="err",
                ),
                400,
            )

        with _AUTH_LOCK:
            _expire_stale_pending_auth_unlocked()
            api = _PENDING_AUTH.get("api")
            username = _PENDING_AUTH.get("username")
            pending_fsa = _PENDING_AUTH.get("fsa_challenge") or {}
            ceremony_dir = _PENDING_AUTH.get("cookie_dir")
            stale_stored = _PENDING_AUTH.get("stale_stored")
            issued_challenge = pending_fsa.get("challenge")
        if api is None:
            return (
                _render_auth(
                    message=("Challenge expired — start a new security-key re-auth and sign the fresh challenge."),
                    message_kind="err",
                ),
                400,
            )

        # Apple compares the echoed challenge byte-for-byte, and the signer
        # round-trips it through raw bytes, so it can come back re-encoded
        # (base64 padding Apple did not send). Compare on the decoded value
        # and submit the stashed original.
        #
        # A genuine mismatch means the signed challenge is not the one this
        # session is waiting on -- almost always a stale page, since every
        # page load starts a fresh Apple session with a fresh challenge.
        # Overwriting it here would hide that and produce an assertion whose
        # clientData disagrees with its challenge field, which Apple rejects
        # with an opaque 409. Say so instead.
        if issued_challenge:
            signed = str(signatures[0].get("challenge") or "")
            if _same_challenge(signed, issued_challenge):
                for signature in signatures:
                    signature["challenge"] = issued_challenge
            else:
                LOGGER.warning(
                    "Web UI security-key: signed challenge does not match the "
                    "pending one -- stale page.",
                )
                with _AUTH_LOCK:
                    _clear_pending_auth_unlocked()
                return (
                    _render_auth(
                        message=(
                            "That signature is for an older challenge. Each time "
                            "this page loads it starts a new one — reload, copy "
                            "the command again, and re-sign."
                        ),
                        message_kind="err",
                    ),
                    400,
                )

        try:
            if not api.confirm_security_key(assertion=signatures[0]):
                LOGGER.warning("Web UI security-key: Apple refused the assertion.")
                return (
                    _render_auth(
                        message=(
                            "Apple refused that signature. Reload to start a "
                            "fresh challenge and sign again."
                        ),
                        message_kind="err",
                    ),
                    400,
                )

            if ceremony_dir:
                _publish_ceremony_session(ceremony_dir)
            # Apple accepting the assertion is not proof the sync loop can
            # sign in, and claiming success without checking is how a broken
            # session got reported as working before.
            if not _session_authenticates(username):
                LOGGER.warning(
                    "Web UI security-key: assertion accepted but sign-in still "
                    "wants a factor.",
                )
                return (
                    _render_auth(
                        message=(
                            "Apple accepted your key, but sign-in still asks for "
                            "a second factor. Start over and sign a fresh "
                            "challenge."
                        ),
                        message_kind="err",
                    ),
                    400,
                )
            LOGGER.info("Web UI: security-key re-auth succeeded; session trusted.")
            _note_sign_in(username, stale_stored=stale_stored)
            _wake_sync_loop()
            # The signer clears the clipboard itself once the signature is
            # read, so there is nothing left for the dashboard to do here.
            return redirect(url_for("dashboard"))
        except Exception as e:
            LOGGER.exception("Web UI security-key: assertion submit raised")
            return (
                _render_auth(message=f"Assertion submit failed: {e!s}", message_kind="err"),
                400,
            )
        finally:
            _discard_ceremony_dir(ceremony_dir)
            with _AUTH_LOCK:
                _clear_pending_auth_unlocked()

    @app.route("/auth/reset", methods=["POST"])
    def auth_reset():
        """Escape hatch — clear any in-flight pending-auth state.

        Useful when the user closed the tab mid-2FA and wants to start
        over without waiting for the in-memory state to expire.
        """
        rejection = _require_csrf()
        if rejection is not None:
            return rejection

        with _AUTH_LOCK:
            _clear_pending_auth_unlocked()
        return redirect(url_for("auth_form"))

    @app.route("/auth/forget-password", methods=["POST"])
    def auth_forget_password():
        """Delete the stored password, once the session is shown to work without it.

        People who signed in before the sign-in page stopped saving the
        password may not want it on disk. Deleting it while the saved
        session needs it would stop sync, so the session is tried alone
        first, exactly as the password-free sync loop will use it.
        """
        rejection = _require_csrf()
        if rejection is not None:
            return rejection

        config = _load_current_config()
        username = None
        if config:
            try:
                username = config_parser.get_username(config=config)
            except (
                KeyError,
                AttributeError,
                TypeError,
            ):  # pragma: no cover — defensive for hand-malformed configs
                username = None
        if not username:
            return (
                _render_auth(
                    message="No app.credentials.username in config.yaml — set it first.",
                    message_kind="err",
                ),
                400,
            )
        if os.environ.get(ENV_ICLOUD_PASSWORD_KEY):
            # The sync loop writes it back every cycle while this is set.
            return (
                _render_auth(
                    message="This password comes from ENV_ICLOUD_PASSWORD; remove it there.",
                    message_kind="err",
                ),
                400,
            )
        if not _session_authenticates(username, session_only=True):
            return (
                _render_auth(
                    message="Sync still needs the stored password. Sign in again, then remove it.",
                    message_kind="err",
                ),
                400,
            )

        from icloudpy import utils as icloudpy_utils

        try:
            if _stored_password(username) is not None:  # a resubmit finds it gone
                icloudpy_utils.delete_password_in_keyring(username)
        except Exception as e:
            LOGGER.exception("Web UI: keyring delete raised")
            return (
                _render_auth(
                    message=f"Could not remove the stored password: {e!s}",
                    message_kind="err",
                ),
                500,
            )
        _note_sign_in(username, stale_stored=None)
        LOGGER.info("Web UI: stored password removed; syncing from the saved session")
        return _render_auth(
            message="Stored password removed.",
            message_kind="ok",
        )

    @app.route("/auth/refresh-trust", methods=["POST"])
    def auth_refresh_trust():
        """One-tap re-auth that reuses whatever credential the container has.

        When Apple's trusted-session lifetime is winding down (or has
        already expired since the last sync attempt), this lets the user
        kick off a fresh 2FA push without having to retype their
        password. Useful for "reset the clock" workflows where the
        password didn't change — only the trust window did.

        Flow:
          1. Look up keyring password by username from config.
          2. If absent → carry on without one. ``trust_session`` and the 2FA
             push both work from the saved session, so a password-free
             container can still use this button; only a session Apple has
             already stopped accepting needs a human with a password, and
             that case is reported as such.
          3. Spin up a transient client, fire the 2FA push if needed, stash
             the live session under the same _PENDING_AUTH dict /auth/code
             already consumes.
          4. Redirect to /auth — UI is now in "enter 6-digit code" mode.
        """
        rejection = _require_csrf()
        if rejection is not None:
            return rejection

        config = _load_current_config()
        username = None
        if config:
            try:
                username = config_parser.get_username(config=config)
            except (
                KeyError,
                AttributeError,
                TypeError,
            ):  # pragma: no cover — defensive for hand-malformed configs
                username = None
        if not username:
            return (
                _render_auth(
                    message="No app.credentials.username in config.yaml — set it first.",
                    message_kind="err",
                ),
                400,
            )

        from icloudpy import exceptions as icloudpy_exceptions

        try:
            from icloudpy import utils as icloudpy_utils

            password = icloudpy_utils.get_password_from_keyring(username)
        except icloudpy_exceptions.ICloudPyNoStoredPasswordAvailableException:
            # Password-free container. Not an error, and not a reason to
            # refuse: the saved session is credential enough for both
            # trust_session and the 2FA push.
            password = None
        except Exception as e:
            LOGGER.exception("Web UI: keyring lookup raised")
            return (
                _render_auth(
                    message=f"Keyring lookup failed: {e!s}",
                    message_kind="err",
                ),
                500,
            )

        try:
            if password is None:
                # Session-only: the client refuses to sign in with
                # credentials, so a dead session surfaces as the
                # no-password exception below rather than a sign-in attempt.
                from src import sync

                api = sync.get_api_instance(
                    username=username,
                    password=None,
                    server_region=config_parser.get_region(config=config) if config else "global",
                )
            else:
                api = _create_icloud_service(
                    username=username,
                    password=password,
                    cookie_directory=DEFAULT_COOKIE_DIRECTORY,
                    config=config,
                )
        except icloudpy_exceptions.ICloudPyNoStoredPasswordAvailableException:
            LOGGER.info("Web UI refresh-trust: no password and the saved session is not usable")
            return (
                _render_auth(
                    message=(
                        "The saved session is no longer valid and no password is stored. "
                        "Enter your Apple ID password below, or run the documented "
                        "`icloud --username=… --session-directory=…` command to sign in "
                        "without storing one."
                    ),
                    message_kind="err",
                ),
                400,
            )
        except Exception as e:
            LOGGER.exception("Web UI refresh-trust: ICloudPyService raised")
            return (
                _render_auth(
                    message=(
                        f"Refresh trust failed: {e!s}. The stored password may be out of date — sign in below."
                    ),
                    message_kind="err",
                ),
                400,
            )

        if not api.requires_2fa:
            # Trust window was still alive — nothing to do, sync loop is
            # already authenticated. Bounce back to the dashboard with
            # the success state.
            _wake_sync_loop()
            return redirect(url_for("dashboard"))

        try:
            trigger = getattr(api, "trigger_2fa_push_notification", None)
            if callable(trigger):
                trigger()
        except Exception as e:
            LOGGER.warning(f"Web UI refresh-trust 2FA push failed: {e!s}")

        with _AUTH_LOCK:
            _expire_stale_pending_auth_unlocked()
            _PENDING_AUTH["api"] = api
            _PENDING_AUTH["username"] = username
            # Signed in with the stored password (or none): nothing stale,
            # whatever an abandoned earlier sign-in left here.
            _PENDING_AUTH["stale_stored"] = None
            _PENDING_AUTH["stashed_at"] = time.monotonic()
        return redirect(url_for("auth_form"))

    @app.route("/api/sync", methods=["POST"])
    def api_sync():
        """Queue an immediate sync run for one or both services.

        ``service=drive`` / ``service=photos`` / ``service=all``. The
        web thread can't run sync.sync() directly — it would race with
        the existing loop. Instead this touches a sentinel file in
        ICLOUD_DOCKER_CONFIG_DIR; ``src.sync`` checks for it at the top
        of each loop iteration and resets the countdown when present.

        Idempotent: tapping repeatedly while a request is still queued
        is a no-op (the sentinel just gets re-touched).
        """
        rejection = _require_csrf()
        if rejection is not None:
            return rejection

        service = (request.form.get("service") or request.args.get("service") or "").strip().lower()
        if service == "all":
            wanted = ("drive", "photos")
        elif service in ("drive", "photos"):
            wanted = (service,)
        else:
            return (
                jsonify({"error": "service must be one of: drive, photos, all"}),
                400,
            )

        # Honour the user's config — only queue services that are
        # actually configured. Avoids touching a photos sentinel on a
        # drive-only install.
        config = _load_current_config()
        configured = {svc for svc in ("drive", "photos") if config and svc in config}
        if not configured:
            return jsonify({"error": "no services configured"}), 400

        queued = [svc for svc in wanted if svc in configured and web_signals.request_force_sync(svc)]

        # Browser form submit gets a redirect; API consumers (curl,
        # monitors) get JSON. Distinguished by Accept header.
        if request.headers.get("Accept", "").startswith("application/json"):
            return jsonify({"queued": queued})
        return redirect(url_for("dashboard"))

    @app.route("/household/<account_id>", methods=["GET"])
    def household_member(account_id):
        """One household member: their backup and their sign-in."""
        config = _load_current_config()
        account = accounts.get_account(config, account_id)
        if account is None:
            return redirect(url_for("dashboard"))
        # First: on a fresh install this settles the move, and the paths below depend on it.
        move = _move_view(config)
        return render_template(
            "household.html",
            account=account,
            session_saved=accounts.session_saved(account.id),
            # Straight after a sign-in, offer the next person who still needs one.
            next_up=next(
                (a for a in accounts.get_accounts(config) if a.id != account.id and not accounts.session_saved(a.id)),
                None,
            )
            if request.args.get("signed_in")
            else None,
            backup=_member_backup(account.id, config),
            move=move,
            shared_folder=accounts.shared_library_folder(accounts.primary_config(config)),
            active_nav="dashboard",
            version=os.environ.get("APP_VERSION", ""),
            csrf_token=_get_csrf_token(),
        )

    @app.route("/household/move", methods=["GET"])
    def household_move_page():
        """Review the one-time move of the main account's files into its folder."""
        config = _load_current_config()
        move = _move_view(config) if config else None
        if move is None:
            return redirect(url_for("auth_form"))
        return render_template(
            "household_move.html",
            move=move,
            plan=household_move.plan(config),
            destination=config_parser.get_photos_destination_path(config=config)
            if "photos" in config
            else config_parser.get_drive_destination_path(config=config),
            active_nav="auth",
            version=os.environ.get("APP_VERSION", ""),
            csrf_token=_get_csrf_token(),
        )

    @app.route("/household/move", methods=["POST"])
    def household_move_start():
        """Ask the main sync to move the files at the start of its next cycle."""
        rejection = _require_csrf()
        if rejection is not None:
            return rejection
        config = _load_current_config()
        move = _move_view(config) if config else None
        if move is not None and move["state"] in ("needed", "error"):
            household_move.request()
            # Wake the main loop out of its wait; the move runs before anything syncs.
            for service in ("photos", "drive"):
                if service in config:
                    web_signals.request_force_sync(service)
            LOGGER.info("Web UI: asked to move the main account's files into its folder")
        return redirect(url_for("household_move_page"))

    @app.route("/household/<account_id>/forget", methods=["POST"])
    def household_forget(account_id):
        """Drop a member's saved sign-in and pinned Apple ID; they sign in again."""
        rejection = _require_csrf()
        if rejection is not None:
            return rejection
        if accounts.get_account(_load_current_config(), account_id) is None:
            return redirect(url_for("dashboard"))
        accounts.forget(account_id)
        LOGGER.info(f"Web UI: forgot the sign-in for account {account_id}")
        return redirect(url_for("household_member", account_id=account_id))

    @app.route("/household/<account_id>/sign-in", methods=["POST"])
    def household_sign_in(account_id):
        """Sign a member in on this device: the admin's own second Apple ID,
        or someone sitting at the admin's computer."""
        rejection = _require_csrf()
        if rejection is not None:
            return rejection
        if accounts.get_account(_load_current_config(), account_id) is None:
            return redirect(url_for("dashboard"))
        from src import member_signin

        member_signin.start_session(account_id, back_to=url_for("household_member", account_id=account_id))
        LOGGER.info(f"Web UI: signing in account {account_id} on this device")
        return redirect(url_for("signin.page"))

    def _member_action(account_id, **fields):
        """Record a dashboard decision on a member's backup and run it now."""
        rejection = _require_csrf()
        if rejection is not None:
            return rejection
        if accounts.get_account(_load_current_config(), account_id) is None:
            return redirect(url_for("dashboard"))
        from src import member_sync

        if fields:
            with web_signals.as_account(account_id):
                web_signals.record_member(**fields)
        member_sync.wake()
        return redirect(url_for("household_member", account_id=account_id))

    @app.route("/household/<account_id>/drive", methods=["POST"])
    def household_drive(account_id):
        """Turn a member's Drive backup on or off from their household page."""
        rejection = _require_csrf()
        if rejection is not None:
            return rejection
        if accounts.get_account(_load_current_config(), account_id) is None:
            return redirect(url_for("dashboard"))
        try:
            settings_view.set_member_drive(_current_config_path(), account_id, request.form.get("enabled") == "1")
        except settings_view.SettingError as e:  # pragma: no cover - the entry was just found
            LOGGER.warning(f"Web UI: could not switch Drive for {account_id}: {e!s}")
        from src import member_sync

        member_sync.wake()
        return redirect(url_for("household_member", account_id=account_id))

    @app.route("/household/<account_id>/start", methods=["POST"])
    def household_start(account_id):
        """The report looked right: start the member's real backup."""
        LOGGER.info(f"Web UI: started the backup for account {account_id}")
        return _member_action(account_id, approved=True, approved_at=time.time())

    @app.route("/household/<account_id>/recheck", methods=["POST"])
    def household_recheck(account_id):
        """Build the member's report again on the next pass."""
        return _member_action(account_id, report=None)

    @app.route("/household/<account_id>/sync", methods=["POST"])
    def household_sync(account_id):
        """Run the member passes now instead of at the next interval."""
        return _member_action(account_id)

    @app.route("/household/add", methods=["POST"])
    def household_add():
        """Add a member by name; they sign in from their page."""
        rejection = _require_csrf()
        if rejection is not None:
            return rejection
        account_id = (request.form.get("id") or "").strip().lower()
        try:
            settings_view.add_account(_current_config_path(), account_id)
        except settings_view.SettingError as e:
            return redirect(url_for("auth_form", household_error=str(e)))
        LOGGER.info(f"Web UI: added household account {account_id}")
        # The first person added means the main account's files have to move
        # into a folder of their own first; show what that does.
        move = _move_view(_load_current_config() or {})
        if move and move["state"] == "needed":
            return redirect(url_for("household_move_page"))
        return redirect(url_for("household_member", account_id=account_id))

    @app.route("/settings", methods=["GET"])
    def settings_page():
        """What this container is configured to do, and where each value
        came from. Read-only except for the few keys ``settings_view``
        marks editable."""
        return _render_settings()

    @app.route("/settings", methods=["POST"])
    def settings_update():
        """Change one editable key in config.yaml."""
        rejection = _require_csrf()
        if rejection is not None:
            return rejection
        key = (request.form.get("key") or "").strip()
        setting = settings_view.SETTINGS_BY_KEY.get(key)
        submitted = request.form.get("value", "")
        if setting is not None and setting.kind == "bool" and "value" not in request.form:
            # An unchecked checkbox submits nothing.
            submitted = "off"
        try:
            value = settings_view.write_setting(_current_config_path(), key, submitted)
        except settings_view.SettingError as e:
            return _render_settings(error=str(e)), 400
        except Exception as e:  # noqa: BLE001 - report, keep the page up
            LOGGER.warning(f"Web UI: could not save {key}: {e!s}")
            return _render_settings(error=f"Could not save {key}: {e!s}"), 500
        LOGGER.info(f"Web UI: set {key} to {value}")
        return redirect(url_for("settings_page", saved=key))

    return app


def _render_settings(error: str | None = None):
    """Render the Settings page from a fresh read of config.yaml."""
    config = _load_current_config()
    # Photos first: it's what most people come here to change.
    groups: dict[str, list[dict[str, Any]]] = {name: [] for name in ("Photos", "iCloud Drive", "Notifications")}
    for row in settings_view.build_rows(config):
        groups.setdefault(row["group"], []).append(row)
    saved = request.args.get("saved")
    saved_setting = settings_view.SETTINGS_BY_KEY.get(saved or "")
    # A change made under Advanced lands back there, open.
    advanced_open = bool(error) or bool(saved_setting and saved_setting.key not in settings_view.COMMON)
    return render_template(
        "settings.html",
        config_path=_current_config_path(),
        config_loaded=config is not None,
        groups=groups,
        environment=settings_view.build_environment(),
        error=error,
        saved_label=f"{saved_setting.group} · {saved_setting.label}" if saved_setting else None,
        advanced_open=advanced_open,
        active_nav="settings",
        version=os.environ.get("APP_VERSION", ""),
        csrf_token=_get_csrf_token(),
    )


_SIGNER_PATH = os.path.join(os.path.dirname(__file__), "icloud_sign.py")


def _lookup_auth_method(status_payload: dict[str, Any]) -> str | None:
    """Recorded second factor for the configured account, if we've seen one.

    Drives which route the auth page leads with: an account Apple has
    answered with an ``fsaChallenge`` can never complete the 6-digit
    form, so offering it first just wastes the operator's time.
    """
    username = status_payload.get("username") if status_payload else None
    if not username:
        return None
    try:
        from src import web_signals

        return web_signals.get_auth_method(username)
    except Exception:  # pragma: no cover - never break rendering over state
        return None


def _record_auth_method(username: str, method: str) -> None:
    """Persist the account's second factor; never fatal to the auth flow."""
    try:
        from src import web_signals

        web_signals.record_auth_method(username=username, method=method)
    except Exception as e:  # pragma: no cover - bookkeeping must not break auth
        LOGGER.warning(f"Web UI: recording auth method failed: {e!s}")


def _pack_challenge(fsa: dict[str, Any]) -> str:
    """Pack the challenge + credential handles into one short token.

    Length matters: the operator copies this inside a single shell
    command. Packing raw bytes (2-byte length prefix each) rather than
    base64-of-JSON roughly halves it, and ``rpId`` is dropped entirely
    because Apple's is always ``apple.com``.
    """

    def decode(value: str) -> bytes:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

    parts = [decode(fsa["challenge"])]
    parts.extend(decode(handle) for handle in fsa["keyHandles"])
    packed = b"".join(struct.pack("!H", len(part)) + part for part in parts)
    return base64.urlsafe_b64encode(packed).decode("ascii").rstrip("=")


def _build_signer_command(blob: str) -> str:
    """The self-contained form: the signer source travels inside the command.

    Piped to ``uv run`` on stdin, so nothing is left on the operator's disk
    and the machine holding the key needs no network route back to this
    container. Always offered, because the short form below cannot reach a
    dashboard that sits behind proxy authentication.
    """
    try:
        with open(_SIGNER_PATH, encoding="utf-8") as handle:
            source = handle.read()
    except OSError:
        return "src/icloud_sign.py is missing from this image."
    return f"uv run --quiet - {blob} <<'ICLOUDSIGN'\n{source}ICLOUDSIGN"


_SIGNER_REPO_RAW = "https://raw.githubusercontent.com/mandarons/icloud-docker"


def _signer_source_ref() -> str | None:
    """The release tag this image was built from, e.g. ``v1.29.0``.

    Release images are built from ``v*`` tags and carry the version in
    ``APP_VERSION``. Development and PR builds (``dev``, ``pr-123``) have no
    tag to point at, so they get None.
    """
    version = os.environ.get("APP_VERSION", "").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        return None
    return f"v{version}"


def _build_short_signer_command(blob: str) -> str | None:
    """``uv run <signer at this release's tag> <blob>`` -- one line.

    Fetched from the public repo at the tag this image was built from:
    reachable from any machine (a dashboard behind an auth proxy, as one
    accepting an Apple ID password should be, cannot be fetched by uv), and
    readable before running. The signer declares its fido2 dependency inline
    (PEP 723), so no ``--with`` is needed.

    None for a build that is not a release; the self-contained form is then
    the only one offered.
    """
    ref = _signer_source_ref()
    if ref is None:
        return None
    return f"uv run --quiet {_SIGNER_REPO_RAW}/{ref}/src/icloud_sign.py {blob}"


def _stored_password(username: str) -> str | None:
    """The password stored in the keyring, or None if there isn't one.

    icloudpy raises rather than returning None for a missing entry, and a
    password-free container is a supported setup, not an error.
    """
    from icloudpy import exceptions as icloudpy_exceptions
    from icloudpy import utils as icloudpy_utils

    try:
        return icloudpy_utils.get_password_from_keyring(username) or None
    except icloudpy_exceptions.ICloudPyNoStoredPasswordAvailableException:
        return None


def _create_icloud_service(
    username: str,
    password: str,
    cookie_directory: str,
    config: dict[str, Any] | None,
) -> Any:
    """Instantiate ``icloudpy.ICloudPyService`` with region-specific endpoints.

    Mirrors ``sync.get_api_instance`` so China-region accounts hit
    ``icloud.com.cn`` instead of ``icloud.com`` (which fails with
    ``KeyError: 'webservices'``). Kept separate from ``get_api_instance``
    because interactive Web UI auth intentionally leaves request timeouts
    unbounded and does not need ``photos_require_finished_index``.
    """
    # Late import so /api/health still works if icloudpy is mid-upgrade.
    import icloudpy

    region = config_parser.get_region(config=config) if config else "global"
    if region == "china":
        return icloudpy.ICloudPyService(
            apple_id=username,
            password=password,
            cookie_directory=cookie_directory,
            home_endpoint=CHINA_HOME_ENDPOINT,
            setup_endpoint=CHINA_SETUP_ENDPOINT,
        )
    return icloudpy.ICloudPyService(
        apple_id=username,
        password=password,
        cookie_directory=cookie_directory,
    )


def _session_authenticates(username: str, *, session_only: bool = False) -> bool:
    """Confirm the sync loop can now sign in.

    Apple accepting the assertion is not the same as the loop being able
    to authenticate, and reporting success on the submit alone once
    announced a session that still wanted a second factor.
    ``session_only`` ignores any stored password, to check the loop could
    sign in without one.
    """
    try:
        from src import sync

        config = _load_current_config()
        # A stored password if the operator opted in to one; otherwise the
        # session alone, exactly as the password-free sync loop signs in.
        api = sync.get_api_instance(
            username=username,
            password=None if session_only else _stored_password(username),
            cookie_directory=DEFAULT_COOKIE_DIRECTORY,
            server_region=config_parser.get_region(config=config) if config else "global",
        )
    except Exception as e:
        LOGGER.warning(f"Web UI: session failed to authenticate: {e!s}")
        return False
    LOGGER.info(f"Web UI: session check -> requires_2fa={api.requires_2fa}")
    return not api.requires_2fa


def _same_challenge(left: str, right: str) -> bool:
    """Compare two base64 challenge strings by value, not spelling.

    Apple emits the standard alphabet unpadded; a round-trip through raw
    bytes can come back padded, or urlsafe. Those are the same challenge.
    """

    def decode(value: str) -> bytes | None:
        try:
            return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        except (ValueError, TypeError):
            return None

    decoded = decode(left)
    return decoded is not None and decoded == decode(right)


def _is_signin_throttled(error: Exception) -> bool:
    """True when Apple refused to start a sign-in rather than to finish one.

    Apple answers a rate-limited account with 409 on ``/signin/init``, the
    very first SRP call, so no challenge can be issued at all. Worth
    distinguishing: it is not a bad password, a bad key, or a bad
    assertion, and retrying is what prolongs it.
    """
    text = str(error)
    return "signin/init" in text and "409" in text


def _ceremony_cookie_dir() -> str:
    """A private, empty cookie jar for one security-key ceremony.

    icloudpy loads its jar with ``ignore_expires=True``, so cookies from a
    dead session are replayed on every new sign-in -- an expired
    ``X-APPLE-WEBAUTH-TOKEN`` and friends arriving alongside a fresh SRP
    handshake. Apple's reply to that contradiction is 409 Conflict, which
    is exactly what the assertion submit kept receiving.

    The ceremony therefore runs against its own jar and publishes the
    result only once Apple has accepted it.
    """
    return tempfile.mkdtemp(prefix="icloud-securitykey-")


def _publish_ceremony_session(cookie_dir: str) -> None:
    """Move a ceremony's session files into the directory sync reads.

    Called only after Apple accepts the assertion and the session is
    trusted, so a failed attempt can never damage a working session. The
    previous files are kept alongside with a ``.bak`` suffix.
    """
    try:
        os.makedirs(DEFAULT_COOKIE_DIRECTORY, exist_ok=True)
        for name in os.listdir(cookie_dir):
            source = os.path.join(cookie_dir, name)
            target = os.path.join(DEFAULT_COOKIE_DIRECTORY, name)
            if os.path.exists(target):
                shutil.copy2(target, f"{target}.bak")
            shutil.copy2(source, target)
        LOGGER.info(f"Web UI: published ceremony session to {DEFAULT_COOKIE_DIRECTORY}.")
    except OSError:
        LOGGER.exception("Web UI: could not publish ceremony session")


def _discard_ceremony_dir(cookie_dir: str | None) -> None:
    """Remove a ceremony's private jar. Best-effort."""
    if cookie_dir:
        shutil.rmtree(cookie_dir, ignore_errors=True)


def _render_auth(
    message: str | None = None,
    message_kind: str | None = None,
    security_key_blob: str | None = None,
):
    """Render auth.html with the current pending state and an optional
    error/info pill. Factored out so the POST endpoints can reuse it.

    ``security_key_blob`` carries the base64 challenge bundle for the
    FIDO2 ceremony; when set the template shows the signer instructions
    instead of the 6-digit code form."""
    from flask import render_template as _render

    config = _load_current_config()
    status_payload = _build_status(config=config)
    with _AUTH_LOCK:
        pending = bool(_PENDING_AUTH)
    return _render(
        "auth.html",
        status=status_payload,
        pending=pending,
        message=message,
        message_kind=message_kind,
        active_nav="auth",
        version=os.environ.get("APP_VERSION", ""),
        csrf_token=_get_csrf_token(),
        security_key_blob=security_key_blob,
        household_error=request.args.get("household_error"),
        signer_command=_build_signer_command(security_key_blob) if security_key_blob else None,
        signer_source_ref=_signer_source_ref(),
        signer_command_short=(
            _build_short_signer_command(security_key_blob)
            if security_key_blob
            else None
        ),
        auth_method=_lookup_auth_method(status_payload),
        trust_until=_month_day(status_payload.get("trust_expires_at")),
    )


def _month_day(iso: str | None) -> str | None:
    """``2027-02-02T…`` -> ``Feb 2`` (with the year when it isn't this one)."""
    import datetime

    if not iso:
        return None
    try:
        when = datetime.datetime.fromisoformat(iso)
    except ValueError:
        return None
    text = f"{when:%b} {when.day}"
    return text if when.year == datetime.date.today().year else f"{text}, {when.year}"


def start_in_thread(
    host: str = "127.0.0.1",
    port: int = 8080,
) -> threading.Thread:
    """Launch the Flask app on a daemon thread.

    The main sync loop owns the process; the web thread dies when the
    parent process exits. Returns the thread, or ``None`` if the port
    could not be bound (the sync loop continues regardless).

    Uses ``werkzeug.serving.make_server`` rather than ``Flask.run()``:
    binding happens synchronously here so a port conflict is reported
    as an error instead of a false "listening" line, and it avoids the
    dev-server banner. Deliberately dependency-free (no gunicorn) --
    this is a single-user, behind-a-proxy operator console (default
    host 127.0.0.1), not a public-facing API.
    """
    app = create_app()

    # Bind in the main thread so the "listening" log is truthful: a port
    # conflict raises here and is reported as a failure, instead of the
    # old optimistic log racing a background bind error.
    try:
        server = make_server(host, port, app, threaded=True)
    except OSError as e:
        LOGGER.error(f"Web UI failed to bind {host}:{port} — {e!s}")
        return None

    def _serve_bound():
        try:
            server.serve_forever()
        except Exception as e:  # noqa: BLE001 -- daemon thread, never crash the sync loop
            LOGGER.error(f"Web UI server stopped: {e!s}")

    thread = threading.Thread(target=_serve_bound, name="icloud-web-ui", daemon=True)
    thread.start()
    LOGGER.info(f"Web UI listening on http://{host}:{port}/ (host={host}, port={port})")
    return thread
