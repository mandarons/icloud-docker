"""Cross-thread signalling for the embedded web UI.

The web UI (``src.web``) runs in a daemon thread alongside the sync
loop (``src.sync``). Two things need to flow between them:

1. **Force-sync sentinels** — when the user taps "Sync now" on the
   dashboard, the web thread touches ``$CONFIG_DIR/.force-sync-<svc>``
   and the sync loop deletes the sentinel + zeroes the countdown on
   its next iteration.

2. **Last-sync state** — after each per-service sync run, the sync
   loop writes a small JSON file the dashboard reads on every
   refresh (last completion time, file counts, error count).

Files are chosen over a shared module-level singleton so the same
mechanism keeps working if a future refactor splits sync + web into
two processes. They live in ``ICLOUD_DOCKER_CONFIG_DIR`` (default
``/config``) — same place the keyring and session cookies live, so
they're persisted across container recreations.
"""

__author__ = "Mandar Patil (mandarons@pm.me)"

import contextlib
import contextvars
import functools
import json
import os
import threading
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

from src import get_logger

LOGGER = get_logger()


def _config_dir() -> str:
    """Resolve the directory force-sync sentinels + state JSON live in.

    Mirrors the ICLOUD_DOCKER_CONFIG_DIR / DEFAULT_COOKIE_DIRECTORY
    setup: same logic the keyring redirect uses, so dev hosts without
    ``/config`` still work via a tempdir. Reads
    ``DEFAULT_COOKIE_DIRECTORY`` via ``sys.modules`` so the test
    fixture's monkeypatch is honoured -- a ``from src import
    DEFAULT_COOKIE_DIRECTORY`` at module top would bind the value once
    at import time and miss the redirect.
    """
    import sys

    # DEFAULT_COOKIE_DIRECTORY is "<config_dir>/session_data"; strip the
    # trailing component to recover the config dir.
    cookie_dir = sys.modules["src"].DEFAULT_COOKIE_DIRECTORY
    return os.path.dirname(cookie_dir) or "/config"


_VALID_SERVICES = ("drive", "photos")

# The sync loop and the web UI are threads of one process, and every writer
# below reads the whole file, changes one key and writes it back. Unlocked,
# two of them interleave and one update is lost. Re-entrant so a locked
# writer may call another.
_STATE_LOCK = threading.RLock()


def _locked(func):
    """Hold the state lock across a writer's read-modify-write."""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        with _STATE_LOCK:
            return func(*args, **kwargs)

    return wrapper


def _sentinel_path(service: str) -> str:
    return os.path.join(_config_dir(), f".force-sync-{service}")


# The household member whose sync is running on this thread, or None for
# the primary account. Set by ``src.member_sync`` around a member's pass,
# and by the dashboard to read a member's card; every state read and write
# below then goes to that member's own file, so a member's pass can never
# paint the primary's card.
ACCOUNT: contextvars.ContextVar[str | None] = contextvars.ContextVar("icloud_account", default=None)


@contextlib.contextmanager
def as_account(account_id: str | None) -> Iterator[None]:
    """Route state reads and writes to one member's file for a block."""
    token = ACCOUNT.set(account_id)
    try:
        yield
    finally:
        ACCOUNT.reset(token)


def _state_path() -> str:
    account_id = ACCOUNT.get()
    if account_id:
        return os.path.join(_config_dir(), "accounts", account_id, "state.json")
    return os.path.join(_config_dir(), ".last-sync-state.json")


def _reauth_sentinel_path() -> str:
    return os.path.join(_config_dir(), ".reauth-completed")


def record_reauth_completed() -> bool:
    """Signal that a re-auth just succeeded in the web UI.

    Deliberately not the force-sync sentinel. That one is a button meaning
    "sync everything now"; borrowing it would queue a full photo
    re-enumeration -- hours on a large library -- that nobody asked for.
    This one means only "the wait you are serving is over".
    """
    path = _reauth_sentinel_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(str(time.time()))
        return True
    except OSError as e:
        LOGGER.warning(f"web_signals: failed to write {path}: {e!s}")
        return False


def consume_reauth_completed() -> bool:
    """Atomically check + clear the re-auth signal."""
    path = _reauth_sentinel_path()
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False
    except OSError as e:
        LOGGER.warning(f"web_signals: failed to clear {path}: {e!s}")
        return False


