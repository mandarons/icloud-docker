# Source Code

This directory contains the application source code for iCloud Docker.

## Local Rules

- **NEVER use direct dict access** for config — always use `config_parser.get_*()` via `traverse_config_path()`
- **Use `LOGGER = get_logger()`** at module level — never instantiate loggers inline
- **Call `configure_icloudpy_logging()`** immediately after imports to suppress verbose iCloudPy logs
- **Normalize all file paths** with `unicodedata.normalize("NFC", path)` for macOS/Windows compatibility
- **Every function MUST have type hints and docstrings**

## Module Map

| Module | Purpose |
|--------|---------|
| `__init__.py` | Root module: config reading, logging setup, constants |
| `main.py` | Entry point: argparse CLI, spawns web UI thread |
| `sync.py` | Main sync loop orchestrator |
| `sync_drive.py` | Drive sync orchestration (8 helper modules) |
| `sync_photos.py` | Photos sync orchestration (7 helper modules) |
| `config_parser.py` | High-level config retrieval |
| `config_utils.py` | Low-level config traversal utilities |
| `config_logging.py` | Config-related logging helpers |
| `web.py` | Flask web UI |
| `icloud_sign.py` | Security-key signer the operator runs on the machine holding the key; not imported by the app |
| `web_signals.py` | Cross-thread signalling |
| `accounts.py` | Household accounts: `accounts:` entries, per-account folders, the config each account runs with |
| `member_signin.py` | Household member sign-in pages (`/sign-in`); the password is never stored |
| `member_sync.py` | Household member sync thread: one pass per member, one after another |
| `household_move.py` | One-time rename of the main account's files into its own folder |
| `member_report.py` | Read-only report of what a member's first backup would do |
| `photo_adopt.py` | Recognise photos another tool (icloudpd) already saved, by its names |
| `immich_hearts.py` | Carries iCloud hearts into Immich after the photo pass; its ledger is `/config/immich-hearts.json` |
| `notify.py` | Multi-provider notifications |
| `usage.py` | Anonymized usage tracking |
| `shared_albums/` | Shared Albums backup: `photo_index.py` (library photo index), `state.py` (albums, folders, cursor), `manifest.py` (per-album manifests), `listing.py` (list only changed albums), `plan.py` (one copy per photo), `download.py`, `looks_same.py` (visual check of unsure pairs, Pillow optional), `reconcile.py` (the only deletes: album copies replaced by library originals), `step.py` (the cycle run after the photo pass) |
| `templates/` | Flask HTML templates |

## Key Conventions

- Follow SRP — one clear purpose per function
- All file operations must be thread-safe
- Use `files_lock` when modifying shared state in parallel workers
- Download to temp paths, then move atomically to final location

## Related Docs

- `docs/systems/` — Per-component documentation (household modules: `docs/systems/household.md`)
- `docs/standards/coding.md` — Coding standards
- `docs/standards/testing.md` — Testing standards

## Keep Docs Current

When modifying this module, update the corresponding `docs/systems/<name>.md` — especially the "Key Entry Points" table if you add/remove/rename public functions. See `AGENTS.md` Documentation Maintenance section for full checklist.
