# Household

Household mode (`src/accounts.py`, `src/member_signin.py`, `src/member_sync.py`, `src/household_move.py`, `src/member_report.py`, `src/photo_adopt.py`) lets one container back up several Apple IDs. The main account stays under `app.credentials`. Everyone else is listed under `accounts:`.

Household mode is on when `accounts:` has at least one valid entry. Without it, none of this code changes anything: no folders are added and no files move.

## Responsibilities

- Resolve `accounts:` into validated `Account` entries, and report entries held back by an id or folder clash
- Give every account, the main one included, a folder of its own under `photos/` and `drive/`
- Build the config each account's passes run with (`primary_config`, `member_config`)
- Sign a member in from the dashboard, in a browser, without storing their password
- Back up members' photos and Drive on one background thread
- Move the main account's existing files into its own folder, once
- Report what a member's first backup would do before it writes anything (`photos.adopt`)
- Make sure each Shared Library is backed up by exactly one account

## Boundaries

- Household mode does NOT change how a pass downloads. Members run the same `sync_photos.sync_photos()` and `sync_drive.sync_drive()` as the main account, with a different config.
- Members never have a stored password. There is no keyring entry and no password in `config.yaml`; a member's saved session is all that is kept.
- The main account's loop in `sync.py` is not shared with members. Neither side's sign-in trouble holds up the other.
- Apple IDs that sign in with a security key are not supported for members. The member sign-in pages handle 6-digit codes only.

## Accounts and folders

The main account is the *primary*. Each entry under `accounts:` is a *member*. An `Account` has an `id`, an optional `username`, an optional display `name` and a `folder`.

- An `id` is a short lowercase slug: letters, digits, `-` and `_`, at most 32 characters. `add` and `move` are refused, because the household pages use them.
- A `folder` is one name: no slashes, nothing starting with a dot, 64 characters at most. It defaults to the id.
- An entry is skipped with a warning when its id repeats, its username is the main Apple ID, or its id or folder is already someone else's (folders are compared without regard to case). `get_blocked()` returns the reason for the clash cases, and the dashboard shows it.
- The main account's id is `app.credentials.name`, else the Apple ID's local part. Its folder is `app.credentials.folder`, else its id.

Because every folder is a single name, one account's space can never sit inside another's, and an account's cleanup only looks inside its own folder.

```
photos/me   photos/alex   photos/sam
drive/me    drive/alex    drive/sam
```

### Config each account runs with

| Account | Built by | Result |
|---------|----------|--------|
| Primary | `accounts.primary_config()` | The config as written, until the move is done. Then a copy whose photos and Drive destinations end in the primary's folder. Everything else applies inside it |
| Member | `accounts.member_config()` | The shared config plus the member's Apple ID. Personal library only, no albums, cleanup off, photos into `<photos destination>/<folder>`, Drive into `<drive destination>/<folder>` |

A member's entry may override a few settings:

| Section | Keys a member entry may set |
|---------|-----------------------------|
| `photos` | `folder_format`, `folder_timezone`, `all_folder`, `adopt`, `remove_obsolete`, `obsolete_delete_limit_percent` |
| `drive` | `enabled`, `remove_obsolete` |

Any other key is ignored with a warning, because it is shared with the main account. Members do not inherit the main account's Drive `filters` or `ignore` list, since those name the main account's own folders. Members share the main account's sync interval; there is no per-member interval key. Drive is on for a member whenever the main account has a `drive:` section, unless the entry says `drive: false` (or `enabled: false`).

`photos.library_destinations` for the main account are paths from the `photos` folder, not from the primary's folder. `{folder}` and `{id}` stand for the primary's folder and id. When it is set, the primary's photos destination stays the photos root and nothing of its photos moves. A value that is empty, absolute or reaches above `photos` is refused with an error, and that library goes to `<folder>/<library>`.

The `.mounted` marker stays at the top of `photos/` and `drive/`, not inside an account's folder (`marker_dir()`).

## Threads

| Thread | Runs | Interval |
|--------|------|----------|
| Main thread (`sync.sync()`) | The main account's own loop, plus the move (`household_move.run()`) at the start of each cycle | The main account's `sync_interval` values |
| `member-sync` daemon thread (`member_sync.start_in_thread()`) | Every member, one after another | The main account's photos `sync_interval`, but never shorter than 5 minutes. One-shot or missing values fall back to an hour |

The member thread is started from `main.run()` and not in a dry run. Members run sequentially on that one thread, in config order. A member that is waiting for a sign-in, or whose pass fails, is recorded on their own card and the thread moves on to the next member. The main account's handlers can sleep for half an hour on a sign-in problem, and none of that reaches the member thread, nor the other way round.

The thread wakes early (`member_sync.wake()`) when a sign-in finishes, a backup is started or the dashboard's "Sync now" is used for a member.