def request_force_sync(service: str) -> bool:
    """Touch the sentinel for ``service``.

    Returns True on success, False on validation/IO failure. Idempotent —
    re-tapping while a previous request is still queued is a no-op.
    """
    if service not in _VALID_SERVICES:
        return False
    path = _sentinel_path(service)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(str(time.time()))
        return True
    except OSError as e:
        LOGGER.warning(f"web_signals: failed to write {path}: {e!s}")
        return False


def pending_force_syncs() -> list[str]:
    """Return services currently queued for an immediate sync.

    Used by the dashboard to render "Queued ✓" instead of "Sync now".
    """
    return [
        service
        for service in _VALID_SERVICES
        if os.path.isfile(_sentinel_path(service))
    ]


def consume_force_sync(service: str) -> bool:
    """Atomically check + delete the sentinel. Sync loop calls this on
    each iteration; True means "user requested an immediate run."

    ``os.unlink`` raises ``FileNotFoundError`` if another caller beat us
    to it — treated as "no request" rather than an error.
    """
    if service not in _VALID_SERVICES:
        return False
    try:
        os.unlink(_sentinel_path(service))
        return True
    except FileNotFoundError:
        return False
    except OSError as e:
        LOGGER.warning(f"web_signals: failed to consume {service} sentinel: {e!s}")
        return False


@_locked
def record_sync_completion(
    service: str,
    *,
    files_downloaded: int | None = None,
    files_skipped: int | None = None,
    files_removed: int | None = None,
    errors: int | None = None,
    duration_seconds: float | None = None,
) -> None:
    """Persist per-service stats after a sync run completes.

    All counters are optional — passing ``None`` leaves the previous
    value alone. Writes atomically (temp + rename) so a partial write
    can't corrupt the file.
    """
    if service not in _VALID_SERVICES:
        return
    state = _load_state()
    entry = state.get(service, {})
    entry["completed_at"] = time.time()
    if files_downloaded is not None:
        entry["files_downloaded"] = int(files_downloaded)
    if files_skipped is not None:
        entry["files_skipped"] = int(files_skipped)
    if files_removed is not None:
        entry["files_removed"] = int(files_removed)
    if errors is not None:
        entry["errors"] = int(errors)
    if duration_seconds is not None:
        entry["duration_seconds"] = float(duration_seconds)
    state[service] = entry
    _save_state(state)


@_locked
def record_immich_hearts(**result: Any) -> None:
    """Remember the last Immich hearts step for the Photos card: its counts, or ``problem`` when it could not run.

    Stored inside the photos record.
    """
    state = _load_state()
    entry = state.get("photos", {})
    entry["immich_hearts"] = {**result, "completed_at": time.time()}
    state["photos"] = entry
    _save_state(state)


@_locked
def record_service_running(service: str, *, running: bool) -> None:
    """Mark ``service`` as syncing right now, or as no longer syncing.

    A pass can take an hour, and the per-service record is only written
    when it completes, so until then the dashboard showed nothing but
    when the previous one finished.
    """
    if service not in _VALID_SERVICES:
        return
    state = _load_state()
    entry = state.get(service, {})
    if running:
        entry["running_since"] = time.time()
    elif entry.pop("running_since", None) is None:
        return
    state[service] = entry
    _save_state(state)


@_locked
def record_shared_albums(*, albums: int, new: int, failed: int) -> None:
    """Remember the last Shared Albums step, for the dashboard's Photos card.

    Stored inside the photos record, so the dashboard reads it with the rest of
    that record and nothing extra is read when the page loads.
    """
    state = _load_state()
    entry = state.get("photos", {})
    entry["shared_albums"] = {"albums": albums, "new": new, "failed": failed, "completed_at": time.time()}
    state["photos"] = entry
    _save_state(state)


@_locked
def record_shared_albums_problem(problem: str) -> None:
    """Remember that the Shared Albums step could not run: ``unavailable`` or ``failed``.

    Replaces the last step's record, so the Photos card never shows "first run" or old
    counts for a step that is not getting anywhere.
    """
    state = _load_state()
    entry = state.get("photos", {})
    entry["shared_albums"] = {"problem": problem, "completed_at": time.time()}
    state["photos"] = entry
    _save_state(state)


def get_sync_state(service: str) -> dict[str, Any]:
    """Return the persisted last-sync state for ``service``.

    Empty dict on missing/corrupt file — the dashboard renders absence
    gracefully.
    """
    if service not in _VALID_SERVICES:
        return {}
    return _load_state().get(service, {})


