# Glossary

Domain terminology, acronyms, and project-specific vocabulary.

| Term | Definition |
|------|-----------|
| **2FA** | Two-Factor Authentication — Apple's requirement for iCloud access. Also called 2SA (Two-Step Authentication) in iCloudPy. |
| **2SA** | Two-Step Authentication — Apple's older term for 2FA. Used interchangeably in code (`api.requires_2sa`). |
| **iCloudPy** | Python library for interacting with iCloud services. Used as the API client. |
| **Drive** | iCloud Drive — Apple's file storage service. Synced via `sync_drive.py`. |
| **Photos** | iCloud Photos — Apple's photo storage service. Synced via `sync_photos.py`. |
| **Oneshot mode** | Running a single sync cycle then exiting. Enabled by setting `sync_interval` to `-1`. |
| **Mount marker** | A sentinel file (e.g., `.mounted`) that must exist before sync proceeds. Prevents writes to unmounted directories. |
| **Security key** | A FIDO2 hardware key enrolled on the Apple ID. Once one is enrolled Apple sends no 6-digit codes and answers 2FA with an `fsaChallenge` (WebAuthn) instead. |
| **Signer** | `src/icloud_sign.py` — run by the operator on the machine holding the key; signs the relayed challenge and returns the assertion. |
| **Trust cookie** | Apple's `X-APPLE-WEBAUTH-HSA-TRUST` cookie. ~90-day window before re-auth is required. |
| **Hardlink** | filesystem link pointing to the same inode. Used for photo deduplication across albums. |
| **HardlinkRegistry** | Class in `hardlink_registry.py` that tracks hardlinks across albums to prevent duplicates. |
| **SyncState** | Class encapsulating countdown timers and sync flags. Avoids parameter passing between functions. |
| **SyncSummary** | Data class holding per-cycle statistics (files downloaded, bytes, errors, duration). |
| **DriveStats** | Statistics for a single Drive sync cycle. |
| **PhotoStats** | Statistics for a single Photos sync cycle. |
| **web_signals** | Cross-thread communication via sentinel files. Connects web UI "Sync now" button to sync loop. |
| **PUID/PGID** | Process User ID / Process Group ID — Linux user mapping for file ownership in Docker. |
| **su-exec** | Setuid execution tool — drops privileges from root to `abc` user. Alternative to S6 overlay. |
| **keyring** | Python keyring library — stores the iCloud password in `/config/python_keyring/`; on a headless host that is a plain-text file. |
| **session_data** | Directory containing iCloudPy authentication cookies. Persisted across container restarts. |
| **NFC/NFD** | Unicode normalization forms. NFC for storage, NFD for macOS/Windows file comparison. |
| **Atomic download** | Downloading to temp path, then moving to final location. Prevents partial files. |
| **folder_format** | strftime pattern for date-based photo organization (e.g., `"%Y/%m"`). |
| **folder_format_in_albums** | Scope switch for `folder_format`: when false, album folders are flat; `All Photos` and `all` keep the format. Default true. |
| **enumeration_chunk_size** | Photos buffered per streaming chunk. Bounds peak memory on large libraries. |
| **all_albums** | Config flag to preserve album structure. When true, photos organized by album. |
| **remove_obsolete** | Config flag to delete local files not present on server. |
| **obsolete_delete_limit_percent** | Ceiling on how much of a destination one cleanup run may delete (default 25, 0 disables). Above it the run reports instead of deleting. |
| **Household** | One container backing up several Apple IDs. On when `accounts:` has at least one valid entry. See `docs/systems/household.md`. |
| **Primary** | The main account, under `app.credentials`. Runs on the main sync loop and keeps its stored-password or session-only behaviour. Also has a folder of its own in household mode. |
| **Member** | An Apple ID listed under `accounts:`. Signs in from the dashboard, never has a stored password, and is backed up on the member thread. |
| **Account folder** | The one-name folder an account's files live in under `photos/` and `drive/` (`photos/alex`). Default: the account's id. |
| **Member sync** | The daemon thread (`member_sync.py`) that backs up members one after another, beside the main loop. |
| **The move** | The one-time rename of the main account's existing files into its own folder when the first member is added. Same disk, nothing downloaded or deleted. |
| **Adopt** | `photos.adopt: icloudpd`. Counts a file another tool saved, under that tool's names, as already backed up. Nothing is renamed. |
| **Backup report** | The read-only check of a member's first backup, shown before it starts. Written by `member_report.py`. |
| **Shared Library** | An iCloud Photos library shared by several people (`SharedSync-…`). In household mode exactly one account backs each one up, the main account first. |
| **adaptive scheduling** | Algorithm that alternates Drive/Photos sync based on countdown timers. |