Each member's state lives in its own file (`<config>/accounts/<id>/state.json`). `web_signals.as_account()` routes every state read and write to that file, so a member's pass never paints the main account's card. Log lines during a member's pass carry an `[id]` prefix.

## Member sign-in

`src/member_signin.py` serves `/sign-in` pages in the dashboard's Flask app. The operator opens a member's page (`/household/<id>`) and starts a sign-in, which opens a short browser session for that one account (`start_session()`, 30 minutes). The member then types their Apple ID password and the 6-digit code from their device.

- The password is passed to iCloudPy and dropped. It is never written to disk or the keyring.
- The sign-in happens in a staging folder beside the saved session. Only a completed sign-in replaces the saved session, so a refused password or an unfinished code cannot leave files that read as signed in.
- A completed sign-in saves the session under `<config>/accounts/<id>/session_data`. When the entry had no `username`, the Apple ID the member typed is pinned to the account in `account.json`.
- A password Apple refuses counts as a failure. Three failures in an hour lock that account's page for the rest of the hour, so the page cannot be used to get an Apple ID locked.
- A pending code check lasts 10 minutes and allows three tries.
- The main account's Apple ID, and any Apple ID another member already uses, are refused.
- Pages carry a CSRF token, and responses are marked `no-store`.

Members use the same session logic as the main account. `member_sync._resume()` calls `get_api_instance()` with `password=None`, so iCloudPy is created as `SessionOnlyICloudPyService`: it checks the saved session and never attempts a password sign-in. When Apple no longer accepts the session, or asks for the code again, the member's status becomes `needs_sign_in`, nothing is retried, and the operator is notified (once per change, and not for a member who has never signed in). The member signs in again from their page. See [Authentication](../flows/authentication.md).

## A member's pass

For each member, `member_sync.run_member()` goes through these gates in order. The first one that applies sets the member's status and ends the member's turn.

1. **Move not finished:** `blocked`, until the main account's files are in place. A renamed primary folder holds back only the main account.
2. **No `photos:` section:** `blocked`; there is nothing to share.
3. **No username or saved session:** `needs_sign_in`.
4. **Resume the session:** `needs_sign_in` if Apple refuses it, `error` if iCloud cannot be reached.
5. **Mount marker:** `blocked` when the photos folder's `.mounted` marker is required and missing.
6. **Adopt report:** with `photos.adopt` set and the backup not yet started, build the report and stop (`review`).
7. **Pass:** add the member's own Shared Library when no other account backs it up, run the photo pass, then the Drive pass when Drive is on (`syncing`, then `ok`).

A Drive failure is shown on the member's card as a sentence and does not fail the photo pass. A crash in any step is logged, recorded as `error` on the card, and the next member still runs.

## Shared Libraries

A Shared Library is backed up by exactly one account. The main account comes first: its Shared Libraries are backed up as they always were. For a member, `_shared_owners()` reads each account's recorded library states, the main account first, and a library stays with whoever has been backing it up. A member backs up a Shared Library they own only when no other account already does. It goes to `Shared` inside the member's folder (`Shared/<zone>` when there is more than one). When another account backs it up, the pass records that account and the library's zone (`shared_owner`, `shared_zone`), and the member's page shows that account's backup of it as the member's own: when it was last backed up, whether it is running or failed, and where the files are.

## Shared Albums

`photos.shared_albums` is the main account's step. The albums belong to no one person, so they stay in `photos/Shared Albums`, beside the accounts' folders, before and after the move, and no member can take that name as their folder. A member's config drops the setting: with it on, a member's pass would write the photo index over the one the step reads. After the move, manifests that point at library files are repointed to where the files are now.

## The move

The first time a member is added, the main account's existing files at the top of `photos/` and `drive/` have to go into `photos/<folder>` and `drive/<folder>`. `household_move` does this once.

- The move is a rename of each top-level entry on the same disk. Nothing is downloaded and nothing is deleted.
- The operator starts it from the review page (`/household/move`). `household_move.request()` writes a request file. The main loop carries it out at the start of its next cycle (`household_move.run()`), before any pass, so nothing is syncing while files move.
- Until it is done, the main account syncs exactly as it always has and members wait.
- Names that stay put: every account's folder, the first name of each `library_destinations` path, `Shared Albums` when `photos.shared_albums` is on, the mount marker, and anything starting with `@`, `#` or `.` (Synology's `@eaDir` and `#recycle`, hidden files).
- `unavailable()` refuses to trust a folder that cannot be read, or that lacks a required mount marker, so an unmounted volume is not mistaken for "nothing to move". A fresh install with nothing to move is marked done at once.
- On an error (a name that exists on both sides, a full disk) the move stops, keeps what already moved, and shows the reason. Asking again resumes from where it stopped.
- State lives in the config folder: `household.json` (done marker), `.household-move` (request) and `household-move.json` (a started move, with its error).
- If the `folder` setting changes after the move (`renamed`), the main account's passes wait and the page says how to fix it. Members are not held back.