def _load_state() -> dict[str, dict[str, Any]]:
    path = _state_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path) as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError) as e:
        LOGGER.warning(f"web_signals: failed to load {path}: {e!s} — treating as empty")
    return {}


def _save_state(state: dict[str, dict[str, Any]]) -> None:
    path = _state_path()
    # Named per process and thread: a shared name let one writer truncate the
    # file while another renamed it into place, publishing torn JSON that the
    # next load reads as empty.
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w") as f:
            json.dump(state, f, indent=2)
        os.rename(tmp, path)
    except OSError as e:
        LOGGER.warning(f"web_signals: failed to save {path}: {e!s}")
        try:
            os.unlink(tmp)
        except OSError:
            pass


_TRUST_STATE_KEY = "_trust"
_AUTH_BLOCKED_STATE_KEY = "_auth_blocked"
_AUTH_METHOD_STATE_KEY = "_auth_method"


@_locked
def record_trust_state(
    *,
    expires_at_iso: str | None,
    warned_for_expires_at: str | None = None,
) -> None:
    """Persist Apple trust-cookie expiry + whether we've warned for it.

    Stored under a reserved ``_trust`` key in the same JSON file as
    per-service sync state. ``warned_for_expires_at`` carries the iso
    timestamp the most recent threshold-cross warning was fired for, so
    a cookie refresh (new expires_at) automatically rearms warning
    eligibility -- compare ``warned_for_expires_at`` against the live
    ``expires_at_iso`` to decide whether to fire again.
    """
    state = _load_state()
    entry = state.get(_TRUST_STATE_KEY, {})
    entry["expires_at"] = expires_at_iso
    entry["last_updated"] = time.time()
    if warned_for_expires_at is not None:
        entry["warned_for_expires_at"] = warned_for_expires_at
    state[_TRUST_STATE_KEY] = entry
    _save_state(state)


def get_trust_state() -> dict[str, Any]:
    """Return persisted trust state. Empty dict if never recorded."""
    return _load_state().get(_TRUST_STATE_KEY, {})


@_locked
def record_auth_blocked(*, blocked: bool, reason: str | None = None) -> None:
    """Record whether the sync loop is currently unable to authenticate.

    ``_detect_auth_state`` can only see on-disk signals -- a username in
    the config and a password in the keyring -- so it reports "ready" for
    an account that is in fact stuck on a second factor. Only the sync
    loop knows it is failing, so it publishes that here and the dashboard
    stops claiming everything is healthy while nothing is syncing.
    """
    state = _load_state()
    state[_AUTH_BLOCKED_STATE_KEY] = {
        "blocked": bool(blocked),
        "reason": reason,
        "last_updated": time.time(),
    }
    _save_state(state)


def get_auth_blocked() -> dict[str, Any]:
    """Return the recorded auth-blocked state. Empty dict if never recorded."""
    entry = _load_state().get(_AUTH_BLOCKED_STATE_KEY)
    return entry if isinstance(entry, dict) else {}


@_locked
def record_auth_method(*, username: str, method: str) -> None:
    """Remember which second factor Apple demands for this Apple ID.

    Keyed by username because the factor is an account property, not a
    container property -- an operator who repoints the container at a
    different Apple ID must not inherit the previous account's mode.

    ``method`` is "security_key" once Apple has answered with an
    ``fsaChallenge`` (hardware key or passkey enrolled, which disables
    6-digit codes entirely), otherwise "code".
    """
    state = _load_state()
    entry = state.get(_AUTH_METHOD_STATE_KEY, {})
    entry[username] = {"method": method, "last_seen": time.time()}
    state[_AUTH_METHOD_STATE_KEY] = entry
    _save_state(state)


def get_auth_method(username: str) -> str | None:
    """Return the recorded second factor for ``username``, or None if unknown."""
    entry = _load_state().get(_AUTH_METHOD_STATE_KEY, {}).get(username)
    if not isinstance(entry, dict):
        return None
    method = entry.get("method")
    return method if isinstance(method, str) else None


def format_relative_time(epoch_seconds: float, *, now: float | None = None) -> str:
    """Human-friendly relative time for dashboard display.

    "Just now" / "5 min ago" / "2 h ago" / "3 d ago". Avoids
    "1 hour ago" pluralisation gymnastics by sticking to compact
    unit suffixes.
    """
    if not epoch_seconds:
        return ""
    if now is None:
        now = time.time()
    delta = max(0, now - epoch_seconds)
    if delta < 30:
        return "Just now"
    if delta < 120:
        return f"{int(delta)} sec ago"
    if delta < 3600:
        return f"{int(delta // 60)} min ago"
    if delta < 86400:
        return f"{int(delta // 3600)} h ago"
    return f"{int(delta // 86400)} d ago"


