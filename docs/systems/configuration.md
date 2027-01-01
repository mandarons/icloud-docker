# Configuration

The configuration system (`src/config_parser.py`, `src/config_utils.py`, `src/config_logging.py`) provides YAML-based config with environment variable overrides.

## Responsibilities

- Parse YAML config file with `ruamel.yaml` (preserves comments)
- Provide typed accessor functions (`get_username()`, `get_drive_sync_interval()`, etc.)
- Validate config values and log warnings for invalid/missing keys
- Support environment variable overrides (`ENV_CONFIG_FILE_PATH`, `ENV_ICLOUD_PASSWORD`)
- Create and validate destination directories

## Boundaries

The config system is a pure data layer — it does NOT perform sync operations, network calls, or file downloads. It reads config and returns values.

## Key Entry Points

| Function | Purpose |
|----------|---------|
| `get_username(config)` | Validate and return iCloud username |
| `get_drive_sync_interval(config)` | Return drive interval in seconds |
| `get_photos_sync_interval(config)` | Return photos interval in seconds |
| `get_retry_login_interval(config)` | Seconds between sign-in retries, and the base for a failed service's retry: it doubles on each consecutive failure, capped at that service's `sync_interval` (default 600; negative exits on the first failure) |
| `get_drive_request_timeout(config)` / `get_photos_request_timeout(config)` | HTTP read timeout for downloads (default 30s) |
| `get_app_max_threads(config)` | Return thread count (auto or 1-16) |
| `prepare_drive_destination(config)` | Create and return drive dest path |
| `prepare_photos_destination(config)` | Create and return photos dest path |
| `get_photos_obsolete_delete_limit_percent(config)` | Max share of a destination one cleanup may delete |
| `get_recycle_bin_enabled(config)` / `get_recycle_bin_retention_days(config)` | Move cleanup removals to `<root>/Recently Deleted/` instead of deleting; days to keep (None keeps forever) |
| `immich_hearts.settings(config)` | `Settings` when `photos.immich` has `url`, `folder` and `hearts: on` or `dry_run`, else `None` (default off). Optional: `api_key_file`, `max_clears` |
| `get_trust_refresh_days(config)` | Days-left threshold for proactive trust-token refresh (default 14, 0 disables) |
| `get_drive_flatten_packages(config)` | Keep packages as single files instead of extracting (default false) |
| `get_photos_filename_format(config)` | `metadata` (legacy) or `simple` plain names (default `metadata`) |
| `get_photos_file_format(config)` / `get_photos_variant_separator(config)` | Single `${photo.*}` template for all versions + variant separator |
| `get_photos_folder_format_in_albums(config)` | Whether `folder_format` applies inside album folders (default true; `All Photos` and `all` always keep it) |
| `get_photos_shared_albums(config)` | `SharedAlbumsConfig(exclude)` when `photos.shared_albums` is `true` or `{exclude: [...]}`, else `None` (default off) |
| `get_photos_preserve_originals_as_bak(config)` | Write originals of edited photos as `*.original.bak` (default false) |
| `get_photos_fallback_to_original(config)` | Download `original` when a requested version is absent (default false); `live_video_*` never falls back |
| `get_photos_all_folder(config)` | `photos.all_folder` — folder under a library's destination that holds the dated tree (default `all`; empty puts dated folders straight under the destination) |
| `get_photos_folder_timezone(config)` | `photos.folder_timezone` — `local` (the container's `TZ`) or an IANA name for dated folders; unset keeps UTC |
| `get_photos_adopt(config)` | `photos.adopt` — `icloudpd` to recognise that tool's file names in place; unset or false is off |
| `get_photos_library_destinations(config)` | `photos.library_destinations` — library name to subfolder (in household mode, paths from the photos folder; see `accounts.library_paths()`) |
| `get_web_ui_enabled(config)` | Check if web UI is enabled |
| `get_telegram_listen_enabled(config)` | `app.telegram.listen` — complete 2FA by replying in Telegram (default off) |
| `get_telegram_auth_keyword(config)` | `app.telegram.auth_keyword` — the reply that requests a 2FA push (default `auth`, lower-cased) |
| `get_webhook_url(config, event)` | `app.webhooks.start` / `success` / `failure` — monitoring ping URL for a cycle boundary (quiet lookup; each optional) |
| `get_webhook_post_url(config)` | `app.webhooks.url` — endpoint every event is POSTed to as JSON |
| `get_webhook_events(config)` | `app.webhooks.events` — event allow-list; `None` means every event, `[]` means none |
| `get_webhook_headers(config)` | `app.webhooks.headers` — extra request headers (credentials; never logged) |

### `sync_interval` values

Both interval accessors take a positive number of seconds, or a negative
number for a one-shot service. **`0` is neither and is rejected:**
`get_drive_sync_interval()` and `get_photos_sync_interval()` log it as an
invalid value and return `DEFAULT_SYNC_INTERVAL_SEC` (1800) instead. A service
configured with 0 is due on every pass, so the scheduler would sleep 0 and sync
it back to back — the fastest way to get throttled by Apple.

## Household

These keys only matter in household mode. See [Household](household.md) for how they are used. The `accounts:` list is read by `src/accounts.py`, and `app.credentials.name` and `folder` by `accounts.primary_id()` and `accounts.primary_folder()`, not by `config_parser` getters.

| Key | Purpose |
|-----|---------|
| `app.credentials.name` | The main account's id. Default: the Apple ID's local part (before the `@`) |
| `app.credentials.folder` | The main account's folder under `photos/` and `drive/`. Default: its id |
| `accounts` | List of other Apple IDs. Household mode is on when at least one entry is valid |
| `accounts[].id` | Required. Short lowercase slug (letters, digits, `-`, `_`; 32 characters at most). Names the person's page and the default folder. `add` and `move` are reserved |
| `accounts[].username` | Optional Apple ID. Without it the first sign-in sets it |
| `accounts[].name` | Optional display name. Default: the id in title case |
| `accounts[].folder` | Optional folder under `photos/` and `drive/`. Default: the id |
| `accounts[].photos` | Optional photo settings for this person. Only the keys below are read |
| `accounts[].drive` | Optional Drive settings for this person, or `false` to turn their Drive off |
| `photos.folder_format` | As the main account's key, for this person |
| `photos.folder_timezone` | `local` or an IANA name; names day folders in that zone (default UTC) |
| `photos.all_folder` | Folder holding the dated tree. Default `all`; `""` puts dated folders straight under the person's folder |
| `photos.adopt` | `icloudpd`: count another tool's files, under its names, as already backed up. The first backup waits for a report to be reviewed |
| `photos.remove_obsolete` | Cleanup for this person. Off by default for members |
| `photos.obsolete_delete_limit_percent` | Cleanup ceiling for this person |
| `drive.enabled` | `false` turns this person's Drive off. Default: on whenever the main account syncs Drive |
| `drive.remove_obsolete` | Drive cleanup for this person. Off by default for members |

The rows from `photos.folder_format` down are keys inside `accounts[].photos` and `accounts[].drive`. A key not listed is ignored with a warning, because it is shared with the main account. Members share the main account's sync interval, so there is no per-person interval key. The member thread uses the main account's photos `sync_interval`, with a floor of 5 minutes.

`photos.folder_timezone` and `photos.all_folder` also work in the main account's own `photos:` section, and members inherit them from it unless their entry sets its own. `photos.adopt` acts only in a member's passes: the main account's own passes ignore it.

Two top-level keys change meaning in household mode:

- `photos.library_destinations` values become paths from the `photos` folder, not from the main account's folder. `{folder}` and `{id}` stand for the main account's folder and id. An empty value or `.` means the main account's folder. A value that is absolute or reaches above `photos` is refused with an error, and that library goes to `<folder>/<library>`.
- Without `library_destinations`, all of the main account's libraries go into its folder.

## Config Access Pattern

ALWAYS use this pattern — NEVER direct dict access:

```python
# CORRECT
from src import config_parser
username = config_parser.get_username(config=config)

# WRONG — causes KeyError crashes
username = config["app"]["credentials"]["username"]
```

The underlying pattern is `traverse_config_path()` → `get_config_value()`:

```python
from src.config_utils import traverse_config_path, get_config_value

config_path = ["app", "credentials", "username"]
traverse_config_path(config=config, config_path=config_path)
value = get_config_value(config=config, config_path=config_path)
```

## Invariants

- Config is reloaded on every sync iteration — values can change at runtime
- Missing sections disable features gracefully (no crash)
- `get_app_max_threads()` caps at `min(CPU_COUNT, 8)` for server protection
- Max thread limit is 16 — never exceed this
- Username is always stripped before use

## Dependencies

- **Depends on:** `config_utils`, `config_logging`, `filesystem_utils`, `src` (constants)
- **Depended on by:** `sync.py`, `sync_drive.py`, `sync_photos.py`, `web.py`, `notify.py`

## Tests

- `tests/test_config_parser.py` — comprehensive config tests
- Run: `ENV_CONFIG_FILE_PATH=./tests/data/test_config.yaml pytest tests/test_config_parser.py`

## Related Docs

- [Coding Standards](../standards/coding.md) — config access rules
- [Glossary](../glossary.md) — config terminology