`household_move.state()` returns one of `off`, `done`, `renamed`, `needed`, `requested`, `error` or `unavailable`.

## Adopting another tool's tree

A member who arrives with a tree another tool already saved (`photos.adopt: icloudpd`) would otherwise download everything again. Adopt mode looks for a missing photo under that tool's names and counts a file of exactly the right size as already backed up. Nothing is renamed, moved or written.

- `photo_adopt.Adopter` matches icloudpd's names: the plain name, a size suffix (`name-<bytes>.ext`), `_HEVC` Live Photo videos, any letter case, and the day folder either side of the expected one. Directory listings are read once per pass.
- `photos.all_folder: ""` puts the dated folders straight under the member's folder, which is how such a tree is laid out. `photos.folder_timezone: local` names day folders in the container's own time zone, as icloudpd does. Without it, folders use UTC.
- Before a member's first backup, `member_report.build()` walks the personal library once and counts photos already in place, photos under the old names, photos to download (by year), and files in the folder no photo claims. It is strictly read-only. With `remove_obsolete` on, the unclaimed files are exactly what the first pass would delete, and the report says when the cleanup limit would stop it.
- The report appears on the member's page. The backup starts only when the operator presses Start backup.

## Key Entry Points

| Function | Purpose |
|----------|---------|
| `accounts.get_accounts(config)` | Valid `accounts:` entries, in config order |
| `accounts.get_blocked(config)` | Entries held back by an id or folder clash: id to what to change |
| `accounts.household_mode(config)` | Whether any member is configured |
| `accounts.primary_id(config)` / `primary_folder(config)` | The main account's id and folder |
| `accounts.primary_config(config)` | Config the main account's passes run with |
| `accounts.member_config(config, account)` | Config a member's passes run with |
| `accounts.library_paths(config)` | The main account's `library_destinations` as paths from the photos root |
| `accounts.shared_library_folder(config)` | Where the main account keeps the Shared Library, for the household page |
| `accounts.cookie_directory(id)` / `session_saved(id)` | A member's saved session and whether one exists |
| `accounts.pin_username(id, username)` / `forget(id)` | Remember a member's Apple ID; drop it and the session |
| `member_signin.start_session(id, back_to)` | Begin one browser sign-in for a member |
| `member_signin.apple_id_taken(apple_id, id, config)` | Whether the main account or another member already has this Apple ID |
| `member_sync.start_in_thread()` | Start the member thread once |
| `member_sync.wake()` | Run the member passes now |
| `member_sync.run_once(config)` | One cycle over every member |
| `member_sync.run_member(config, account, owners)` | One cycle for one member |
| `household_move.state(config)` | Where the move stands |
| `household_move.plan(config)` | What would move, per service |
| `household_move.request()` | Ask the main loop to move at its next cycle |
| `household_move.run(config)` | The main loop's hook that carries out a requested move |
| `member_report.build(photos, member, progress)` | Read-only report of what a first backup would do |
| `photo_adopt.Adopter.find(...)` | Path of an existing file that is this photo version, or None |
| `photo_adopt.expected_path(...)` | Where this app would put a photo version |

## Config keys

See [Configuration](configuration.md#household) for the keys. The README's Household section is the user-facing description.

## Invariants

- Every account's folder is one name, so folders never nest and cleanup stays inside its own folder.
- A member's cleanup is off unless their entry turns it on.
- No Apple ID password is stored for a member.
- Each Shared Library is backed up by exactly one account, the main account first.
- The move renames and never copies or deletes, and the main account keeps syncing as before until it is done.
- A member's failure stays that member's. It does not stop other members or the main account.

## Dependencies

- **Depends on:** `config_parser`, `web_signals`, `sync` (`get_api_instance`, mount-marker check), `sync_photos`, `sync_drive`, `notify` (`send_household`), `photo_path_utils`
- **Depended on by:** `main.py` (starts the member thread), `sync.py` (move and `primary_config`), `sync_photos.py`, `web.py` (household pages and the `/sign-in` blueprint)

## Tests

- `tests/test_member_setup.py`, `test_member_sync.py`, `test_member_signin.py`, `test_member_drive.py`, `test_member_cleanup.py`, `test_member_dashboard.py`
- `tests/test_household_move.py`, `test_household_move_web.py`
- `tests/test_photo_adopt.py`

## Related Docs

- [Configuration](configuration.md)
- [Authentication](../flows/authentication.md)
- [Sync Cycle](../flows/sync-cycle.md)
- [Photos Sync](photos-sync.md)
- [Web UI](web-ui.md)
- [Glossary](../glossary.md)