_LIBRARY_STATE_KEY = "_libraries"


@_locked
def record_library_started(library: str) -> None:
    """Mark ``library`` as syncing right now.

    A photo library can take an hour, and until it finishes there was
    nothing anywhere saying which one was being worked on -- the
    per-service record is only written once the whole pass completes, so
    a library that never got its turn was indistinguishable from one
    that had nothing to do.
    """
    state = _load_state()
    libraries = state.get(_LIBRARY_STATE_KEY, {})
    entry = libraries.get(library, {})
    entry["state"] = "syncing"
    entry["started_at"] = time.time()
    entry.pop("error", None)
    libraries[library] = entry
    state[_LIBRARY_STATE_KEY] = libraries
    _save_state(state)


@_locked
def record_library_finished(
    library: str,
    *,
    ok: bool,
    error: str | None = None,
    downloaded: int | None = None,
    skipped: int | None = None,
) -> None:
    """Record how ``library`` ended.

    ``ok=False`` keeps the previous ``completed_at`` untouched, so the
    dashboard can still show when the library last succeeded alongside
    the fact that it is failing now.
    """
    state = _load_state()
    libraries = state.get(_LIBRARY_STATE_KEY, {})
    entry = libraries.get(library, {})
    entry["state"] = "ok" if ok else "failed"
    entry["finished_at"] = time.time()
    if ok:
        entry["completed_at"] = entry["finished_at"]
        entry.pop("error", None)
    else:
        entry["error"] = error
    if downloaded is not None:
        entry["downloaded"] = downloaded
    if skipped is not None:
        entry["skipped"] = skipped
    libraries[library] = entry
    state[_LIBRARY_STATE_KEY] = libraries
    _save_state(state)


@_locked
def record_library_indexing(library: str, *, state: str | None) -> None:
    """Record whether Apple is still indexing ``library`` (None: finished).

    Such a library is synced but kept out of obsolete-file cleanup, and
    nothing else on the dashboard would say why its deletions never land.
    """
    states = _load_state()
    libraries = states.get(_LIBRARY_STATE_KEY, {})
    entry = libraries.get(library, {})
    if state is None:
        entry.pop("indexing", None)
    else:
        entry["indexing"] = state
    libraries[library] = entry
    states[_LIBRARY_STATE_KEY] = libraries
    _save_state(states)


def get_library_states() -> dict[str, Any]:
    """Return per-library sync state. Empty dict if never recorded."""
    return _load_state().get(_LIBRARY_STATE_KEY, {})


@_locked
def clear_stale_library_states() -> None:
    """Demote any library, or service, left mid-sync with no process still on it.

    The state file outlives the container, so a restart during a library
    would otherwise leave it reading "syncing" forever. Called at
    sync-loop startup, when nothing can legitimately be in flight, and
    whenever a photos pass is abandoned part-way through a library.
    """
    state = _load_state()
    libraries = state.get(_LIBRARY_STATE_KEY, {})
    changed = False
    for service in _VALID_SERVICES:
        if state.get(service, {}).pop("running_since", None) is not None:
            changed = True
    for entry in libraries.values():
        if entry.get("state") == "syncing":
            entry["state"] = "interrupted"
            changed = True
    if changed:
        state[_LIBRARY_STATE_KEY] = libraries
        _save_state(state)


_MEMBER_STATE_KEY = "_member"


@_locked
def record_member(**fields: Any) -> None:
    """Merge fields into the current member's status (sign-in, report, approval).

    A value of ``None`` removes the field. Only meaningful inside
    ``as_account``; the primary has no member status.
    """
    state = _load_state()
    member = state.get(_MEMBER_STATE_KEY)
    member = dict(member) if isinstance(member, dict) else {}
    for key, value in fields.items():
        if value is None:
            member.pop(key, None)
        else:
            member[key] = value
    state[_MEMBER_STATE_KEY] = member
    _save_state(state)


def get_member() -> dict[str, Any]:
    """The current member's status, or ``{}``."""
    member = _load_state().get(_MEMBER_STATE_KEY)
    return member if isinstance(member, dict) else {}
